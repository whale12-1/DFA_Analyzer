"""CLI-синхронизация рыночных данных: ЦБ РФ, MOEX ISS и пересчёт метрик.

Запуск: ``uv run python -m scripts.sync_market``
(или ``./scripts/dev.ps1 sync-market``).

Каждый шаг выполняется отдельной транзакцией и фиксируется в ``sync_runs``:
падение MOEX не откатывает уже загруженную ключевую ставку, а причина ошибки
остаётся видимой в ``GET /api/v1/meta/market``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.storage import FileStorage, get_file_storage
from core.time import moscow_today
from db.session import create_engine, create_session_factory
from domain.types import MarketSource
from ingestion.cbr import key_rate_history_window, sync_key_rates
from ingestion.http import MarketHttpClient
from ingestion.moex import sync_moex_bonds, sync_ofz_curve
from ingestion.runs import SyncStepResult, run_sync_step
from services.market_risk import recompute_issuer_gspreads
from services.metrics import recompute_metrics

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class SyncMarketReport:
    """Итог полного прогона синхронизации."""

    steps: tuple[SyncStepResult, ...]
    key_rate_percent: Decimal | None
    key_rate_date: date | None
    curve_date: date | None
    curve_points: int
    bonds_saved: int
    bonds_skipped: int
    bonds_stale_marked: int
    metrics_written: int
    gspread_issuers: int = 0

    @property
    def ok(self) -> bool:
        """Все шаги синхронизации успешны."""
        return all(step.ok for step in self.steps)

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines = [
            f"ключевая ставка ЦБ: {self.key_rate_percent}% с {self.key_rate_date}",
            f"кривая ОФЗ: {self.curve_date}, точек {self.curve_points}",
            f"облигации MOEX: записано {self.bonds_saved}, "
            f"пропущено {self.bonds_skipped}, помечено неторгуемыми {self.bonds_stale_marked}",
            f"рыночный G-spread эмитентов рассчитан: {self.gspread_issuers}",
            f"метрики выпусков пересчитаны: {self.metrics_written}",
        ]
        for step in self.steps:
            status = "ok" if step.ok else "FAILED"
            detail = f" - {step.error_message}" if step.error_message else ""
            lines.append(f"  [{status}] {step.source}: записей {step.records_processed}{detail}")
        return lines


async def run_sync_market(settings: Settings | None = None) -> SyncMarketReport:
    """Выполнить полный цикл синхронизации рыночных данных."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    storage: FileStorage = get_file_storage(app_settings)
    today = moscow_today()
    details: dict[str, Any] = {}

    async def sync_cbr(session: AsyncSession) -> int:
        from_date, to_date = key_rate_history_window(app_settings, today=today)
        result = await sync_key_rates(
            session, client=client, storage=storage, from_date=from_date, to_date=to_date
        )
        details["key_rate_percent"] = result.latest_rate_percent
        details["key_rate_date"] = result.latest_effective_date
        return result.points_saved

    async def sync_moex(session: AsyncSession) -> int:
        curve = await sync_ofz_curve(session, client=client, storage=storage)
        bonds = await sync_moex_bonds(
            session,
            client=client,
            storage=storage,
            as_of=today,
            bonds_per_issuer=app_settings.moex_bonds_per_issuer,
            request_pause_seconds=app_settings.moex_request_pause_seconds,
        )
        details["curve_date"] = curve.curve_date
        details["curve_points"] = curve.points_saved
        details["bonds_saved"] = bonds.bonds_saved
        details["bonds_skipped"] = bonds.bonds_skipped
        details["bonds_stale_marked"] = bonds.bonds_stale_marked
        return curve.points_saved + bonds.bonds_saved

    async def recompute(session: AsyncSession) -> int:
        gspreads = await recompute_issuer_gspreads(session, as_of=today)
        report = await recompute_metrics(session, as_of=today)
        details["gspread_issuers"] = gspreads.issuers_with_gspread
        details["metrics_written"] = report.metrics_written
        details.setdefault("key_rate_percent", report.key_rate_percent)
        details.setdefault("curve_date", report.curve_date)
        details.setdefault("curve_points", report.curve_points)
        return report.metrics_written + gspreads.issuers_updated

    client = MarketHttpClient.from_settings(app_settings)
    try:
        async with client:
            steps = (
                await run_sync_step(factory, source=MarketSource.CBR, action=sync_cbr),
                await run_sync_step(factory, source=MarketSource.MOEX, action=sync_moex),
                await run_sync_step(factory, source=MarketSource.METRICS, action=recompute),
            )
    finally:
        await engine.dispose()

    report = SyncMarketReport(
        steps=steps,
        key_rate_percent=details.get("key_rate_percent"),
        key_rate_date=details.get("key_rate_date"),
        curve_date=details.get("curve_date"),
        curve_points=int(details.get("curve_points") or 0),
        bonds_saved=int(details.get("bonds_saved") or 0),
        bonds_skipped=int(details.get("bonds_skipped") or 0),
        bonds_stale_marked=int(details.get("bonds_stale_marked") or 0),
        metrics_written=int(details.get("metrics_written") or 0),
        gspread_issuers=int(details.get("gspread_issuers") or 0),
    )
    logger.info("sync_market_finished", ok=report.ok)
    return report


def main() -> None:
    """CLI: синхронизация с печатью отчёта."""
    report = asyncio.run(run_sync_market())
    print("Синхронизация рыночных данных DFA Analyzer:")
    for line in report.as_lines():
        print(f"  - {line}")
    if not report.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
