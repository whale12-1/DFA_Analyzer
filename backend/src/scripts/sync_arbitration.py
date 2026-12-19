"""CLI мониторинга арбитражных исков и банкротств (Федресурс + Checko API v2).

Запуск::

    cd backend; uv run python -m scripts.sync_arbitration
    cd backend; uv run python -m scripts.sync_arbitration --limit 20
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import structlog
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.time import moscow_today, now_utc
from db.models.bank_metrics import IssuerBankMetrics
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.litigation import IssuerLitigationSnapshot
from db.models.rating import IssuerRating
from db.session import create_engine, create_session_factory
from domain.arbitration import BANK_MATERIAL_CLAIM_FLOOR_RUB
from domain.issuer_kind import IssuerKind, classify_issuer
from domain.ratings import GRADE_INVESTMENT_MAX, rating_grade
from domain.types import MarketSource
from ingestion.checko import CheckoClient, CheckoLitigationResult
from ingestion.fedresurs import FedresursBankruptcyResult, FedresursClient
from ingestion.http import MarketHttpClient
from ingestion.runs import SyncStepResult, run_sync_step

logger = structlog.get_logger(__name__)

_REFRESH_DAYS_CORPORATE = 4
_REFRESH_DAYS_BANK = 12
_ACTIVE_ISSUE_STATUSES = ("open", "active", "created", "issued")
_CHECKO_SOURCES = ("checko", "merged")
_MIN_UTC = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class DueIssuer:
    """Эмитент к проверке вместе со сроками актуальности источников."""

    issuer: Issuer
    fed_next_at: datetime | None
    checko_next_at: datetime | None
    latest_fedresurs: FedresursBankruptcyResult | None = None
    priority_tier: int = 3
    active_issues: int = 0


def issuer_priority_tier(
    *,
    kind: IssuerKind,
    active_issues: int,
    has_investment_grade: bool,
) -> int:
    """Приоритет ротации Checko: сначала активные корпораты без инвест-рейтинга.

    * ``0`` — корпоративный эмитент (не банк) с активными выпусками и без IG-рейтинга;
    * ``1`` — корпоративный эмитент с активными выпусками и IG-рейтингом;
    * ``2`` — корпоративный эмитент без активных выпусков и без IG-рейтинга;
    * ``3`` — банки и прочие эмитенты.
    """
    if kind is IssuerKind.BANK:
        return 3
    if active_issues > 0:
        return 0 if not has_investment_grade else 1
    return 2 if not has_investment_grade else 3


@dataclass(frozen=True, slots=True)
class ArbitrationSyncReport:
    """Итог прогона мониторинга арбитражных исков и банкротств."""

    issuers_checked: int = 0
    fedresurs_checked: int = 0
    checko_checked: int = 0
    checko_requests_used: int = 0
    checko_server_today_count: int | None = None
    checko_enabled: bool = False
    snapshots_stored: int = 0
    bankrupt_found: int = 0

    def as_lines(self) -> list[str]:
        """Компактный отчёт для консоли."""
        server_note = (
            f", всего за сутки по meta={self.checko_server_today_count}"
            if self.checko_server_today_count is not None
            else ""
        )
        checko_note = (
            f"проверено {self.checko_checked}, запросов {self.checko_requests_used}{server_note}"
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


async def _active_issue_counts(session: AsyncSession, *, today: date) -> dict[str, int]:
    rows = await session.execute(
        select(DfaIssue.issuer_inn, func.count(DfaIssue.id))
        .where(
            DfaIssue.is_demo.is_(False),
            DfaIssue.issuer_inn.is_not(None),
            or_(
                DfaIssue.status.in_(_ACTIVE_ISSUE_STATUSES),
                (DfaIssue.maturity_date >= today)
                & (DfaIssue.status.is_(None) | (DfaIssue.status != "burned")),
            ),
        )
        .group_by(DfaIssue.issuer_inn)
    )
    return {str(inn): int(cnt) for inn, cnt in rows if inn is not None}


async def _investment_grade_inns(session: AsyncSession) -> set[str]:
    rows = await session.execute(
        select(IssuerRating.issuer_inn, IssuerRating.rating).where(
            IssuerRating.is_withdrawn.is_(False)
        )
    )
    result: set[str] = set()
    for inn, rating in rows:
        grade = rating_grade(rating)
        if grade is not None and grade <= GRADE_INVESTMENT_MAX:
            result.add(str(inn))
    return result


async def _select_due_issuers(
    session: AsyncSession,
    *,
    limit: int,
    checko_enabled: bool = False,
    today: date | None = None,
) -> list[DueIssuer]:
    """Отобрать живых эмитентов к обновлению Федресурса и/или Checko.

    Когда ``checko_enabled=True``, свежий снимок только ``fedresurs`` не
    блокирует запрос Checko, а очередь сортируется по приоритету риска:
    активные корпораты без инвест-рейтинга идут первыми.
    """
    now = now_utc()
    ref_day = today or moscow_today()
    issuers = list((await session.scalars(select(Issuer).where(Issuer.is_demo.is_(False)))).all())

    snap_rows = list(
        (
            await session.scalars(
                select(IssuerLitigationSnapshot).order_by(
                    IssuerLitigationSnapshot.as_of_date.desc(),
                    IssuerLitigationSnapshot.id.desc(),
                )
            )
        ).all()
    )
    fed_next_map: dict[str, datetime] = {}
    checko_next_map: dict[str, datetime] = {}
    latest_fed_map: dict[str, FedresursBankruptcyResult] = {}
    for snap in snap_rows:
        inn = snap.issuer_inn
        if snap.fedresurs_status_code is not None or snap.source in ("fedresurs", "merged"):
            prev_fed = fed_next_map.get(inn)
            if prev_fed is None or snap.next_refresh_at > prev_fed:
                fed_next_map[inn] = snap.next_refresh_at
            if inn not in latest_fed_map:
                latest_fed_map[inn] = FedresursBankruptcyResult(
                    inn=inn,
                    company_guid=None,
                    status_code=snap.fedresurs_status_code,
                    status_name=None,
                    is_bankrupt=snap.fedresurs_is_bankrupt,
                    debtor_intentions_90d=snap.fedresurs_debtor_intentions_90d,
                    last_debtor_intention_date=snap.fedresurs_last_debtor_intention_date,
                    payload_hash=snap.payload_hash or "",
                )
        if snap.source in _CHECKO_SOURCES:
            prev_ck = checko_next_map.get(inn)
            if prev_ck is None or snap.next_refresh_at > prev_ck:
                checko_next_map[inn] = snap.next_refresh_at

    active_counts = await _active_issue_counts(session, today=ref_day) if checko_enabled else {}
    ig_inns = await _investment_grade_inns(session) if checko_enabled else set()

    candidates: list[DueIssuer] = []
    for issuer in issuers:
        fed_next = fed_next_map.get(issuer.inn)
        checko_next = checko_next_map.get(issuer.inn)
        fed_due = fed_next is None or fed_next <= now
        checko_due = checko_enabled and (checko_next is None or checko_next <= now)
        if not (fed_due or checko_due):
            continue
        kind = classify_issuer(inn=issuer.inn, name=issuer.name, short_name=issuer.short_name).kind
        active = active_counts.get(issuer.inn, 0)
        tier = (
            issuer_priority_tier(
                kind=kind,
                active_issues=active,
                has_investment_grade=issuer.inn in ig_inns,
            )
            if checko_enabled
            else 0
        )
        candidates.append(
            DueIssuer(
                issuer=issuer,
                fed_next_at=fed_next,
                checko_next_at=checko_next,
                latest_fedresurs=latest_fed_map.get(issuer.inn),
                priority_tier=tier,
                active_issues=active,
            )
        )

    if checko_enabled:
        candidates.sort(
            key=lambda item: (
                item.priority_tier,
                item.checko_next_at is not None,
                item.checko_next_at or _MIN_UTC,
                -item.active_issues,
                item.issuer.inn,
            )
        )
    else:
        candidates.sort(
            key=lambda item: (
                item.fed_next_at is not None,
                item.fed_next_at or _MIN_UTC,
                item.issuer.inn,
            )
        )
    if limit > 0:
        return candidates[:limit]
    return candidates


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
    max_requests: int | None = None,
    as_of: date | None = None,
) -> ArbitrationSyncReport:
    """Прогнать ротацию эмитентов через Федресурс и (при наличии ключа) Checko API v2."""
    today = as_of or moscow_today()
    now = now_utc()
    budget = settings.checko_daily_budget
    if max_requests is not None and max_requests >= 0:
        budget = min(budget, max_requests)

    checko_client = CheckoClient(
        client,
        api_key=settings.checko_api_key,
        daily_budget=budget,
        pause_seconds=0.2,
    )
    if not checko_client.enabled:
        logger.info("checko_skipped_no_api_key")

    due = await _select_due_issuers(
        session,
        limit=limit,
        checko_enabled=checko_client.enabled,
        today=today,
    )
    bank_caps = await _bank_capital_map(session)

    fed_client = (
        FedresursClient(client, pause_seconds=settings.litigation_request_pause_seconds)
        if settings.fedresurs_enabled
        else None
    )

    fed_checked = 0
    checko_checked = 0
    stored = 0
    bankrupt_found = 0
    checked_count = 0
    for item in due:
        issuer = item.issuer
        kind = classify_issuer(inn=issuer.inn, name=issuer.name, short_name=issuer.short_name).kind
        refresh_days = _REFRESH_DAYS_BANK if kind is IssuerKind.BANK else _REFRESH_DAYS_CORPORATE
        fed_is_due = item.fed_next_at is None or item.fed_next_at <= now
        checko_is_due = checko_client.enabled and (
            item.checko_next_at is None or item.checko_next_at <= now
        )

        # Когда бюджет Checko исчерпан, не тратим запросы на эмитентов,
        # которых выбрали исключительно ради Checko-обогащения.
        if checko_is_due and checko_client.remaining_budget < 5 and not fed_is_due:
            break

        checked_count += 1
        fed_res: FedresursBankruptcyResult | None = None
        if fed_client is not None and fed_is_due:
            fed_res = await fed_client.check_issuer(inn=issuer.inn, as_of=today)
            if fed_res is not None:
                fed_checked += 1
        elif item.latest_fedresurs is not None:
            # Переиспользуем свежий снимок Федресурса, чтобы сохранить поля в merged.
            fed_res = item.latest_fedresurs

        checko_res: CheckoLitigationResult | None = None
        if checko_is_due and checko_client.remaining_budget >= 5:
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

        if checko_res is None and not fed_is_due:
            continue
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
        issuers_checked=checked_count,
        fedresurs_checked=fed_checked,
        checko_checked=checko_checked,
        checko_requests_used=checko_client.requests_used,
        checko_server_today_count=checko_client.server_today_request_count,
        checko_enabled=checko_client.enabled,
        snapshots_stored=stored,
        bankrupt_found=bankrupt_found,
    )


async def run_sync_arbitration(
    settings: Settings | None = None,
    *,
    limit: int = 0,
    max_requests: int | None = None,
) -> tuple[ArbitrationSyncReport, SyncStepResult]:
    """Точка входа для CLI и `sync_all`."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    client = MarketHttpClient.from_settings(app_settings)
    holder: list[ArbitrationSyncReport] = []

    async def action(session: AsyncSession) -> int:
        rep = await sync_arbitration(
            session,
            client=client,
            settings=app_settings,
            limit=limit,
            max_requests=max_requests,
        )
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
    parser.add_argument(
        "--max-requests",
        type=int,
        default=None,
        help="Жёсткий потолок запросов к Checko API на этот прогон (не выше CHECKO_DAILY_BUDGET)",
    )
    args = parser.parse_args()
    report, step = asyncio.run(
        run_sync_arbitration(
            limit=max(0, args.limit),
            max_requests=args.max_requests,
        )
    )
    print("Мониторинг арбитражных исков и банкротств:")
    for line in report.as_lines():
        print(f"  - {line}")
    status = "ok" if step.ok else "FAILED"
    print(f"  [{status}] {step.source}: записей {step.records_processed}")
    if not step.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
