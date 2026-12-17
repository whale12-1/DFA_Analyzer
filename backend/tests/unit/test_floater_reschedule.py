"""Тесты пересчёта графика флоатера по живой ключевой ставке и НДФЛ по плоской ставке."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from domain.cashflow import CashFlow, InvestmentPosition
from domain.schedule import (
    ScheduleError,
    build_coupon_schedule,
    floater_rate_percent,
    rescale_coupon_flows,
)
from domain.tax import net_position_flat
from domain.types import FlowType


def _floater_flows(key_rate: str = "16.50", spread: str = "1.75") -> tuple[CashFlow, ...]:
    rate = floater_rate_percent(key_rate_percent=key_rate, spread_percent=spread)
    return build_coupon_schedule(
        nominal=Decimal("1000"),
        annual_rate_percent=rate,
        placement_date=date(2026, 3, 5),
        maturity_date=date(2028, 3, 5),
        payments_per_year=4,
    )


def test_rescale_keeps_dates_and_redemption() -> None:
    flows = _floater_flows()
    rescaled = rescale_coupon_flows(
        flows,
        nominal=Decimal("1000"),
        annual_rate_percent=Decimal("16.00"),
        acquisition_date=date(2026, 3, 5),
    )

    assert [flow.payment_date for flow in flows] == [flow.payment_date for flow in rescaled]
    assert sum(flow.amount for flow in flows if flow.flow_type is FlowType.REDEMPTION) == sum(
        flow.amount for flow in rescaled if flow.flow_type is FlowType.REDEMPTION
    )
    assert sum(flow.amount for flow in rescaled if flow.flow_type is FlowType.COUPON) < sum(
        flow.amount for flow in flows if flow.flow_type is FlowType.COUPON
    )


def test_live_key_rate_changes_floater_income() -> None:
    """Ставка 14.00% + 1.75% даёт меньший купон, чем допущение 16.50% + 1.75%."""
    stored = _floater_flows(key_rate="16.50")
    live = rescale_coupon_flows(
        stored,
        nominal=Decimal("1000"),
        annual_rate_percent=floater_rate_percent(key_rate_percent="14.00", spread_percent="1.75"),
        acquisition_date=date(2026, 3, 5),
    )

    stored_coupons = sum(flow.amount for flow in stored if flow.flow_type is FlowType.COUPON)
    live_coupons = sum(flow.amount for flow in live if flow.flow_type is FlowType.COUPON)
    expected = (stored_coupons * Decimal("15.75") / Decimal("18.25")).quantize(Decimal("0.01"))
    # Каждый купон округляется до копеек отдельно: допускаем 10 копеек расхождения.
    assert abs(live_coupons - expected) <= Decimal("0.10")
    assert live_coupons < stored_coupons


def test_rescale_skips_zero_amount_coupons() -> None:
    flows = (
        CashFlow(payment_date=date(2026, 6, 5), amount=Decimal("0.01"), flow_type=FlowType.COUPON),
        CashFlow(
            payment_date=date(2026, 6, 5), amount=Decimal("1000.00"), flow_type=FlowType.REDEMPTION
        ),
    )

    rescaled = rescale_coupon_flows(
        flows,
        nominal=Decimal("1000"),
        annual_rate_percent=Decimal("0"),
        acquisition_date=date(2026, 3, 5),
    )

    assert [flow.flow_type for flow in rescaled] == [FlowType.REDEMPTION]


def test_rescale_keeps_past_coupons_untouched_with_as_of() -> None:
    """Прошедшие выплаты (payment_date <= as_of) не переписываются задним числом."""
    stored = _floater_flows(key_rate="16.50")
    as_of = date(2026, 10, 1)
    # Новая ставка ниже: прошлые купоны должны остаться прежними, будущие — меньше.
    rescaled = rescale_coupon_flows(
        stored,
        nominal=Decimal("1000"),
        annual_rate_percent=floater_rate_percent(key_rate_percent="10.00", spread_percent="1.75"),
        acquisition_date=date(2026, 3, 5),
        as_of=as_of,
    )

    stored_coupons = {
        flow.payment_date: flow.amount for flow in stored if flow.flow_type is FlowType.COUPON
    }
    rescaled_coupons = {
        flow.payment_date: flow.amount for flow in rescaled if flow.flow_type is FlowType.COUPON
    }
    past = [day for day in stored_coupons if day <= as_of]
    future = [day for day in stored_coupons if day > as_of]
    assert past and future
    for day in past:
        assert rescaled_coupons[day] == stored_coupons[day]
    for day in future:
        assert rescaled_coupons[day] < stored_coupons[day]


def test_rescale_rejects_negative_rate() -> None:
    with pytest.raises(ScheduleError):
        rescale_coupon_flows(
            _floater_flows(),
            nominal=Decimal("1000"),
            annual_rate_percent=Decimal("-1"),
            acquisition_date=date(2026, 3, 5),
        )


def test_net_position_flat_matches_rate_scenario() -> None:
    position = InvestmentPosition(
        invested_amount=Decimal("1000.00"),
        acquisition_date=date(2026, 1, 1),
        receipts=(
            CashFlow(
                payment_date=date(2026, 7, 1), amount=Decimal("100.00"), flow_type=FlowType.COUPON
            ),
            CashFlow(
                payment_date=date(2027, 1, 1),
                amount=Decimal("1000.00"),
                flow_type=FlowType.REDEMPTION,
            ),
        ),
    )

    net_13 = net_position_flat(position, rate=Decimal("0.13"))
    net_15 = net_position_flat(position, rate=Decimal("0.15"))

    assert net_13.receipts[0].amount == Decimal("87.00")
    assert net_15.receipts[0].amount == Decimal("85.00")
    # При погашении базой является только дисконт: 1000 − 1000 = 0.
    assert net_13.receipts[1].amount == Decimal("1000.00")


def test_net_position_flat_validates_rate() -> None:
    position = InvestmentPosition(
        invested_amount=Decimal("1000.00"),
        acquisition_date=date(2026, 1, 1),
        receipts=(
            CashFlow(
                payment_date=date(2026, 7, 1), amount=Decimal("100.00"), flow_type=FlowType.COUPON
            ),
        ),
    )

    with pytest.raises(ValueError, match="Ставка НДФЛ"):
        net_position_flat(position, rate=Decimal("13"))
