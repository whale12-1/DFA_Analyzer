"""CLI-синхронизация официальной бухотчётности ФНС — ГИР БО (`bo.nalog.gov.ru`).

Запуск: ``uv run python -m scripts.sync_issuers --limit 0``
(или ``./scripts/dev.ps1 sync-issuers -Limit 0``).

Что делает прогон (одна транзакция и строка ``sync_runs`` с ``source='girbo'``):

1. **Восстановление ИНН по ОГРН** — для выпусков, у которых ``issuer_inn IS NULL``,
   но есть ``issuer_ogrn`` (ОГРН из PDF «Решение о выпуске»), организация
   ищется в ГИР БО; ИНН принимается только после проверки контрольной суммы,
   создаётся/дополняется запись ``issuers`` и выпуски привязываются к эмитенту;
2. **Загрузка годовой БФО** — по всем не-демо эмитентам с валидным ИНН:
   последние 2–3 отчётных года пишутся в ``issuer_financials`` (идемпотентный
   upsert по ``(issuer_inn, year)``), суммы переводятся из тысяч рублей в рубли.

Ошибка по одной компании не валит прогон: она фиксируется в отчёте, остальные
эмитенты обрабатываются дальше. Сырые ответы сохраняются в ``raw_documents``
по SHA-256, поэтому повторный запуск не перекачивает уже сохранённое.

В конце шага автоматически пересчитывается объяснимый риск («светофор»)
`services.risks.recompute_risks`: после загрузки БФО `issuers.risk_level` и
`issuers.risk_reasons` всегда соответствуют свежим данным ГИР БО.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from functools import partial

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.storage import FileStorage, get_file_storage
from db.session import create_engine, create_session_factory
from domain.types import MarketSource
from ingestion.girbo import DEFAULT_YEARS, GirboSyncReport, sync_girbo
from ingestion.http import MarketHttpClient
from ingestion.runs import SyncStepResult, run_sync_step
from services.risks import RiskRecomputeReport, recompute_risks

logger = structlog.get_logger(__name__)

#: Сколько эмитентов загружать за прогон по умолчанию (``0`` — без лимита).
DEFAULT_LIMIT = 0


@dataclass(frozen=True, slots=True)
class SyncIssuersReport:
    """Итог прогона синхронизации эмитентов."""

    steps: tuple[SyncStepResult, ...]
    girbo: GirboSyncReport
    risks: RiskRecomputeReport | None = None

    @property
    def ok(self) -> bool:
        """Все шаги синхронизации успешны."""
        return all(step.ok for step in self.steps)

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines = self.girbo.as_lines()
        for step in self.steps:
            status = "ok" if step.ok else "FAILED"
            detail = f" - {step.error_message}" if step.error_message else ""
            lines.append(f"  [{status}] {step.source}: записей {step.records_processed}{detail}")
        if self.risks is not None:
            lines.extend(self.risks.as_lines())
        return lines


async def run_sync_issuers(
    settings: Settings | None = None,
    *,
    limit: int = DEFAULT_LIMIT,
    years: int = DEFAULT_YEARS,
) -> SyncIssuersReport:
    """Восстановить ИНН по ОГРН и загрузить годовую БФО из ГИР БО."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    storage: FileStorage = get_file_storage(app_settings)
    reports: list[GirboSyncReport] = []
    risk_reports: list[RiskRecomputeReport] = []

    client = MarketHttpClient.from_settings(app_settings)

    async def sync_step(session: AsyncSession) -> int:
        """Шаг ГИР БО: ИНН по ОГРН + годовая отчётность, затем пересчёт рисков."""
        report = await sync_girbo(
            session,
            storage,
            client=client,
            limit=limit,
            years=years,
            request_pause_seconds=app_settings.girbo_request_pause_seconds,
        )
        reports.append(report)
        # «Светофор» пересчитывается сразу после загрузки БФО, в той же транзакции:
        # в БД не остаётся эмитентов с риском, посчитанным по устаревшей отчётности.
        risk_reports.append(await recompute_risks(session))
        return report.records_processed

    steps: list[SyncStepResult] = []
    try:
        async with client:
            steps.append(
                await run_sync_step(
                    factory,
                    source=MarketSource.GIRBO,
                    action=partial(sync_step),
                )
            )
    finally:
        await engine.dispose()

    report = SyncIssuersReport(
        steps=tuple(steps),
        girbo=reports[0] if reports else GirboSyncReport(),
        risks=risk_reports[0] if risk_reports else None,
    )
    logger.info("sync_issuers_finished", ok=report.ok, limit=limit, years=years)
    return report


def main() -> None:
    """CLI: синхронизация ГИР БО с печатью отчёта."""
    parser = argparse.ArgumentParser(
        description="Синхронизация эмитентов и бухотчётности ГИР БО (DFA Analyzer)"
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=(
            f"Сколько эмитентов загружать за прогон (0 — без лимита, по умолчанию {DEFAULT_LIMIT})"
        ),
    )
    parser.add_argument(
        "--years",
        type=int,
        default=DEFAULT_YEARS,
        help=f"Сколько последних отчётных лет сохранять (по умолчанию {DEFAULT_YEARS})",
    )
    args = parser.parse_args()
    report = asyncio.run(run_sync_issuers(limit=max(0, args.limit), years=max(1, args.years)))
    print("Синхронизация эмитентов и ГИР БО DFA Analyzer:")
    for line in report.as_lines():
        print(f"  - {line}")
    if not report.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
