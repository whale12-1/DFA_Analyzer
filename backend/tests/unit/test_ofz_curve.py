"""Тесты интерполяции кривой ОФЗ (G-curve) и G-spread."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from domain.ofz import (
    CurveError,
    YieldCurvePoint,
    days_to_maturity,
    interpolate_ofz_yield,
    lookup_ofz_yield,
    normalize_curve,
    spread_to_ofz_bps,
    years_to_maturity,
)

CURVE = (
    YieldCurvePoint(tenor_years=Decimal("0.25"), ytm_percent=Decimal("14.78")),
    YieldCurvePoint(tenor_years=Decimal("1"), ytm_percent=Decimal("14.70")),
    YieldCurvePoint(tenor_years=Decimal("3"), ytm_percent=Decimal("15.89")),
    YieldCurvePoint(tenor_years=Decimal("10"), ytm_percent=Decimal("17.35")),
)


def test_interpolation_returns_exact_point() -> None:
    assert interpolate_ofz_yield(CURVE, Decimal("3")) == Decimal("15.8900")


def test_interpolation_is_linear_between_points() -> None:
    # Середина между 1 годом (14.70) и 3 годами (15.89) → 15.295
    assert interpolate_ofz_yield(CURVE, Decimal("2")) == Decimal("15.2950")


def test_interpolation_clamps_below_shortest_tenor() -> None:
    assert interpolate_ofz_yield(CURVE, Decimal("0.1")) == Decimal("14.7800")


def test_interpolation_clamps_above_longest_tenor() -> None:
    assert interpolate_ofz_yield(CURVE, Decimal("30")) == Decimal("17.3500")


def test_interpolation_returns_none_for_empty_curve() -> None:
    assert interpolate_ofz_yield((), Decimal("1")) is None


def test_lookup_marks_clamping_at_short_edge() -> None:
    """Срок ниже 0.25 г. «зажат» к краю кривой и явно помечен."""
    quote = lookup_ofz_yield(CURVE, Decimal("0.1"))

    assert quote is not None
    assert quote.ytm_percent == Decimal("14.7800")
    assert quote.clamped is True
    assert quote.clamped_edge == "short"


def test_lookup_marks_clamping_at_long_edge() -> None:
    quote = lookup_ofz_yield(CURVE, Decimal("30"))

    assert quote is not None
    assert quote.ytm_percent == Decimal("17.3500")
    assert quote.clamped is True
    assert quote.clamped_edge == "long"


def test_lookup_interior_point_is_not_clamped() -> None:
    quote = lookup_ofz_yield(CURVE, Decimal("2"))

    assert quote is not None
    assert quote.ytm_percent == Decimal("15.2950")
    assert quote.clamped is False
    assert quote.clamped_edge is None


def test_lookup_exact_boundary_point_is_not_clamped() -> None:
    """Точное попадание в крайнюю точку кривой — не клэмпинг."""
    quote = lookup_ofz_yield(CURVE, Decimal("0.25"))

    assert quote is not None
    assert quote.ytm_percent == Decimal("14.7800")
    assert quote.clamped is False


def test_lookup_returns_none_for_empty_curve() -> None:
    assert lookup_ofz_yield((), Decimal("1")) is None


def test_normalize_curve_sorts_and_deduplicates() -> None:
    curve = normalize_curve(
        [
            YieldCurvePoint(tenor_years=Decimal("10"), ytm_percent=Decimal("17.35")),
            YieldCurvePoint(tenor_years=Decimal("0.25"), ytm_percent=Decimal("14.78")),
            YieldCurvePoint(tenor_years=Decimal("10"), ytm_percent=Decimal("17.40")),
        ]
    )

    assert [point.tenor_years for point in curve] == [Decimal("0.25"), Decimal("10")]
    assert curve[-1].ytm_percent == Decimal("17.40")


def test_normalize_curve_rejects_negative_tenor() -> None:
    with pytest.raises(CurveError):
        normalize_curve([YieldCurvePoint(tenor_years=Decimal("-1"), ytm_percent=Decimal("10"))])


def test_years_and_days_to_maturity() -> None:
    assert years_to_maturity(as_of=date(2026, 12, 9), maturity_date=date(2027, 12, 9)) == Decimal(
        "1.0000"
    )
    assert days_to_maturity(as_of=date(2026, 12, 9), maturity_date=date(2027, 12, 9)) == 365
    assert days_to_maturity(as_of=date(2026, 12, 9), maturity_date=date(2026, 1, 1)) == 0
    assert years_to_maturity(as_of=date(2026, 12, 9), maturity_date=date(2026, 1, 1)) == Decimal(
        "0"
    )


def test_spread_to_ofz_bps() -> None:
    assert spread_to_ofz_bps(Decimal("22.71"), Decimal("15.29")) == Decimal("742")
    assert spread_to_ofz_bps("17.9398", "15.2950") == Decimal("264")


def test_spread_to_ofz_bps_without_curve() -> None:
    assert spread_to_ofz_bps(Decimal("22.71"), None) is None


def test_interpolation_from_real_moex_curve_values() -> None:
    """Реальные точки MOEX ISS (zcyc) на 2026-12-09."""
    curve = (
        YieldCurvePoint(tenor_years=Decimal("0.25"), ytm_percent=Decimal("14.7825")),
        YieldCurvePoint(tenor_years=Decimal("1"), ytm_percent=Decimal("14.6974")),
        YieldCurvePoint(tenor_years=Decimal("3"), ytm_percent=Decimal("15.8927")),
        YieldCurvePoint(tenor_years=Decimal("5"), ytm_percent=Decimal("16.6896")),
    )

    one_and_half = interpolate_ofz_yield(curve, Decimal("1.5"))

    assert one_and_half is not None
    assert Decimal("14.6974") < one_and_half < Decimal("15.8927")
