"""CLI мониторинга арбитражных исков и банкротств (Федресурс + Checko API v2).

Запуск::

    cd backend; uv run python -m scripts.sync_arbitration
    cd backend; uv run python -m scripts.sync_arbitration --limit 20
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.time import moscow_today, now_utc
from db.models.bank_metrics import IssuerBankMetrics
from db.models.issuer import Issuer
from db.models.litigation import IssuerLitigationSnapshot
from db.session import create_engine, create_session_factory
from domain.arbitration import BANK_MATERIAL_CLAIM_FLOOR_RUB
from domain.issuer_kind import IssuerKind, classify_issuer
from domain.types import MarketSource
from ingestion.checko import CheckoClient, CheckoLitigationResult
from ingestion.fedresurs import FedresursBankruptcyResult, FedresursClient
from ingestion.http import MarketHttpClient
from ingestion.runs import SyncStepResult, run_sync_step

logger = structlog.get_logger(__name__)

_REFRESH_DAYS_CORPORATE = 4
_REFRESH_DAYS_BANK = 12


@dataclass(frozen=True, slots=True)
class ArbitrationSyncReport:
    """Итог прогона мониторинга арбитражных исков и банкротств."""

    issuers_checked: int = 0
    fedresurs_checked: int = 0
    checko_checked: int = 0
    checko_requests_used: int = 0
    checko_enabled: bool = False
    snapshots_stored: int = 0
    bankrupt_found: int = 0

    def as_lines(self) -> list[str]:
        """Компактный отчёт для консоли."""
        checko_note = (
            f"проверено {self.checko_checked}, запросов {self.checko_requests_used}"
            if self.checko_enabled
            else "пропущен (CHECKO_API_KEY не задан — режим только Федресурс)"
        )
        return [
            f"арбитраж/банкротства: эмитентов {self.issuers_checked}, "
            f"сохранено снимков {self.snapshots_stored}, банкротств {self.bankrupt_found}",
            f"Федресурс: проверено {self.fedresurs_checked}; Checko: {checko_note}",
        ]


async def _bank_capital_map(session: AsyncSession) -> dict[str, Decimal]:
    latest_dates = (
        select(
            IssuerBankMetrics.issuer_inn,
            func.max(IssuerBankMetrics.report_date).label("max_date"),
        )
        .group_by(IssuerBankMetrics.issuer_inn)
        .subquery()
    )
    rows = await session.execute(
        select(
            IssuerBankMetrics.issuer_inn,
            IssuerBankMetrics.capital_f123,
            IssuerBankMetrics.equity_f806,
        ).join(
            latest_dates,
            (IssuerBankMetrics.issuer_inn == latest_dates.c.issuer_inn)
            & (IssuerBankMetrics.report_date == latest_dates.c.max_date),
        )
    )
    result: dict[str, Decimal] = {}
    for inn, cap, eq in rows:
        chosen = cap if (cap is not None and cap > 0) else eq
        if chosen is not None and chosen > 0:
            result[str(inn)] = chosen
    return result


async def _select_due_issuers(
    session: AsyncSession,
    *,
    limit: int,
) -> list[Issuer]:
    """Отобрать живых эмитентов с истёкшим ``next_refresh_at`` (или без снимка)."""
    now = now_utc()
    latest_refresh = (
        select(
            IssuerLitigationSnapshot.issuer_inn,
            func.max(IssuerLitigationSnapshot.next_refresh_at).label("next_at"),
        )
        .group_by(IssuerLitigationSnapshot.issuer_inn)
        .subquery()
    )
    stmt = (
        select(Issuer)
        .outerjoin(latest_refresh, Issuer.inn == latest_refresh.c.issuer_inn)
        .where(
            Issuer.is_demo.is_(False),
            (latest_refresh.c.next_at.is_(None)) | (latest_refresh.c.next_at <= now),
        )
        .order_by(latest_refresh.c.next_at.asc().nulls_first(), Issuer.inn.asc())
    )
    if limit > 0:
        stmt = stmt.limit(limit)
    return list((await session.scalars(stmt)).all())


async def _upsert_snapshot(
    session: AsyncSession,
    *,
    inn: str,
    as_of: date,
    source: str,
    next_refresh_days: int,
    fedresurs: FedresursBankruptcyResult | None,
    checko: CheckoLitigationResult | None,
) -> None:
    ts = now_utc()
    existing = await session.scalar(
        select(IssuerLitigationSnapshot).where(
            IssuerLitigationSnapshot.issuer_inn == inn,
            IssuerLitigationSnapshot.source == source,
            IssuerLitigationSnapshot.as_of_date == as_of,
        )
    )
    if existing is None:
        existing = IssuerLitigationSnapshot(
            issuer_inn=inn,
            as_of_date=as_of,
            source=source,
            fetched_at=ts,
            next_refresh_at=ts + timedelta(days=next_refresh_days),
        )
        session.add(existing)
    existing.fetched_at = ts
    existing.next_refresh_at = ts + timedelta(days=next_refresh_days)
    if checko is not None:
        existing.def_count_90d = checko.def_count_90d
        existing.def_sum_90d = checko.def_sum_90d
        existing.def_count_180d = checko.def_count_180d
        existing.def_sum_180d = checko.def_sum_180d
        existing.def_count_prev_365d = checko.def_count_prev_365d
        existing.def_sum_prev_365d = checko.def_sum_prev_365d
        existing.def_active_count = checko.def_active_count
        existing.def_active_sum = checko.def_active_sum
        existing.material_threshold_used = checko.material_threshold_used
        existing.bankruptcy_cases_active = checko.bankruptcy_cases_active
        existing.payload_hash = checko.payload_hash
    if fedresurs is not None:
        existing.fedresurs_status_code = fedresurs.status_code
        existing.fedresurs_is_bankrupt = fedresurs.is_bankrupt
        existing.fedresurs_debtor_intentions_90d = fedresurs.debtor_intentions_90d
        existing.fedresurs_last_debtor_intention_date = fedresurs.last_debtor_intention_date
        if existing.payload_hash is None:
            existing.payload_hash = fedresurs.payload_hash
    await session.flush()


async def sync_arbitration(
    session: AsyncSession,
    *,
    client: MarketHttpClient,
    settings: Settings,
    limit: int = 0,
    as_of: date | None = None,
) -> ArbitrationSyncReport:
    """Прогнать ротацию эмитентов через Федресурс и (при наличии ключа) Checko API v2."""
    today = as_of or moscow_today()
    due = await _select_due_issuers(session, limit=limit)
    bank_caps = await _bank_capital_map(session)

    fed_client = (
        FedresursClient(client, pause_seconds=settings.litigation_request_pause_seconds)
        if settings.fedresurs_enabled
        else None
    )
    checko_client = CheckoClient(
        client,
        api_key=settings.checko_api_key,
        daily_budget=settings.checko_daily_budget,
        pause_seconds=0.2,
    )
    if not checko_client.enabled:
        logger.info("checko_skipped_no_api_key")

    fed_checked = 0
    checko_checked = 0
    stored = 0
    bankrupt_found = 0
    for issuer in due:
        kind = classify_issuer(inn=issuer.inn, name=issuer.name, short_name=issuer.short_name).kind
        refresh_days = _REFRESH_DAYS_BANK if kind is IssuerKind.BANK else _REFRESH_DAYS_CORPORATE

        fed_res: FedresursBankruptcyResult | None = None
        if fed_client is not None:
            fed_res = await fed_client.check_issuer(inn=issuer.inn, as_of=today)
            if fed_res is not None:
                fed_checked += 1

        checko_res: CheckoLitigationResult | None = None
        if checko_client.enabled:
            threshold: Decimal | None = None
            if kind is IssuerKind.BANK:
                cap = bank_caps.get(issuer.inn)
                pct_floor = (cap * Decimal("0.001")) if cap is not None else Decimal(0)
                threshold = max(BANK_MATERIAL_CLAIM_FLOOR_RUB, pct_floor)
            checko_res = await checko_client.fetch_issuer_litigation(
                inn=issuer.inn,
                as_of=today,
                claim_amount_from=threshold,
            )
            if checko_res is not None:
                checko_checked += 1

        if fed_res is None and checko_res is None:
            continue
        source = (
            "merged"
            if (fed_res is not None and checko_res is not None)
            else ("checko" if checko_res is not None else "fedresurs")
        )
        await _upsert_snapshot(
            session,
            inn=issuer.inn,
            as_of=today,
            source=source,
            next_refresh_days=refresh_days,
            fedresurs=fed_res,
            checko=checko_res,
        )
        stored += 1
        if (fed_res is not None and fed_res.is_bankrupt) or (
            checko_res is not None and checko_res.bankruptcy_cases_active > 0
        ):
            bankrupt_found += 1

    return ArbitrationSyncReport(
        issuers_checked=len(due),
        fedresurs_checked=fed_checked,
        checko_checked=checko_checked,
        checko_requests_used=checko_client.requests_used,
        checko_enabled=checko_client.enabled,
        snapshots_stored=stored,
        bankrupt_found=bankrupt_found,
    )


async def run_sync_arbitration(
    settings: Settings | None = None,
    *,
    limit: int = 0,
) -> tuple[ArbitrationSyncReport, SyncStepResult]:
    """Точка входа для CLI и `sync_all`."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    client = MarketHttpClient.from_settings(app_settings)
    holder: list[ArbitrationSyncReport] = []

    async def action(session: AsyncSession) -> int:
        rep = await sync_arbitration(session, client=client, settings=app_settings, limit=limit)
        holder.append(rep)
        return rep.snapshots_stored

    try:
        async with client:
            step = await run_sync_step(factory, source=MarketSource.ARBITRATION, action=action)
    finally:
        await engine.dispose()
    return (holder[0] if holder else ArbitrationSyncReport()), step


def main() -> None:
    """CLI: проверка арбитражных исков и банкротств эмитентов."""
    parser = argparse.ArgumentParser(
        description="Мониторинг арбитража и банкротств (Федресурс/Checko)"
    )
    parser.add_argument("--limit", type=int, default=0, help="Максимум эмитентов (0 — все)")
    args = parser.parse_args()
    report, step = asyncio.run(run_sync_arbitration(limit=max(0, args.limit)))
    print("Мониторинг арбитражных исков и банкротств:")
    for line in report.as_lines():
        print(f"  - {line}")
    status = "ok" if step.ok else "FAILED"
    print(f"  [{status}] {step.source}: записей {step.records_processed}")
    if not step.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
