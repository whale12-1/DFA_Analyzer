"""Тесты метрик доходности и спреда к облигации-бенчмарку."""

from __future__ import annotations

from decimal import Decimal

from domain.cashflow import InvestmentPosition
from domain.returns import (
    classify_premium,
    effective_yield_percent,
    net_effective_yield_percent,
    spread_to_benchmark_bps,
    summarize_yields,
)
from domain.types import PremiumClass


def test_gross_yield_is_close_to_coupon_rate(par_bond_position: InvestmentPosition) -> None:
    """Полугодовые купоны реинвестируются, поэтому XIRR чуть выше номинальной ставки.

    17.2% годовых с выплатой 2 раза в год => эффективная доходность (1 + 0.086)^2 - 1 ≈ 17.9%.
    """
    gross = effective_yield_percent(par_bond_position)
    assert Decimal("17.8") < gross < Decimal("18.1")


def test_net_yield_is_lower_than_gross(par_bond_position: InvestmentPosition) -> None:
    gross = effective_yield_percent(par_bond_position)
    net = net_effective_yield_percent(par_bond_position)
    assert net < gross
    # 13% НДФЛ уменьшают доходность примерно на 2.4 п.п.
    assert Decimal("15.2") < net < Decimal("15.8")


def test_spread_to_benchmark_in_basis_points() -> None:
    assert spread_to_benchmark_bps(Decimal("17.20"), Decimal("16.10")) == Decimal("110")


def test_spread_is_negative_when_issue_is_cheaper() -> None:
    assert spread_to_benchmark_bps(Decimal("15.40"), Decimal("16.10")) == Decimal("-70")


def test_premium_classification_thresholds() -> None:
    assert classify_premium(None) is None
    assert classify_premium(Decimal("-100")) is PremiumClass.NEGATIVE
    assert classify_premium(Decimal("110")) is PremiumClass.INLINE
    assert classify_premium(Decimal("150")) is PremiumClass.MODERATE
    assert classify_premium(Decimal("400")) is PremiumClass.HIGH
    assert classify_premium(Decimal("800")) is PremiumClass.CRITICAL


def test_summary_contains_tax_and_income(par_bond_position: InvestmentPosition) -> None:
    summary = summarize_yields(par_bond_position)
    assert summary.tax_amount > Decimal("0")
    assert summary.coupon_income == Decimal("172.00")
    assert summary.total_income > Decimal("0")
    assert summary.yield_net_percent < summary.yield_gross_percent
