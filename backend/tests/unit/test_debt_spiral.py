"""Тесты детектора «долговой спирали» по выпускам ЦФА (домен, без I/O).

Проверяются четыре объяснимых сигнала: рефинансирование встык, серийные займы,
рост стоимости фондирования и высокий объём активных ЦФА относительно
капитала/выручки.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.debt_spiral import (
    DFA_VOLUME_CODE,
    FUNDING_COST_CODE,
    REFINANCING_CODE,
    SERIAL_CODE,
    DfaIssueSnapshot,
    detect_debt_spiral,
)
from domain.types import CouponType, RiskSeverity


def _issue(
    external_id: str,
    *,
    placement: date,
    maturity: date,
    volume: str = "100",
    coupon_rate: str | None = None,
    floater_spread: str | None = None,
) -> DfaIssueSnapshot:
    """Снимок выпуска с заданными датами и параметром ставки."""
    return DfaIssueSnapshot(
        external_id=external_id,
        placement_date=placement,
        maturity_date=maturity,
        issue_volume=Decimal(volume),
        coupon_rate=None if coupon_rate is None else Decimal(coupon_rate),
        floater_spread=None if floater_spread is None else Decimal(floater_spread),
        coupon_type=(
            CouponType.FIXED
            if coupon_rate is not None
            else CouponType.FLOATER
            if floater_spread is not None
            else None
        ),
    )


def test_refinancing_back_to_back_is_detected() -> None:
    issues = (
        _issue("OLD", placement=date(2025, 1, 15), maturity=date(2026, 1, 15)),
        _issue("NEW", placement=date(2026, 1, 20), maturity=date(2027, 1, 20)),
    )

    assessment = detect_debt_spiral(issues)

    signal = next(item for item in assessment.signals if item.code == REFINANCING_CODE)
    assert signal.severity is RiskSeverity.MEDIUM
    assert "NEW" in signal.detail
    assert "OLD" in signal.detail
    assert assessment.has_signals is True
    assert assessment.signal_count == 1


def test_far_apart_issues_are_not_refinancing() -> None:
    issues = (
        _issue("OLD", placement=date(2025, 1, 15), maturity=date(2025, 6, 1)),
        _issue("NEW", placement=date(2026, 1, 20), maturity=date(2027, 1, 20)),
    )

    assert REFINANCING_CODE not in detect_debt_spiral(issues).codes


def test_serial_borrowing_uses_sliding_year_window() -> None:
    issues = tuple(
        _issue(f"S{index}", placement=month, maturity=date(month.year + 1, month.month, 10))
        for index, month in enumerate(
            (date(2026, 1, 10), date(2026, 4, 10), date(2026, 8, 10)),
            start=1,
        )
    )

    assessment = detect_debt_spiral(issues)

    signal = next(item for item in assessment.signals if item.code == SERIAL_CODE)
    assert "3 выпуска" in signal.detail
    assert SERIAL_CODE in assessment.codes


def test_two_issues_are_not_a_series() -> None:
    issues = (
        _issue("A", placement=date(2026, 1, 10), maturity=date(2027, 1, 10)),
        _issue("B", placement=date(2026, 4, 10), maturity=date(2027, 4, 10)),
    )

    assert SERIAL_CODE not in detect_debt_spiral(issues).codes


def test_funding_cost_growth_is_detected_in_basis_points() -> None:
    issues = (
        _issue("OLD", placement=date(2025, 1, 10), maturity=date(2026, 1, 10), coupon_rate="16"),
        _issue("NEW", placement=date(2026, 3, 10), maturity=date(2027, 3, 10), coupon_rate="19"),
    )

    signal = next(
        item for item in detect_debt_spiral(issues).signals if item.code == FUNDING_COST_CODE
    )
    assert "+300 б.п." in signal.detail
    assert "ставка купона" in signal.detail


def test_small_funding_growth_is_not_a_signal() -> None:
    issues = (
        _issue("OLD", placement=date(2025, 1, 10), maturity=date(2026, 1, 10), coupon_rate="16"),
        _issue("NEW", placement=date(2026, 3, 10), maturity=date(2027, 3, 10), coupon_rate="17.5"),
    )

    assert FUNDING_COST_CODE not in detect_debt_spiral(issues).codes


def test_floater_spread_growth_is_detected() -> None:
    issues = (
        _issue(
            "OLD",
            placement=date(2025, 1, 10),
            maturity=date(2026, 1, 10),
            floater_spread="1.0",
        ),
        _issue(
            "NEW",
            placement=date(2026, 3, 10),
            maturity=date(2027, 3, 10),
            floater_spread="3.5",
        ),
    )

    signal = next(
        item for item in detect_debt_spiral(issues).signals if item.code == FUNDING_COST_CODE
    )
    assert "спред к ключевой ставке" in signal.detail
    assert "+250 б.п." in signal.detail


def test_dfa_volume_relative_to_revenue_and_equity() -> None:
    issues = (_issue("BIG", placement=date(2026, 1, 10), maturity=date(2027, 1, 10), volume="600"),)

    assessment = detect_debt_spiral(issues, revenue=Decimal("1000"), equity=Decimal("10000"))

    signal = next(item for item in assessment.signals if item.code == DFA_VOLUME_CODE)
    assert "60.0%" in signal.detail
    assert "годовой выручки" in signal.detail
    assert assessment.active_dfa_volume == Decimal("600")


def test_dfa_volume_relative_to_equity_only() -> None:
    issues = (_issue("BIG", placement=date(2026, 1, 10), maturity=date(2027, 1, 10), volume="600"),)

    assessment = detect_debt_spiral(issues, equity=Decimal("1000"))

    signal = next(item for item in assessment.signals if item.code == DFA_VOLUME_CODE)
    assert "60.0% собственного капитала" in signal.detail


def test_small_dfa_volume_has_no_signal() -> None:
    issues = (
        _issue("SMALL", placement=date(2026, 1, 10), maturity=date(2027, 1, 10), volume="10"),
    )

    assessment = detect_debt_spiral(issues, revenue=Decimal("1000"), equity=Decimal("10000"))

    assert assessment.signals == ()
    assert assessment.has_signals is False


def test_active_volume_ignores_repaid_issues() -> None:
    issues = (
        _issue("REPAID", placement=date(2024, 1, 1), maturity=date(2025, 1, 1), volume="500"),
        _issue("ACTIVE", placement=date(2026, 1, 1), maturity=date(2028, 1, 1), volume="300"),
    )

    assessment = detect_debt_spiral(issues, reference_date=date(2026, 6, 1))

    assert assessment.active_dfa_volume == Decimal("300")
    assert assessment.issues_considered == 2


def test_unknown_volumes_give_none_active_volume() -> None:
    issues = (
        DfaIssueSnapshot(
            external_id="NO-VOLUME",
            placement_date=date(2026, 1, 1),
            maturity_date=date(2027, 1, 1),
        ),
    )

    assessment = detect_debt_spiral(issues)

    assert assessment.active_dfa_volume is None
    assert assessment.signals == ()
