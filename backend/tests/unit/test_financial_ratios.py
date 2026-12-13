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


def test_interest_coverage_from_ebit_and_interest() -> None:
    """Покрытие процентов: (прибыль до налога + проценты) / проценты = 4.0x."""
    ratios = single_year_ratios(
        FinancialYear(
            year=2025,
            revenue=Decimal("1000"),
            net_profit=Decimal("240"),
            interest_expense=Decimal("100"),
            profit_before_tax=Decimal("300"),
        )
    )

    assert ratios.interest_coverage == Decimal("4")
    assert ratios.interest_expense == Decimal("100")


def test_interest_coverage_none_and_zero_are_safe() -> None:
    """Нет данных / нулевые / отрицательные проценты — коэффициент ``None``."""
    assert single_year_ratios(FinancialYear(year=2025)).interest_coverage is None
    assert (
        single_year_ratios(
            FinancialYear(year=2025, profit_before_tax=Decimal("100"), interest_expense=None)
        ).interest_coverage
        is None
    )
    assert (
        single_year_ratios(
            FinancialYear(
                year=2025, profit_before_tax=Decimal("100"), interest_expense=Decimal("0")
            )
        ).interest_coverage
        is None
    )
    assert (
        single_year_ratios(
            FinancialYear(
                year=2025, profit_before_tax=Decimal("100"), interest_expense=Decimal("-5")
            )
        ).interest_coverage
        is None
    )


def test_receivables_pressure_ratios() -> None:
    """Доля дебиторки к выручке, динамика год к году и разрыв с ростом выручки."""
    ratios = compute_financial_ratios(
        [
            FinancialYear(year=2024, revenue=Decimal("1000"), receivables=Decimal("200")),
            FinancialYear(year=2025, revenue=Decimal("1100"), receivables=Decimal("400")),
        ]
    )

    assert ratios.receivables_to_revenue == Decimal("0.3636")
    assert ratios.receivables_yoy_percent == Decimal("100")
    assert ratios.revenue_yoy_percent == Decimal("10")
    assert ratios.receivables_growth_gap == Decimal("90")


def test_receivables_gap_is_none_without_previous_year() -> None:
    """Без соседнего года разрыв роста не выдумывается."""
    ratios = single_year_ratios(
        FinancialYear(year=2025, revenue=Decimal("1000"), receivables=Decimal("500"))
    )

    assert ratios.receivables_to_revenue == Decimal("0.5")
    assert ratios.receivables_yoy_percent is None
    assert ratios.receivables_growth_gap is None
