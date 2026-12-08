"""Тесты НДФЛ: прогрессивная шкала, налоговая база, очистка потока после налога."""

from __future__ import annotations

from decimal import Decimal

from domain.cashflow import InvestmentPosition
from domain.tax import (
    NDFL_BASE_RATE,
    ndfl_amount,
    ndfl_rate_for_income,
    net_position,
    net_receipts,
)


def test_flat_rate_below_threshold() -> None:
    assert ndfl_rate_for_income(Decimal("1000000")) == NDFL_BASE_RATE


def test_effective_rate_grows_above_threshold() -> None:
    effective = ndfl_rate_for_income(Decimal("10000000"))
    assert Decimal("0.13") < effective < Decimal("0.15")


def test_zero_income_has_zero_rate() -> None:
    assert ndfl_rate_for_income(Decimal("0")) == Decimal("0")


def test_ndfl_amount_for_small_coupon() -> None:
    assert ndfl_amount(Decimal("1000")) == Decimal("130.00")


def test_ndfl_amount_uses_progressive_brackets() -> None:
    # 5 млн по 13% + 1 млн по 15% = 650 000 + 150 000
    assert ndfl_amount(Decimal("6000000")) == Decimal("800000.00")


def test_ndfl_amount_applies_progressive_rate_when_limit_exhausted() -> None:
    assert ndfl_amount(Decimal("1000000"), already_taxed_income=Decimal("5000000")) == Decimal(
        "150000.00"
    )


def test_net_receipts_tax_only_discount_income(discount_position: InvestmentPosition) -> None:
    """Для дисконтного выпуска налог берётся с дохода (1000 − 905), а не с номинала."""
    receipts = net_receipts(discount_position)
    assert len(receipts) == 1
    assert receipts[0].amount == Decimal("987.65")


def test_net_position_keeps_invested_amount(par_bond_position: InvestmentPosition) -> None:
    net = net_position(par_bond_position)
    assert net.invested_amount == par_bond_position.invested_amount
    assert net.total_received < par_bond_position.total_received
