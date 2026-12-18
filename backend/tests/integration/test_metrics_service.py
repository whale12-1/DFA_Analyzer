"""Интеграционные тесты материализации метрик на реальном PostgreSQL."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import IssueMetrics
from domain.types import (
    CouponType,
    DocumentUnavailableReason,
    ExtractionStatus,
    FlowType,
    InstrumentKind,
    KeyRateSource,
    MetricsSkipReason,
)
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
    # 42 дня до погашения < нижней точки кривой (0.25 г.) — клэмпинг помечен явно.
    assert stored.ofz_curve_clamped is True
    assert stored.ofz_curve_date == date(2026, 12, 9)
    assert stored.rates_as_of == AS_OF
    assert stored.metrics_skip_reason is None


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
    assert row_high.key_rate_source is KeyRateSource.CBR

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


async def test_floater_without_cbr_rate_is_flagged_assumed(
    db_session: AsyncSession, factory: Any
) -> None:
    """Без ставки ЦБ флоатер помечается `assumed` (допущение выпуска), не молча."""
    issuer = await factory.issuer(db_session)
    await factory.ofz_curve(db_session)
    issue = await factory.issue(
        db_session,
        issuer,
        coupon_type=CouponType.FLOATER,
        coupon_rate=None,
        floater_spread=Decimal("1.750000"),
        assumed_key_rate=Decimal("16.500000"),
        cashflows=COUPON_FLOWS,
    )

    await recompute_metrics(db_session, as_of=AS_OF)
    stored = await _metrics_row(db_session, issue.id)

    assert stored is not None
    assert stored.key_rate_source is KeyRateSource.ASSUMED
    assert stored.cbr_key_rate_used == Decimal("16.500000")
    assert stored.gross_xirr is not None


async def test_floater_without_any_rate_is_flagged_missing(
    db_session: AsyncSession, factory: Any
) -> None:
    """Без ставки ЦБ и без допущения ставка помечается `missing`."""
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

    await recompute_metrics(db_session, as_of=AS_OF)
    stored = await _metrics_row(db_session, issue.id)

    assert stored is not None
    assert stored.key_rate_source is KeyRateSource.MISSING
    assert stored.cbr_key_rate_used is None
    assert stored.gross_xirr is not None


async def test_issue_without_cashflows_is_flagged_with_skip_reason(
    db_session: AsyncSession, factory: Any
) -> None:
    issuer = await factory.issuer(db_session)
    issue = await factory.issue(db_session, issuer)

    report = await recompute_metrics(db_session, as_of=AS_OF)
    stored = await _metrics_row(db_session, issue.id)

    assert report.issues_total == 1
    assert report.metrics_written == 0
    assert report.issues_skipped == 1
    assert report.skip_reasons == {"incomplete_data": 1}
    assert stored is not None
    assert stored.gross_xirr is None
    assert stored.metrics_skip_reason is MetricsSkipReason.INCOMPLETE_DATA
    assert await db_session.scalar(select(func.count()).select_from(IssueMetrics)) == 1


async def test_needs_extraction_issue_has_skip_reason(
    db_session: AsyncSession, factory: Any
) -> None:
    issuer = await factory.issuer(db_session)
    issue = await factory.issue(
        db_session,
        issuer,
        extraction_status=ExtractionStatus.NEEDS_EXTRACTION,
    )

    report = await recompute_metrics(db_session, as_of=AS_OF)
    stored = await _metrics_row(db_session, issue.id)

    assert report.metrics_written == 0
    assert stored is not None
    assert stored.metrics_skip_reason is MetricsSkipReason.NEEDS_EXTRACTION
    assert stored.gross_xirr is None
    assert stored.spread_to_ofz_bps is None


async def test_matured_issue_has_no_market_spreads(db_session: AsyncSession, factory: Any) -> None:
    """Погашенный выпуск: XIRR исторический, рыночные спреды на as_of не считаются."""
    issuer = await factory.issuer(db_session)
    await factory.key_rate(db_session)
    await factory.ofz_curve(db_session)
    await factory.bond(db_session, issuer, secid="OLD-BOND", ytm=Decimal("16.100000"))
    issue = await factory.issue(
        db_session,
        issuer,
        placement_date=date(2025, 1, 15),
        maturity_date=date(2026, 1, 15),
        cashflows=(
            (date(2025, 7, 15), Decimal("86.00"), FlowType.COUPON),
            (date(2026, 1, 15), Decimal("1000.00"), FlowType.REDEMPTION),
        ),
    )

    await recompute_metrics(db_session, as_of=AS_OF)
    stored = await _metrics_row(db_session, issue.id)

    assert stored is not None
    assert stored.gross_xirr is not None
    assert stored.days_to_maturity == 0
    assert stored.ofz_benchmark_ytm is None
    assert stored.spread_to_ofz_bps is None
    assert stored.moex_benchmark_secid is None
    assert stored.spread_to_moex_bps is None
    assert stored.metrics_skip_reason is MetricsSkipReason.MATURED


async def test_short_issue_marks_ofz_curve_clamped(db_session: AsyncSession, factory: Any) -> None:
    """Срок меньше нижней точки кривой (0.25 г.) → ofz_curve_clamped = true."""
    issuer = await factory.issuer(db_session)
    await factory.ofz_curve(db_session)
    issue = await factory.issue(
        db_session,
        issuer,
        placement_date=date(2026, 1, 20),
        maturity_date=date(2026, 12, 20),
        cashflows=(
            (date(2026, 6, 20), Decimal("86.00"), FlowType.COUPON),
            (date(2026, 12, 20), Decimal("1000.00"), FlowType.REDEMPTION),
        ),
    )

    await recompute_metrics(db_session, as_of=AS_OF)
    stored = await _metrics_row(db_session, issue.id)

    assert stored is not None
    assert stored.ofz_benchmark_ytm is not None
    assert stored.spread_to_ofz_bps is not None
    assert stored.ofz_curve_clamped is True


async def test_bond_without_real_trades_is_not_a_benchmark(
    db_session: AsyncSession, factory: Any
) -> None:
    """Бумага с нулевыми сделками/оборотом не выбирается бенчмарком."""
    issuer = await factory.issuer(db_session)
    await factory.key_rate(db_session)
    await factory.ofz_curve(db_session)
    await factory.bond(
        db_session,
        issuer,
        secid="NOTRADES",
        ytm=Decimal("16.100000"),
        num_trades=0,
        turnover_rub=Decimal("0"),
    )
    issue = await factory.issue(db_session, issuer, cashflows=COUPON_FLOWS)

    await recompute_metrics(db_session, as_of=AS_OF)
    stored = await _metrics_row(db_session, issue.id)

    assert stored is not None
    assert stored.gross_xirr is not None
    assert stored.moex_benchmark_secid is None
    assert stored.spread_to_moex_bps is None
    assert stored.spread_to_ofz_bps is not None
    assert stored.metrics_skip_reason is MetricsSkipReason.MISSING_BENCHMARK


async def test_garbage_benchmark_ytm_cannot_produce_huge_negative_premium(
    db_session: AsyncSession, factory: Any
) -> None:
    """YTM 819% (мусор ISS) не даёт премию −79 000 б.п. — бенчмарк отбрасывается."""
    issuer = await factory.issuer(db_session)
    await factory.key_rate(db_session)
    await factory.ofz_curve(db_session)
    await factory.bond(db_session, issuer, secid="GARBAGE", ytm=Decimal("819.320000"))
    issue = await factory.issue(db_session, issuer, cashflows=COUPON_FLOWS)

    await recompute_metrics(db_session, as_of=AS_OF)
    stored = await _metrics_row(db_session, issue.id)

    assert stored is not None
    assert stored.gross_xirr is not None
    assert stored.moex_benchmark_secid is None
    assert stored.moex_benchmark_ytm is None
    assert stored.spread_to_moex_bps is None
    assert stored.metrics_skip_reason is MetricsSkipReason.MISSING_BENCHMARK


async def test_non_positive_nominal_is_incomplete_data_not_calculation_error(
    db_session: AsyncSession, factory: Any
) -> None:
    """Нулевой номинал (как у DLNA3) → incomplete_data, а не calculation_error."""
    issuer = await factory.issuer(db_session)
    await factory.ofz_curve(db_session)
    issue = await factory.issue(db_session, issuer, cashflows=COUPON_FLOWS)
    issue.nominal = Decimal("0.00")
    await db_session.flush()

    report = await recompute_metrics(db_session, as_of=AS_OF)
    stored = await _metrics_row(db_session, issue.id)

    assert report.metrics_written == 0
    assert report.issues_skipped == 1
    assert stored is not None
    assert stored.gross_xirr is None
    assert stored.metrics_skip_reason is MetricsSkipReason.INCOMPLETE_DATA


async def test_hygiene_skip_reasons_take_precedence_over_extraction_status(
    db_session: AsyncSession, factory: Any
) -> None:
    """non_debt_instrument и document_unavailable приоритетнее needs_extraction и needs_review."""
    issuer = await factory.issuer(db_session)
    await factory.ofz_curve(db_session)

    scanned = await factory.issue(db_session, issuer, external_id="SCAN-1")
    scanned.extraction_status = ExtractionStatus.NEEDS_REVIEW
    scanned.document_unavailable_reason = DocumentUnavailableReason.SCANNED_DOCUMENT

    non_debt = await factory.issue(db_session, issuer, external_id="MINETOKEN-1")
    non_debt.extraction_status = ExtractionStatus.NEEDS_EXTRACTION
    non_debt.instrument_kind = InstrumentKind.COMMODITY_HYBRID
    non_debt.document_unavailable_reason = DocumentUnavailableReason.EMPTY_URL

    await db_session.flush()
    scanned_id, non_debt_id = scanned.id, non_debt.id
    await recompute_metrics(db_session, as_of=AS_OF)

    scanned_metrics = await _metrics_row(db_session, scanned_id)
    assert scanned_metrics is not None
    assert scanned_metrics.metrics_skip_reason is MetricsSkipReason.DOCUMENT_UNAVAILABLE

    non_debt_metrics = await _metrics_row(db_session, non_debt_id)
    assert non_debt_metrics is not None
    assert non_debt_metrics.metrics_skip_reason is MetricsSkipReason.NON_DEBT_INSTRUMENT
