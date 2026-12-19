"""CLI-синхронизация каталогов ОИС: Raw → нормализация → ИНН → метрики.

Запуск: ``uv run python -m scripts.sync_ois --limit 15``
(или ``./scripts/dev.ps1 sync-ois -Limit 15``). Отдельные площадки:
``--source spbexchange,vtb`` (слаги см. «Площадки ОИС» ниже).

Порядок шагов (каждый — отдельная транзакция и строка ``sync_runs``):

1. **Токеон** — публичный каталог ЦФА + PDF «Решений о выпуске»;
2. **ЦФА Хаб** — каталог эмиссий + подписанные PDF решений;
3. **СПБ Биржа** — страница решений (HTML) + PDF из `.zip`-архивов;
4. **ВТБ** — страница раскрытия (HTML) + PDF из `.zip`-архивов;
5. **Атомайз** — открытый JSON-каталог эмиссий + zip с PDF решения;
6. **Банк Уралсиб** — список прямых PDF решений + подписи `.sig` (пропускаются);
7. **ВТБ Капитал Трейдинг** — PDF и `.zip` решения (`.rar` пропускается);
8. **Лайтхаус** — блоки раскрытия: PDF и `.zip` решения;
9. **МРЦ** — таблица раскрытия: решения в `.zip` (PDF распаковывается);
10. **Мадригал ОИС** — таблица раскрытия: прямые PDF решений;
11. **Сбер (Цифровые активы)** — JSON-каталог витрины `dfa.sber.ru` + PDF
    решения в `multipart/form-data`;
12. **А-Токен (Альфа-Банк)** — ссылки на ZIP/PDF решений из публичной ленты
    `t.me/s/cfa_rf` + распаковка PDF;
13. **Газпромбанк** — Next.js SSR каталога решений (все метаданные за один
    запрос) + `.7z`-архивы решений (скачиваются и распаковываются по лимиту);
14. **РО «СТАТУС»** — публичный JSON витрины офферов + PDF решений;
15. **Мастерчейн** — HTML-страница раскрытия (5 страниц пагинации) + PDF решений;
16. **Еврофинанс Моснарбанк** — HTML-архив решений (PDF/DOCX/DOC, `.sig` мимо);
17. **Спутник ЦФА** — публичный JSON реестра выпусков (пока `totalCount: 0`);
18. **moex_issuer_link** — ИНН эмитентов ОИС по официальному индексу MOEX ISS
    (фейковые ИНН не создаются, связь только при совпадении наименований);
19. **metrics** — пересчёт материализованных метрик.

Площадки ОИС: ``tokeon``, ``cfahub``, ``spbexchange``, ``vtb``, ``atomyze``,
``uralsib``, ``vtbcapital``, ``lighthouse``, ``mrz``, ``madrigal``, ``sber``,
``atoken``, ``gazprombank``, ``rostatus``, ``masterchain``, ``efbank``,
``sputnik``. Фильтр ``--source`` позволяет прогонять новые площадки отдельно,
не ловя rate-limit ``403`` от Токеона.

Ошибка одной площадки не откатывает данные другой: шаги изолированы
(`ingestion.runs.run_sync_step`).
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from functools import partial

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.storage import FileStorage, get_file_storage
from core.time import moscow_today
from db.session import create_engine, create_session_factory
from domain.types import MarketSource
from ingestion.http import MarketHttpClient
from ingestion.moex import resolve_issuer_inns
from ingestion.ois import CONNECTOR_TYPES, connector_types_for
from ingestion.ois.base import BaseOisConnector
from ingestion.ois.sync import OisSyncResult, sync_ois_connector
from ingestion.runs import SyncStepResult, run_sync_step
from services.metrics import recompute_metrics

logger = structlog.get_logger(__name__)

#: Сколько свежих выпусков забирать с площадки по умолчанию (``0`` — без лимита).
DEFAULT_LIMIT = 15
#: Слаги подключённых площадок — для справки CLI и сообщений об ошибке.
AVAILABLE_SOURCES = ", ".join(connector.slug for connector in CONNECTOR_TYPES)


@dataclass(frozen=True, slots=True)
class SyncOisReport:
    """Итог прогона синхронизации ОИС."""

    steps: tuple[SyncStepResult, ...]
    ois_results: tuple[OisSyncResult, ...]
    issuers_linked: int
    metrics_written: int

    @property
    def ok(self) -> bool:
        """Все шаги синхронизации успешны."""
        return all(step.ok for step in self.steps)

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines: list[str] = []
        for result in self.ois_results:
            lines.extend(result.as_lines())
        lines.append(f"эмитенты, связанные с ИНН Мосбиржи: {self.issuers_linked}")
        lines.append(f"метрики выпусков пересчитаны: {self.metrics_written}")
        for step in self.steps:
            status = "ok" if step.ok else "FAILED"
            detail = f" - {step.error_message}" if step.error_message else ""
            lines.append(f"  [{status}] {step.source}: записей {step.records_processed}{detail}")
        return lines


async def run_sync_ois(
    settings: Settings | None = None,
    *,
    limit: int = DEFAULT_LIMIT,
    sources: Sequence[str] = (),
    since: date | None = None,
    limits: Mapping[str, int] | None = None,
    include_closed: bool = False,
) -> SyncOisReport:
    """Полный прогон: каталоги ОИС, PDF, связывание ИНН и пересчёт метрик.

    :param sources: слаги площадок (``tokeon``, ``cfahub``, ``spbexchange``,
        ``vtb``, ``atomyze``, ``uralsib``, ``vtbcapital``, ``lighthouse``,
        ``mrz``, ``madrigal``, ``sber``, ``atoken``, ``gazprombank``,
        ``rostatus``, ``masterchain``, ``efbank``, ``sputnik``); пустой список —
        все подключённые.
    :param since: нижняя граница отсечки «свежих» выпусков для площадок,
        которые её поддерживают (``sber``, ``atoken``); остальные коннекторы
        параметр игнорируют. ``None`` — без ограничения.
    :param limits: точечные лимиты по слагам (например, ``{"gazprombank": 10}``):
        переопределяют общий ``limit`` для выбранных площадок (нужно `sync_all`
        для ``--gpb-limit`` / ``--full-gpb``).
    :param include_closed: для площадок с поддержкой (``sber``) дополнительно
        собирать погашенные/закрытые долговые выпуски (``FINISHED``/``BURNED``).
    :raises ValueError: запрошена неизвестная площадка.
    """
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    connector_types = connector_types_for(sources)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    storage: FileStorage = get_file_storage(app_settings)
    today = moscow_today()

    client = MarketHttpClient.from_settings(app_settings)
    ois_results: list[OisSyncResult] = []
    details: dict[str, int] = {"issuers_linked": 0, "metrics_written": 0}
    steps: list[SyncStepResult] = []

    async def sync_one(
        session: AsyncSession,
        *,
        connector: BaseOisConnector,
        connector_limit: int,
    ) -> int:
        """Шаг одной площадки: каталог → Raw → нормализация."""
        result = await sync_ois_connector(
            session,
            storage,
            connector=connector,
            limit=connector_limit,
            assumed_key_rate_percent=app_settings.assumed_key_rate_percent,
            today=today,
        )
        ois_results.append(result)
        return result.issues_written

    async def link_issuers(session: AsyncSession) -> int:
        """Проставить ИНН эмитентам ОИС по индексу MOEX ISS."""
        linked = await resolve_issuer_inns(
            session,
            client=client,
            request_pause_seconds=app_settings.moex_request_pause_seconds,
        )
        details["issuers_linked"] = linked
        return linked

    async def recompute(session: AsyncSession) -> int:
        """Пересчитать материализованные метрики выпусков."""
        report = await recompute_metrics(session, as_of=today)
        details["metrics_written"] = report.metrics_written
        return report.metrics_written

    try:
        async with client:
            for connector_type in connector_types:
                kwargs: dict[str, object] = {
                    "client": client,
                    "request_pause_seconds": app_settings.ois_request_pause_seconds,
                }
                if connector_type.supports_since:
                    kwargs["since"] = since
                if connector_type.supports_include_closed:
                    kwargs["include_closed"] = include_closed
                connector = connector_type(**kwargs)  # type: ignore[arg-type]
                connector_limit = (
                    limits[connector_type.slug]
                    if limits is not None and connector_type.slug in limits
                    else limit
                )
                steps.append(
                    await run_sync_step(
                        factory,
                        source=MarketSource(connector.source),
                        action=partial(
                            sync_one,
                            connector=connector,
                            connector_limit=connector_limit,
                        ),
                    )
                )

            steps.append(
                await run_sync_step(
                    factory,
                    source=MarketSource.MOEX_ISSUER_LINK,
                    action=link_issuers,
                )
            )
            steps.append(
                await run_sync_step(factory, source=MarketSource.METRICS, action=recompute)
            )
    finally:
        await engine.dispose()

    report = SyncOisReport(
        steps=tuple(steps),
        ois_results=tuple(ois_results),
        issuers_linked=details["issuers_linked"],
        metrics_written=details["metrics_written"],
    )
    logger.info(
        "sync_ois_finished",
        ok=report.ok,
        limit=limit,
        since=since.isoformat() if since is not None else None,
        include_closed=include_closed,
    )
    return report


def parse_since(value: str) -> date:
    """Разобрать ``--since YYYY-MM-DD`` (ошибка формата — понятное сообщение)."""
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        msg = f"ожидалась дата в формате YYYY-MM-DD, получено {value!r}"
        raise argparse.ArgumentTypeError(msg) from exc


def main() -> None:
    """CLI: синхронизация ОИС с печатью отчёта."""
    parser = argparse.ArgumentParser(description="Синхронизация каталогов ОИС DFA Analyzer")
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=(
            "Сколько свежих выпусков забирать с каждой площадки "
            f"(0 — без лимита, по умолчанию {DEFAULT_LIMIT})"
        ),
    )
    parser.add_argument(
        "--source",
        default="",
        help=(
            "Слаги площадок через запятую, например spbexchange,vtb,atomyze "
            f"(по умолчанию все подключённые: {AVAILABLE_SOURCES})"
        ),
    )
    parser.add_argument(
        "--since",
        type=parse_since,
        default=None,
        help=(
            "Нижняя граница даты (YYYY-MM-DD): sber/atoken не тянут размещения/PDF "
            "старше неё. Остальные площадки параметр игнорируют"
        ),
    )
    parser.add_argument(
        "--include-closed",
        action="store_true",
        help=(
            "Дополнительно забирать закрытые/погашенные долговые выпуски "
            "(для sber: FINISHED/BURNED шаблона AddressedICO)"
        ),
    )
    args = parser.parse_args()
    sources: tuple[str, ...] = tuple(
        part.strip() for part in str(args.source).split(",") if part.strip()
    )
    try:
        report = asyncio.run(
            run_sync_ois(
                limit=max(0, args.limit),
                sources=sources,
                since=args.since,
                include_closed=bool(args.include_closed),
            )
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print("Синхронизация ОИС DFA Analyzer:")
    for line in report.as_lines():
        print(f"  - {line}")
    if not report.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
