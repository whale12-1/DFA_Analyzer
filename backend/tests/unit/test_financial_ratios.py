"""Тесты коэффициентов финансовой отчётности (домен, только ``Decimal``).

Проверяются три обязательных правила: отсутствующая строка баланса не
подменяется нулём, деления на ноль не происходит (``equity <= 0`` → флаг
``negative_equity``), а динамика год к году считается только между соседними
отчётными годами.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from domain.money import MoneyError
from domain.ratios import FinancialYear, compute_financial_ratios, single_year_ratios


def test_full_year_ratios() -> None:
    ratios = single_year_ratios(
        FinancialYear(
            year=2025,
            revenue=Decimal("1000"),
            net_profit=Decimal("100"),
            total_debt=Decimal("500"),
            short_term_debt=Decimal("200"),
            long_term_debt=Decimal("300"),
            equity=Decimal("400"),
            cash=Decimal("50"),
        )
    )

    assert ratios.year == 2025
    assert ratios.debt_to_equity == Decimal("1.25")
    assert ratios.debt_to_revenue == Decimal("0.5")
    assert ratios.short_term_debt_share == Decimal("0.4")
    assert ratios.cash_to_short_term_debt == Decimal("0.25")
    assert ratios.net_margin == Decimal("0.1")
    assert ratios.negative_equity is False
    assert ratios.has_data is True
    assert ratios.revenue_yoy_percent is None


def test_missing_lines_are_not_replaced_with_zero() -> None:
    ratios = single_year_ratios(FinancialYear(year=2025))

    assert ratios.debt_to_equity is None
    assert ratios.debt_to_revenue is None
    assert ratios.short_term_debt_share is None
    assert ratios.cash_to_short_term_debt is None
    assert ratios.net_margin is None


def test_negative_equity_sets_flag_and_skips_leverage() -> None:
    ratios = single_year_ratios(
        FinancialYear(
            year=2025,
            revenue=Decimal("1000"),
            total_debt=Decimal("500"),
            equity=Decimal("-100"),
        )
    )

    assert ratios.negative_equity is True
    assert ratios.debt_to_equity is None
    assert ratios.debt_to_revenue == Decimal("0.5")


def test_zero_denominators_do_not_divide() -> None:
    ratios = single_year_ratios(
        FinancialYear(
            year=2025,
            revenue=Decimal("0"),
            net_profit=Decimal("5"),
            total_debt=Decimal("100"),
            short_term_debt=Decimal("0"),
            equity=Decimal("0"),
            cash=Decimal("10"),
        )
    )

    assert ratios.negative_equity is True
    assert ratios.debt_to_equity is None
    assert ratios.debt_to_revenue is None
    assert ratios.net_margin is None
    assert ratios.short_term_debt_share == Decimal("0")
    assert ratios.cash_to_short_term_debt is None


def test_yoy_percent_uses_adjacent_years() -> None:
    ratios = compute_financial_ratios(
        [
            FinancialYear(year=2024, revenue=Decimal("500"), net_profit=Decimal("-100")),
            FinancialYear(year=2025, revenue=Decimal("750"), net_profit=Decimal("50")),
        ]
    )

    assert ratios.year == 2025
    assert ratios.revenue_yoy_percent == Decimal("50")
    # Выход из убытка: знаменатель по модулю, поэтому рост виден как +150%.
    assert ratios.net_profit_yoy_percent == Decimal("150")


def test_yoy_is_none_when_years_are_not_adjacent() -> None:
    ratios = compute_financial_ratios(
        [
            FinancialYear(year=2023, revenue=Decimal("100")),
            FinancialYear(year=2025, revenue=Decimal("200")),
        ]
    )

    assert ratios.year == 2025
    assert ratios.revenue_yoy_percent is None
    assert ratios.net_profit_yoy_percent is None
    assert ratios.years_available == 2


def test_empty_rows_are_skipped() -> None:
    ratios = compute_financial_ratios(
        [
            FinancialYear(year=2023, revenue=Decimal("100"), equity=Decimal("10")),
            FinancialYear(
                year=2025,
                equity=Decimal("0"),
                cash=Decimal("0"),
                total_assets=Decimal("0"),
            ),
        ]
    )

    assert ratios.year == 2023
    assert ratios.years_available == 2
    assert ratios.negative_equity is False


def test_no_financials_returns_empty_ratios() -> None:
    ratios = compute_financial_ratios([])

    assert ratios.has_data is False
    assert ratios.year is None
    assert ratios.years_available == 0


def test_float_is_rejected() -> None:
    with pytest.raises(MoneyError):
        single_year_ratios(FinancialYear(year=2025, revenue=1.5))  # type: ignore[arg-type]
