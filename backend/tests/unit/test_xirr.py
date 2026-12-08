"""Тесты XIRR: точные значения, граничные случаи, ошибки входных данных."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

import pytest

from domain.cashflow import MoneyFlow
from domain.xirr import XirrError, discount_factor, npv, xirr

TOLERANCE = Decimal("1e-9")


def test_xirr_exact_10_percent_for_one_year() -> None:
    flows = [
        MoneyFlow(payment_date=date(2026, 1, 1), amount=Decimal("-1000")),
        MoneyFlow(payment_date=date(2027, 1, 1), amount=Decimal("1100")),
    ]
    assert abs(xirr(flows) - Decimal("0.1")) < TOLERANCE


def test_xirr_is_zero_when_investment_equals_return() -> None:
    flows = [
        MoneyFlow(payment_date=date(2026, 1, 1), amount=Decimal("-1000")),
        MoneyFlow(payment_date=date(2027, 1, 1), amount=Decimal("1000")),
    ]
    assert abs(xirr(flows)) < TOLERANCE


def test_xirr_of_discount_position_matches_manual_formula() -> None:
    # (1000 / 905) ^ (365 / 181) - 1
    flows = [
        MoneyFlow(payment_date=date(2026, 1, 20), amount=Decimal("-905")),
        MoneyFlow(payment_date=date(2026, 7, 20), amount=Decimal("1000")),
    ]
    result = xirr(flows)
    assert Decimal("0.22") < result < Decimal("0.23")


def test_xirr_requires_flows_in_both_directions() -> None:
    flows = [
        MoneyFlow(payment_date=date(2026, 1, 1), amount=Decimal("100")),
        MoneyFlow(payment_date=date(2026, 7, 1), amount=Decimal("200")),
    ]
    with pytest.raises(XirrError, match="вложений"):
        xirr(flows)


def test_xirr_requires_at_least_two_flows() -> None:
    flows = [MoneyFlow(payment_date=date(2026, 1, 1), amount=Decimal("-1000"))]
    with pytest.raises(XirrError, match="минимум 2"):
        xirr(flows)


def test_discount_factor_is_consistent_with_simple_rate() -> None:
    factor = discount_factor(Decimal("0.1"), days=365)
    assert abs(factor - Decimal(1) / Decimal("1.1")) < TOLERANCE


def test_discount_factor_rejects_rate_at_minus_100_percent() -> None:
    with pytest.raises(XirrError, match="-100%"):
        discount_factor(Decimal("-1"), days=30)


def test_npv_of_flows_at_zero_rate_is_plain_sum() -> None:
    flows = [
        MoneyFlow(payment_date=date(2026, 1, 1), amount=Decimal("-1000")),
        MoneyFlow(payment_date=date(2026, 3, 1), amount=Decimal("400")),
    ]
    assert abs(npv(Decimal("0"), flows) - Decimal("-600")) < TOLERANCE


def test_xirr_handles_unsorted_flows() -> None:
    flows = [
        MoneyFlow(payment_date=date(2027, 1, 1), amount=Decimal("1100")),
        MoneyFlow(payment_date=date(2026, 1, 1), amount=Decimal("-1000")),
    ]
    assert abs(xirr(flows) - Decimal("0.1")) < TOLERANCE


def test_xirr_negative_result_for_loss_making_position() -> None:
    flows = [
        MoneyFlow(payment_date=date(2026, 1, 1), amount=Decimal("-1000")),
        MoneyFlow(payment_date=date(2026, 1, 1) + timedelta(days=365), amount=Decimal("800")),
    ]
    assert abs(xirr(flows) + Decimal("0.2")) < TOLERANCE
