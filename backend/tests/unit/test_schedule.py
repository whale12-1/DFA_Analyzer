"""Тесты построения графиков платежей и производственного календаря."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from domain.calendar import add_months, is_business_day, previous_business_day
from domain.schedule import (
    ScheduleError,
    build_coupon_schedule,
    build_discount_schedule,
    coupon_period_dates,
    discount_rate_percent,
    floater_rate_percent,
    placement_investment,
)
from domain.types import FlowType


def test_coupon_schedule_contains_coupons_and_redemption() -> None:
    flows = build_coupon_schedule(
        nominal=Decimal("1000"),
        annual_rate_percent=Decimal("17.2"),
        placement_date=date(2026, 2, 10),
        maturity_date=date(2027, 2, 10),
        payments_per_year=2,
    )
    coupons = [flow for flow in flows if flow.flow_type is FlowType.COUPON]
    redemptions = [flow for flow in flows if flow.flow_type is FlowType.REDEMPTION]
    assert len(coupons) == 2
    assert len(redemptions) == 1
    assert redemptions[0].amount == Decimal("1000.00")
    total_coupons = sum(flow.amount for flow in coupons)
    assert Decimal("170") < total_coupons < Decimal("174")


def test_discount_schedule_has_single_redemption() -> None:
    flows = build_discount_schedule(
        nominal=Decimal("1000"),
        placement_date=date(2026, 1, 20),
        maturity_date=date(2026, 7, 20),
    )
    assert len(flows) == 1
    assert flows[0].flow_type is FlowType.REDEMPTION
    assert flows[0].amount == Decimal("1000.00")


def test_schedule_rejects_maturity_before_placement() -> None:
    with pytest.raises(ScheduleError, match="позже размещения"):
        build_coupon_schedule(
            nominal=Decimal("1000"),
            annual_rate_percent=Decimal("10"),
            placement_date=date(2026, 5, 1),
            maturity_date=date(2026, 4, 1),
        )


def test_schedule_rejects_unsupported_frequency() -> None:
    with pytest.raises(ScheduleError, match="payments_per_year"):
        coupon_period_dates(
            placement_date=date(2026, 1, 1),
            maturity_date=date(2027, 1, 1),
            payments_per_year=3,
        )


def test_holiday_is_not_a_business_day() -> None:
    assert is_business_day(date(2026, 1, 1)) is False  # Новый год
    assert is_business_day(date(2026, 2, 23)) is False  # День защитника Отечества
    assert is_business_day(date(2026, 2, 24)) is True


def test_payment_date_shifts_to_previous_business_day() -> None:
    # 2026-03-08 — воскресенье, значит выплата переносится на пятницу 06.03
    assert previous_business_day(date(2026, 3, 8)) == date(2026, 3, 6)


def test_add_months_clamps_to_month_end() -> None:
    assert add_months(date(2026, 3, 31), 1) == date(2026, 4, 30)
    assert add_months(date(2026, 12, 15), 1) == date(2027, 1, 15)


def test_placement_investment_and_discount_rate() -> None:
    assert placement_investment(
        nominal=Decimal("1000"), placement_price_percent=Decimal("90.5")
    ) == Decimal("905.00")
    assert discount_rate_percent(
        nominal=Decimal("1000"), placement_price_percent=Decimal("90.5")
    ) == Decimal("9.5")


def test_floater_rate_is_key_rate_plus_spread() -> None:
    assert floater_rate_percent(
        key_rate_percent=Decimal("16.5"), spread_percent=Decimal("1.75")
    ) == Decimal("18.25")
