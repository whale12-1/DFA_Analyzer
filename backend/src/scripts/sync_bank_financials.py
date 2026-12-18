"""CLI синхронизации банковских форм и нормативов ЦБ РФ (`issuer_bank_metrics`).

Запуск::

    cd backend; uv run python -m scripts.sync_bank_financials
    cd backend; uv run python -m scripts.sync_bank_financials --limit 5
"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings, get_settings
from core.logging import configure_logging
from db.session import create_engine, create_session_factory
from domain.types import MarketSource
from ingestion.cbr_banks import BankSyncReport, sync_bank_financials
from ingestion.http import MarketHttpClient
from ingestion.runs import SyncStepResult, run_sync_step


async def run_sync_bank_financials(
    settings: Settings | None = None,
    *,
    limit: int = 0,
) -> tuple[BankSyncReport, SyncStepResult]:
    """Загрузить формы F123/F135/F806/F807 ЦБ РФ для живых банков-эмитентов."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    client = MarketHttpClient.from_settings(app_settings)
    report_holder: list[BankSyncReport] = []

    async def action(session: AsyncSession) -> int:
        rep = await sync_bank_financials(session, client=client, limit=limit)
        report_holder.append(rep)
        return rep.snapshots_stored

    try:
        async with client:
            step = await run_sync_step(factory, source=MarketSource.CBR_BANKS, action=action)
    finally:
        await engine.dispose()
    return (report_holder[0] if report_holder else BankSyncReport()), step


def main() -> None:
    """Точка входа CLI."""
    parser = argparse.ArgumentParser(description="Синхронизация банковских форм ЦБ РФ (SOAP)")
    parser.add_argument("--limit", type=int, default=0, help="Максимум банков (0 — все)")
    args = parser.parse_args()
    report, step = asyncio.run(run_sync_bank_financials(limit=max(0, args.limit)))
    print("Банковские формы ЦБ РФ:")
    for line in report.as_lines():
        print(f"  - {line}")
    status = "ok" if step.ok else "FAILED"
    print(f"  [{status}] {step.source}: записей {step.records_processed}")
    if not step.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
