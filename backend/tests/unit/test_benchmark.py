"""Тесты подбора облигационного бенчмарка MOEX для выпуска ЦФА."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.benchmark import BondCandidate, is_valid_benchmark, select_benchmark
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
) -> BondCandidate:
    return BondCandidate(
        secid=secid,
        short_name=secid,
        ytm_percent=Decimal(ytm),
        maturity_date=maturity,
        liquidity_tier=tier,
        is_traded=traded,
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
