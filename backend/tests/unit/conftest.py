"""Общие фикстуры юнит-тестов (только домен, без БД и сети)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from domain.cashflow import CashFlow, InvestmentPosition
from domain.types import FlowType


@pytest.fixture
def par_bond_position() -> InvestmentPosition:
    """Полугодовой купонный выпуск: 1000 ₽ под 17.2% на 1 год, покупка по номиналу."""
    return InvestmentPosition(
        invested_amount=Decimal("1000.00"),
        acquisition_date=date(2026, 1, 1),
        receipts=(
            CashFlow(
                payment_date=date(2026, 7, 1),
                amount=Decimal("86.00"),
                flow_type=FlowType.COUPON,
            ),
            CashFlow(
                payment_date=date(2027, 1, 1),
                amount=Decimal("86.00"),
                flow_type=FlowType.COUPON,
            ),
            CashFlow(
                payment_date=date(2027, 1, 1),
                amount=Decimal("1000.00"),
                flow_type=FlowType.REDEMPTION,
            ),
        ),
    )


@pytest.fixture
def discount_position() -> InvestmentPosition:
    """Дисконтный выпуск: покупка за 905 ₽, погашение 1000 ₽ через 181 день."""
    return InvestmentPosition(
        invested_amount=Decimal("905.00"),
        acquisition_date=date(2026, 1, 20),
        receipts=(
            CashFlow(
                payment_date=date(2026, 7, 20),
                amount=Decimal("1000.00"),
                flow_type=FlowType.REDEMPTION,
            ),
        ),
    )
