"""Тесты денежных примитивов, потоков и позиции инвестора (границы Decimal/float)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from domain.cashflow import CashFlow, CashFlowError, InvestmentPosition, MoneyFlow
from domain.money import MoneyError, ensure_decimal, safe_divide
from domain.types import FlowType


def test_float_is_rejected() -> None:
    with pytest.raises(MoneyError, match="float запрещён"):
        ensure_decimal(0.1)


def test_string_and_int_are_converted() -> None:
    assert ensure_decimal("1000.50") == Decimal("1000.50")
    assert ensure_decimal(1000) == Decimal("1000")


def test_bool_is_rejected() -> None:
    with pytest.raises(MoneyError):
        ensure_decimal(True)


def test_safe_divide_returns_default_on_zero() -> None:
    assert safe_divide(Decimal("10"), Decimal("0")) == Decimal("0")


def test_zero_flow_is_rejected() -> None:
    with pytest.raises(CashFlowError, match="Нулевой"):
        MoneyFlow(payment_date=date(2026, 1, 1), amount=Decimal("0"))


def test_negative_coupon_is_rejected() -> None:
    with pytest.raises(CashFlowError, match="Купонная выплата"):
        CashFlow(
            payment_date=date(2026, 1, 1),
            amount=Decimal("-10"),
            flow_type=FlowType.COUPON,
        )


def test_non_positive_redemption_is_rejected() -> None:
    with pytest.raises(CashFlowError, match="Погашение"):
        CashFlow(
            payment_date=date(2026, 1, 1),
            amount=Decimal("-5.00"),
            flow_type=FlowType.REDEMPTION,
        )


def test_position_receipt_before_acquisition_is_rejected() -> None:
    with pytest.raises(CashFlowError, match="раньше даты приобретения"):
        InvestmentPosition(
            invested_amount=Decimal("1000"),
            acquisition_date=date(2026, 2, 1),
            receipts=(
                CashFlow(
                    payment_date=date(2026, 1, 1),
                    amount=Decimal("10"),
                    flow_type=FlowType.COUPON,
                ),
            ),
        )


def test_position_without_receipts_is_rejected() -> None:
    with pytest.raises(CashFlowError, match="хотя бы одну выплату"):
        InvestmentPosition(
            invested_amount=Decimal("1000"),
            acquisition_date=date(2026, 1, 1),
            receipts=(),
        )


def test_position_flows_start_with_outflow(par_bond_position: InvestmentPosition) -> None:
    flows = par_bond_position.flows
    assert flows[0].amount == Decimal("-1000.00")
    assert flows[0].payment_date == par_bond_position.acquisition_date
    assert all(flow.amount > 0 for flow in flows[1:])
