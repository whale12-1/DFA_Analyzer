"""Тесты подбора облигационного бенчмарка MOEX для выпуска ЦФА."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.benchmark import (
    BondCandidate,
    has_real_trades,
    is_plausible_bond_ytm,
    is_valid_benchmark,
    select_benchmark,
    trim_ytm_outliers,
    ytm_upper_bound,
)
from domain.types import LiquidityTier

AS_OF = date(2026, 12, 9)
TARGET = date(2028, 3, 5)


def _bond(
    secid: str,
    *,
    ytm: str = "16.50",
    maturity: date = TARGET,
    tier: LiquidityTier = LiquidityTier.HIGH,
    traded: bool = True,
    trades: int | None = None,
    turnover: Decimal | None = None,
) -> BondCandidate:
    return BondCandidate(
        secid=secid,
        short_name=secid,
        ytm_percent=Decimal(ytm),
        maturity_date=maturity,
        liquidity_tier=tier,
        is_traded=traded,
        num_trades=trades,
        turnover_rub=turnover,
    )


def test_selects_traded_bond_with_closest_maturity() -> None:
    bonds = [
        _bond("FAR", maturity=date(2031, 1, 1)),
        _bond("NEAR", maturity=date(2028, 1, 1)),
    ]

    selected = select_benchmark(bonds, target_maturity=TARGET, as_of=AS_OF)

    assert selected is not None
    assert selected.secid == "NEAR"


def test_prefers_more_liquid_bond_over_closer_maturity() -> None:
    bonds = [
        _bond("LIQUID", tier=LiquidityTier.HIGH, maturity=date(2029, 1, 1)),
        _bond("ILLIQUID", tier=LiquidityTier.LOW, maturity=TARGET),
    ]

    selected = select_benchmark(bonds, target_maturity=TARGET, as_of=AS_OF)

    assert selected is not None
    assert selected.secid == "LIQUID"


def test_ignores_non_traded_bonds() -> None:
    bonds = [
        _bond("DEAD", traded=False, maturity=TARGET),
        _bond("ALIVE", traded=True, maturity=date(2029, 6, 1)),
    ]

    selected = select_benchmark(bonds, target_maturity=TARGET, as_of=AS_OF)

    assert selected is not None
    assert selected.secid == "ALIVE"


def test_ignores_matured_and_zero_yield_bonds() -> None:
    bonds = [
        _bond("MATURED", maturity=date(2026, 1, 1)),
        _bond("ZERO", ytm="0"),
        _bond("OK", ytm="15.20", maturity=date(2030, 1, 1)),
    ]

    selected = select_benchmark(bonds, target_maturity=TARGET, as_of=AS_OF)

    assert selected is not None
    assert selected.secid == "OK"


def test_returns_none_when_nothing_is_eligible() -> None:
    assert select_benchmark([], target_maturity=TARGET, as_of=AS_OF) is None
    assert (
        select_benchmark(
            [_bond("MATURED", maturity=date(2026, 1, 1))],
            target_maturity=TARGET,
            as_of=AS_OF,
        )
        is None
    )


def test_tie_break_is_deterministic_by_secid() -> None:
    bonds = [_bond("BBBB"), _bond("AAAA")]

    selected = select_benchmark(bonds, target_maturity=TARGET, as_of=AS_OF)

    assert selected is not None
    assert selected.secid == "AAAA"


def test_is_valid_benchmark_rules() -> None:
    assert is_valid_benchmark(_bond("OK"), as_of=AS_OF) is True
    assert is_valid_benchmark(_bond("DEAD", traded=False), as_of=AS_OF) is False
    assert is_valid_benchmark(_bond("ZERO", ytm="0"), as_of=AS_OF) is False
    assert is_valid_benchmark(_bond("MATURED", maturity=AS_OF), as_of=AS_OF) is False


def test_ytm_upper_bound_depends_on_key_rate() -> None:
    assert ytm_upper_bound(None) == Decimal("50")
    assert ytm_upper_bound(Decimal("14")) == Decimal("44")
    # При низкой ставке действует нижняя граница порога 40%.
    assert ytm_upper_bound(Decimal("5")) == Decimal("40")
    assert is_plausible_bond_ytm(Decimal("819.32"), key_rate_percent=Decimal("14")) is False
    assert is_plausible_bond_ytm(Decimal("43.09"), key_rate_percent=Decimal("14")) is True
    assert is_plausible_bond_ytm(Decimal("45"), key_rate_percent=Decimal("14")) is False


def test_bond_without_real_trades_is_not_selected_when_traded_alternative_exists() -> None:
    """Явно нулевые сделки/оборот: бумага без сделок не становится бенчмарком."""
    bonds = [
        _bond("NOTRADES", maturity=TARGET, trades=0, turnover=Decimal("0")),
        _bond("TRADED", maturity=date(2029, 6, 1), trades=42, turnover=Decimal("1000000")),
    ]

    selected = select_benchmark(bonds, target_maturity=TARGET, as_of=AS_OF)

    assert selected is not None
    assert selected.secid == "TRADED"


def test_only_zero_trade_bond_gives_no_benchmark() -> None:
    """Если единственная бумага без сделок — валидного рыночного ориентира нет."""
    bonds = [_bond("NOTRADES", trades=0, turnover=Decimal("0"))]

    assert select_benchmark(bonds, target_maturity=TARGET, as_of=AS_OF) is None


def test_has_real_trades_treats_unknown_as_allowed() -> None:
    assert has_real_trades(_bond("UNKNOWN")) is True
    assert has_real_trades(_bond("TRADED", trades=1)) is True
    assert has_real_trades(_bond("TURNOVER", trades=None, turnover=Decimal("10"))) is True
    assert has_real_trades(_bond("ZERO", trades=0, turnover=Decimal("0"))) is False


def test_garbage_ytm_is_rejected_even_without_key_rate() -> None:
    bonds = [
        _bond("GARBAGE", ytm="819.32"),
        _bond("OK", ytm="16.10", maturity=date(2029, 1, 1)),
    ]

    selected = select_benchmark(bonds, target_maturity=TARGET, as_of=AS_OF)

    assert selected is not None
    assert selected.secid == "OK"
    assert (
        select_benchmark([_bond("GARBAGE", ytm="819.32")], target_maturity=TARGET, as_of=AS_OF)
        is None
    )


def test_relative_ytm_outlier_is_trimmed_by_median() -> None:
    """Одна «тяжёлая» котировка в пуле отсекается медианой, а не становится бенчмарком."""
    bonds = [
        _bond("A", ytm="16.0", maturity=date(2029, 1, 1)),
        _bond("B", ytm="16.2", maturity=date(2029, 1, 1)),
        _bond("OUTLIER", ytm="43.0", maturity=TARGET),
    ]

    trimmed = trim_ytm_outliers(bonds)
    selected = select_benchmark(
        bonds, target_maturity=TARGET, as_of=AS_OF, key_rate_percent=Decimal("14")
    )

    assert "OUTLIER" not in {bond.secid for bond in trimmed}
    assert selected is not None
    assert selected.secid == "A"


def test_trim_ytm_outliers_requires_three_bonds() -> None:
    bonds = [_bond("A", ytm="16.0"), _bond("B", ytm="43.0")]

    assert trim_ytm_outliers(bonds) == tuple(bonds)
