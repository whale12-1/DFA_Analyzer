"""CLI добора привязок: выпуски без ИНН → эмитенты (шаг 1 — офлайн, шаг 2 — MOEX).

Запуск::

    cd backend; uv run python -m scripts.link_issuers          # только наименования
    cd backend; uv run python -m scripts.link_issuers --moex   # + индекс MOEX ISS

Что делает прогон:

1. **офлайн** (`ingestion.issuer_linking.link_issues_by_name`) — выпускам без ИНН
   проставляется эмитент из ``issuers``, если полное или краткое наименование
   однозначно совпало с наименованием живого эмитента (новые эмитенты не
   создаются, при неоднозначности ИНН не ставится);
2. **по индексу MOEX ISS** (`ingestion.moex.resolve_issuer_inns`, флаг
   ``--moex``) — оставшиеся наименования ищутся в официальном справочнике
   Мосбиржи: ``emitent_inn`` принимается только при совпадении наименований,
   найденный эмитент создаётся в ``issuers`` (без отчётности — она догружается
   следующим `sync-issuers`).

Оба шага идемпотентны: повторный прогон не создаёт дублей и не переписывает уже
проставленные ИНН.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass

import structlog

from core.config import Settings, get_settings
from core.logging import configure_logging
from db.session import create_engine, create_session_factory, session_scope
from ingestion.egrul import resolve_issuers_by_ogrn
from ingestion.http import MarketHttpClient
from ingestion.issuer_linking import (
    NameLinkReport,
    clean_polluted_issuer_names,
    link_issues_by_name,
)
from ingestion.moex import resolve_issuer_inns

logger = structlog.get_logger(__name__)

#: Сколько наименований максимум отдавать в поиск MOEX ISS (``0`` — все).
DEFAULT_LIMIT = 0


@dataclass(frozen=True, slots=True)
class LinkIssuersReport:
    """Итог добора привязок выпусков к эмитентам."""

    names: NameLinkReport
    issuers_cleaned: int = 0
    egrul_enabled: bool = False
    egrul_ogrns_linked: int = 0
    egrul_issues_linked: int = 0
    moex_enabled: bool = False
    moex_linked: int = 0

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines = [f"очистка наименований эмитентов: обновлено {self.issuers_cleaned}"]
        lines.extend(self.names.as_lines())
        if self.egrul_enabled:
            lines.append(
                f"ЕГРЮЛ (по ОГРН): сопоставлено ОГРН {self.egrul_ogrns_linked}, "
                f"связано выпусков {self.egrul_issues_linked}"
            )
        if self.moex_enabled:
            lines.append(f"MOEX ISS: привязано наименований {self.moex_linked}")
        elif self.moex_linked == 0:
            lines.append("MOEX ISS не использовался (флаг --moex не задан)")
        return lines


async def run_link_issuers(
    settings: Settings | None = None,
    *,
    use_moex: bool = False,
    use_egrul: bool = False,
    limit: int = DEFAULT_LIMIT,
) -> LinkIssuersReport:
    """Привязать выпуски без ИНН к эмитентам (наименование → ЕГРЮЛ → MOEX ISS)."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    names = NameLinkReport()
    issuers_cleaned = 0
    egrul_ogrns_linked = 0
    egrul_issues_linked = 0
    moex_linked = 0
    try:
        async with session_scope(factory) as session:
            issuers_cleaned = await clean_polluted_issuer_names(session)
            names = await link_issues_by_name(session)
            if use_egrul or use_moex:
                client = MarketHttpClient.from_settings(app_settings)
                async with client:
                    if use_egrul:
                        egrul_ogrns_linked, egrul_issues_linked = await resolve_issuers_by_ogrn(
                            session,
                            client=client,
                            request_pause_seconds=app_settings.girbo_request_pause_seconds,
                            limit=limit,
                        )
                    if use_moex:
                        moex_linked = await resolve_issuer_inns(
                            session,
                            client=client,
                            request_pause_seconds=app_settings.moex_request_pause_seconds,
                            limit=limit,
                        )
    finally:
        await engine.dispose()
    report = LinkIssuersReport(
        names=names,
        issuers_cleaned=issuers_cleaned,
        egrul_enabled=use_egrul,
        egrul_ogrns_linked=egrul_ogrns_linked,
        egrul_issues_linked=egrul_issues_linked,
        moex_enabled=use_moex,
        moex_linked=moex_linked,
    )
    logger.info(
        "link_issuers_finished",
        issuers_cleaned=issuers_cleaned,
        names_linked=names.names_linked,
        issues_linked=names.issues_linked,
        moex_linked=moex_linked,
    )
    return report


def main() -> None:
    """CLI: добор привязок выпусков к эмитентам с печатью отчёта."""
    parser = argparse.ArgumentParser(
        description="Привязка выпусков без ИНН к эмитентам (наименование + MOEX ISS)"
    )
    parser.add_argument(
        "--egrul",
        action="store_true",
        help="Восстановить ИНН по dfa_issues.issuer_ogrn через ЕГРЮЛ ФНС",
    )
    parser.add_argument(
        "--moex",
        action="store_true",
        help="Дополнительно сверить оставшиеся наименования с индексом MOEX ISS",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=(
            "Сколько наименований максимум отдать в поиск MOEX ISS "
            f"(0 — все, по умолчанию {DEFAULT_LIMIT})"
        ),
    )
    args = parser.parse_args()
    report = asyncio.run(
        run_link_issuers(
            use_moex=bool(args.moex),
            use_egrul=bool(args.egrul),
            limit=max(0, args.limit),
        )
    )
    print("Добор привязок выпусков к эмитентам:")
    for line in report.as_lines():
        print(f"  - {line}")


if __name__ == "__main__":
    main()
