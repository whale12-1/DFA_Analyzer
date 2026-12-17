"""G-spread облигаций эмитента к кривой ОФЗ — рыночный барометр кредитного риска.

Чистый домен: на вход приходят облигации эмитента (YTM, погашение, ликвидность,
сделки/оборот) и точки кривой бескупонной доходности ОФЗ, на выходе —
**медианный** G-spread в базисных пунктах, число бумаг и признак клэмпинга
кривой.

Почему медиана, а не минимум/среднее:

* одна «случайная» сделка с аномальной ценой не должна определять рыночную
  оценку риска эмитента;
* медиана устойчива к выбросам и не требует весов, которые пришлось бы
  подбирать «на глаз».

Правила отбора бумаг:

1. бумага должна торговаться (``is_traded``), иметь **реальные сделки**
   (``num_trades``/оборот), правдоподобную YTM (``0 < YTM <= КС + 30 п.п.``)
   и не быть погашенной на дату расчёта;
2. приоритет — ликвидным бумагам (``high``/``medium``); низколиквидные берутся,
   только если других нет;
3. относительные выбросы YTM в пуле отсекаются по медиане
   (`domain.benchmark.trim_ytm_outliers`);
4. если кривая ОФЗ пуста или ни одна бумага не сопоставима по сроку, результат
   ``None`` — выдумывать «средний спред» запрещено;
5. клэмпинг края кривой ОФЗ (срок вне диапазона теноров) помечается флагом
   ``clamped`` — «зажатый» край кривой не выдаётся за точный G-spread.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from statistics import median

from domain.benchmark import (
    BondCandidate,
    has_real_trades,
    is_plausible_bond_ytm,
    trim_ytm_outliers,
)
from domain.money import HUNDRED, ensure_decimal, quantize_bps
from domain.ofz import YieldCurvePoint, lookup_ofz_yield, years_to_maturity
from domain.types import LiquidityTier

__all__ = ["IssuerGSpread", "compute_issuer_gspread"]


@dataclass(frozen=True, slots=True)
class IssuerGSpread:
    """Рыночный G-spread эмитента: медианный спред и использованные бумаги."""

    gspread_bps: Decimal
    secids: tuple[str, ...]
    clamped: bool = False

    @property
    def bond_count(self) -> int:
        """Сколько облигаций участвовало в расчёте медианы."""
        return len(self.secids)


def _is_comparable(
    bond: BondCandidate,
    *,
    as_of: date,
    key_rate_percent: Decimal | int | str | None = None,
) -> bool:
    """Бумага даёт сопоставимую рыночную доходность на дату расчёта."""
    return (
        bond.is_traded
        and bond.maturity_date > as_of
        and has_real_trades(bond)
        and is_plausible_bond_ytm(bond.ytm_percent, key_rate_percent=key_rate_percent)
    )


def compute_issuer_gspread(
    bonds: Sequence[BondCandidate],
    curve: Sequence[YieldCurvePoint],
    *,
    as_of: date,
    key_rate_percent: Decimal | int | str | None = None,
) -> IssuerGSpread | None:
    """Медианный G-spread ликвидных облигаций эмитента к кривой ОФЗ, б.п.

    ``None`` — нет ни одной сопоставимой торгуемой бумаги (с реальными сделками
    и правдоподобной YTM) или пуста кривая: отсутствие рыночной оценки нельзя
    подменять нулём (ноль означает «рынок не видит премии», а не «данных нет»).
    """
    valid = [
        bond
        for bond in bonds
        if _is_comparable(bond, as_of=as_of, key_rate_percent=key_rate_percent)
    ]
    if not valid or not curve:
        return None
    liquid = [bond for bond in valid if bond.liquidity_tier is not LiquidityTier.LOW]
    pool = trim_ytm_outliers(liquid or valid)

    spreads: list[Decimal] = []
    secids: list[str] = []
    clamped = False
    for bond in pool:
        tenor = years_to_maturity(as_of=as_of, maturity_date=bond.maturity_date)
        quote = lookup_ofz_yield(curve, tenor)
        if quote is None:  # pragma: no cover - защита от пустой кривой
            continue
        spreads.append(
            (ensure_decimal(bond.ytm_percent, field="ytm") - quote.ytm_percent) * HUNDRED
        )
        secids.append(bond.secid)
        clamped = clamped or quote.clamped
    if not spreads:
        return None
    return IssuerGSpread(
        gspread_bps=quantize_bps(median(spreads)),
        secids=tuple(secids),
        clamped=clamped,
    )
