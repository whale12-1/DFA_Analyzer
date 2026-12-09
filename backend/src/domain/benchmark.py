"""Подбор облигационного бенчмарка MOEX для выпуска ЦФА — чистая логика.

Правила (объяснимые и воспроизводимые):

1. бумага должна **торговаться** (`is_traded`) — неторгуемая котировка не является
   рыночным ориентиром;
2. YTM должна быть **валидной** (положительной) — у погашенных и «мёртвых»
   выпусков Мосбиржа отдаёт ``null`` или ``0``;
3. бумага не должна быть **погашена** на дату расчёта;
4. приоритет — по **ликвидности** (``high`` > ``medium`` > ``low``), затем по
   близости срока погашения к сроку ЦФА.

Ликвидность в приоритете: сравнение доходности имеет смысл только с бумагой,
по которой есть реальные сделки; при равной ликвидности выбирается сопоставимая
дюрация (см. `docs/domain-glossary.md`).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from domain.money import ZERO, ensure_decimal
from domain.types import LiquidityTier

LIQUIDITY_WEIGHT: dict[LiquidityTier, int] = {
    LiquidityTier.HIGH: 0,
    LiquidityTier.MEDIUM: 1,
    LiquidityTier.LOW: 2,
}
UNKNOWN_LIQUIDITY_WEIGHT = 3


@dataclass(frozen=True, slots=True)
class BondCandidate:
    """Кандидат в бенчмарки: облигация эмитента на Мосбирже."""

    secid: str
    short_name: str
    ytm_percent: Decimal
    maturity_date: date
    liquidity_tier: LiquidityTier
    is_traded: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "ytm_percent", ensure_decimal(self.ytm_percent, field="ytm"))
        object.__setattr__(self, "liquidity_tier", LiquidityTier(self.liquidity_tier))


def is_valid_benchmark(candidate: BondCandidate, *, as_of: date) -> bool:
    """Годится ли бумага как рыночный ориентир на дату расчёта."""
    return candidate.is_traded and candidate.ytm_percent > ZERO and candidate.maturity_date > as_of


def select_benchmark(
    candidates: Iterable[BondCandidate] | Sequence[BondCandidate],
    *,
    target_maturity: date,
    as_of: date,
) -> BondCandidate | None:
    """Выбрать наиболее релевантную облигацию эмитента для сравнения с ЦФА.

    :returns: ``None``, если ни одна бумага не проходит фильтры.
    """

    def sort_key(bond: BondCandidate) -> tuple[int, int, str]:
        distance = abs((bond.maturity_date - target_maturity).days)
        weight = LIQUIDITY_WEIGHT.get(bond.liquidity_tier, UNKNOWN_LIQUIDITY_WEIGHT)
        return (weight, distance, bond.secid)

    valid = [bond for bond in candidates if is_valid_benchmark(bond, as_of=as_of)]
    if not valid:
        return None
    return min(valid, key=sort_key)
