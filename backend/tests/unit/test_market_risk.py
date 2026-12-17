"""Юнит-тесты рыночного G-spread облигаций эмитента к кривой ОФЗ (домен)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from domain.benchmark import BondCandidate
from domain.market_risk import compute_issuer_gspread
from domain.ofz import YieldCurvePoint
from domain.types import LiquidityTier

AS_OF = date(2026, 12, 10)
CURVE = (
    YieldCurvePoint(tenor_years=Decimal("1"), ytm_percent=Decimal("10")),
    YieldCurvePoint(tenor_years=Decimal("3"), ytm_percent=Decimal("12")),
)


def _bond(
    secid: str,
    *,
    ytm: str,
    years: float = 2.0,
    liquidity: LiquidityTier = LiquidityTier.HIGH,
    is_traded: bool = True,
    num_trades: int | None = None,
    turnover_rub: Decimal | None = None,
) -> BondCandidate:
    """Облигация с погашением через ``years`` лет от даты расчёта."""
    return BondCandidate(
        secid=secid,
        short_name=secid,
        ytm_percent=Decimal(ytm),
        maturity_date=AS_OF + timedelta(days=round(years * 365)),
        liquidity_tier=liquidity,
        is_traded=is_traded,
        num_trades=num_trades,
        turnover_rub=turnover_rub,
    )


def test_single_bond_spread_to_interpolated_ofz() -> None:
    """2 года: ОФЗ интерполируется в 11%, YTM 13.5% → 250 б.п."""
    result = compute_issuer_gspread([_bond("A", ytm="13.5")], CURVE, as_of=AS_OF)

    assert result is not None
    assert result.gspread_bps == Decimal("250")
    assert result.bond_count == 1


def test_median_is_used_across_liquid_bonds() -> None:
    """Медиана двух спредов (250 и 200 б.п.) — 225 б.п."""
    bonds = [
        _bond("A", ytm="13.5"),
        _bond("B", ytm="14.0", years=3.0),
    ]

    result = compute_issuer_gspread(bonds, CURVE, as_of=AS_OF)

    assert result is not None
    assert result.gspread_bps == Decimal("225")
    assert result.secids == ("A", "B")


def test_illiquid_bond_is_ignored_when_liquid_exists() -> None:
    """Аномальная низколиквидная бумага не определяет рыночную оценку."""
    bonds = [
        _bond("LIQUID", ytm="13.0"),  # 200 б.п.
        _bond("ILLIQUID", ytm="30.0", liquidity=LiquidityTier.LOW),  # 1900 б.п.
    ]

    result = compute_issuer_gspread(bonds, CURVE, as_of=AS_OF)

    assert result is not None
    assert result.gspread_bps == Decimal("200")
    assert result.secids == ("LIQUID",)


def test_illiquid_bonds_are_used_when_no_alternative() -> None:
    """Если ликвидных бумаг нет, медиана считается по низколиквидным."""
    result = compute_issuer_gspread(
        [_bond("ONLY", ytm="13.0", liquidity=LiquidityTier.LOW)], CURVE, as_of=AS_OF
    )

    assert result is not None
    assert result.gspread_bps == Decimal("200")


def test_matured_and_untraded_bonds_are_skipped() -> None:
    """Погашенные, неторгуемые и без положительной YTM бумаги не участвуют."""
    bonds = [
        _bond("MATURED", ytm="13.0", years=-0.1),
        _bond("UNTRADED", ytm="13.0", is_traded=False),
        _bond("ZERO", ytm="0"),
    ]

    assert compute_issuer_gspread(bonds, CURVE, as_of=AS_OF) is None


def test_empty_curve_gives_no_market_estimate() -> None:
    """Пустая кривая ОФЗ — рыночная оценка не выдумывается."""
    assert compute_issuer_gspread([_bond("A", ytm="13.5")], (), as_of=AS_OF) is None


def test_bond_without_real_trades_is_ignored() -> None:
    """Бумага с нулевыми сделками/оборотом не участвует в рыночной оценке."""
    bonds = [
        _bond("NOTRADES", ytm="30.0", num_trades=0, turnover_rub=Decimal("0")),
        _bond("TRADED", ytm="13.0", num_trades=42, turnover_rub=Decimal("1000000")),
    ]

    result = compute_issuer_gspread(bonds, CURVE, as_of=AS_OF)

    assert result is not None
    assert result.secids == ("TRADED",)
    assert result.gspread_bps == Decimal("200")


def test_only_zero_trade_bonds_give_no_estimate() -> None:
    bonds = [_bond("NOTRADES", ytm="13.0", num_trades=0, turnover_rub=Decimal("0"))]

    assert compute_issuer_gspread(bonds, CURVE, as_of=AS_OF) is None


def test_garbage_ytm_and_outlier_are_excluded() -> None:
    """YTM 819% (мусор ISS) и относительный выброс не определяют G-spread."""
    bonds = [
        _bond("A", ytm="13.0"),
        _bond("B", ytm="13.2"),
        _bond("C", ytm="13.4"),
        _bond("OUTLIER", ytm="40.0"),
        _bond("GARBAGE", ytm="819.32"),
    ]

    result = compute_issuer_gspread(bonds, CURVE, as_of=AS_OF, key_rate_percent=Decimal("14"))

    assert result is not None
    assert "GARBAGE" not in result.secids
    assert "OUTLIER" not in result.secids
    # Медиана спредов (200, 220, 240 б.п.) = 220 б.п.
    assert result.gspread_bps == Decimal("220")


def test_clamped_curve_edge_is_flagged() -> None:
    """Срок меньше нижней точки кривой (1 г.) — спред приблизительный, clamped=True."""
    result = compute_issuer_gspread([_bond("SHORT", ytm="13.0", years=0.1)], CURVE, as_of=AS_OF)

    assert result is not None
    assert result.gspread_bps == Decimal("300")
    assert result.clamped is True


def test_interior_tenor_is_not_clamped() -> None:
    result = compute_issuer_gspread([_bond("A", ytm="13.5", years=2.0)], CURVE, as_of=AS_OF)

    assert result is not None
    assert result.clamped is False
