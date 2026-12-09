"""Интеграционные тесты материализации метрик на реальном PostgreSQL."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import IssueMetrics
from domain.types import CouponType, FlowType
from services.metrics import recompute_metrics

AS_OF = date(2026, 12, 9)
COUPON_FLOWS = (
    (date(2026, 7, 20), Decimal("86.00"), FlowType.COUPON),
    (date(2027, 1, 20), Decimal("86.00"), FlowType.COUPON),
    (date(2027, 1, 20), Decimal("1000.00"), FlowType.REDEMPTION),
)


async def _metrics_row(session: AsyncSession, issue_id: int) -> IssueMetrics | None:
    session.expire_all()
    return await session.scalar(select(IssueMetrics).where(IssueMetrics.issue_id == issue_id))


async def test_recompute_writes_moex_and_ofz_benchmarks(
    db_session: AsyncSession, factory: Any
) -> None:
    issuer = await factory.issuer(db_session)
    await factory.key_rate(db_session)
    await factory.ofz_curve(db_session)
    await factory.bond(db_session, issuer, secid="NNRK01", ytm=Decimal("16.100000"))
    issue = await factory.issue(db_session, issuer, cashflows=COUPON_FLOWS)

    report = await recompute_metrics(db_session, as_of=AS_OF)
    stored = await _metrics_row(db_session, issue.id)

    assert report.metrics_written == 1
    assert report.issues_skipped == 0
    assert report.curve_date == date(2026, 12, 9)
    assert stored is not None
    assert stored.gross_xirr is not None
    assert stored.net_xirr_13 is not None
    assert stored.net_xirr_13 < stored.gross_xirr
    assert stored.net_xirr_15 is not None
    assert stored.net_xirr_15 <= stored.net_xirr_13
    assert stored.days_to_maturity == 42
    assert stored.moex_benchmark_secid == "NNRK01"
    assert stored.moex_benchmark_ytm == Decimal("16.100000")
    expected_moex = ((stored.gross_xirr - Decimal("16.100000")) * 100).quantize(Decimal("1"))
    assert stored.spread_to_moex_bps == expected_moex
    assert stored.ofz_benchmark_ytm is not None
    assert stored.spread_to_ofz_bps is not None


async def test_recompute_is_idempotent(db_session: AsyncSession, factory: Any) -> None:
    issuer = await factory.issuer(db_session)
    await factory.ofz_curve(db_session)
    await factory.issue(db_session, issuer, cashflows=COUPON_FLOWS)

    first = await recompute_metrics(db_session, as_of=AS_OF)
    second = await recompute_metrics(db_session, as_of=AS_OF)

    rows = await db_session.scalar(select(func.count()).select_from(IssueMetrics))
    assert first.metrics_written == second.metrics_written == 1
    assert rows == 1


async def test_floater_uses_live_key_rate(db_session: AsyncSession, factory: Any) -> None:
    issuer = await factory.issuer(db_session)
    await factory.ofz_curve(db_session)
    issue = await factory.issue(
        db_session,
        issuer,
        coupon_type=CouponType.FLOATER,
        coupon_rate=None,
        floater_spread=Decimal("1.750000"),
        cashflows=COUPON_FLOWS,
    )

    key_rate = await factory.key_rate(db_session, rate=Decimal("16.500000"))
    with_high_rate = await recompute_metrics(db_session, as_of=AS_OF)
    row_high = await _metrics_row(db_session, issue.id)
    assert row_high is not None
    high_rate_used = row_high.cbr_key_rate_used
    high_gross = row_high.gross_xirr

    key_rate.rate = Decimal("10.000000")
    await db_session.flush()
    with_low_rate = await recompute_metrics(db_session, as_of=AS_OF)
    row_low = await _metrics_row(db_session, issue.id)
    assert row_low is not None
    low_rate_used = row_low.cbr_key_rate_used
    low_gross = row_low.gross_xirr

    assert with_high_rate.key_rate_percent == Decimal("16.500000")
    assert with_low_rate.key_rate_percent == Decimal("10.000000")
    assert high_rate_used == Decimal("16.500000")
    assert low_rate_used == Decimal("10.000000")
    assert high_gross is not None
    assert low_gross is not None
    assert low_gross < high_gross


async def test_issue_without_cashflows_is_skipped(db_session: AsyncSession, factory: Any) -> None:
    issuer = await factory.issuer(db_session)
    await factory.issue(db_session, issuer)

    report = await recompute_metrics(db_session, as_of=AS_OF)

    assert report.issues_total == 1
    assert report.metrics_written == 0
    assert report.issues_skipped == 1
    assert await db_session.scalar(select(func.count()).select_from(IssueMetrics)) == 0
