"""Кривая бескупонной доходности ОФЗ (G-curve) и G-spread — чистая математика.

Модуль не знает ни о БД, ни о сети: на вход приходят точки кривой (срок в годах,
доходность в процентах годовых), на выходе — интерполированная эталонная
доходность ОФЗ и спред ЦФА к ней в базисных пунктах.

Конвенции:

* срок измеряется в годах как ``дни / 365`` (ACT/365, как в XIRR проекта);
* интерполяция **линейная** между соседними точками кривой;
* за пределами кривой — clamping к ближайшей (минимальной/максимальной) точке:
  экстраполяция квадратичной модели ЦБ РФ здесь была бы ложной точностью;
* результат — ``Decimal``, округление 0.0001 п.п.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from domain.money import PERCENT_QUANT, ZERO, ensure_decimal
from domain.returns import spread_to_benchmark_bps

DAYS_IN_YEAR = Decimal(365)
TENOR_QUANT = Decimal("0.0001")


class CurveError(ValueError):
    """Некорректная кривая доходности."""


@dataclass(frozen=True, slots=True)
class YieldCurvePoint:
    """Точка кривой: срок в годах и доходность к погашению, % годовых."""

    tenor_years: Decimal
    ytm_percent: Decimal

    def __post_init__(self) -> None:
        tenor = ensure_decimal(self.tenor_years, field="tenor_years")
        ytm = ensure_decimal(self.ytm_percent, field="ytm_percent")
        object.__setattr__(self, "tenor_years", tenor)
        object.__setattr__(self, "ytm_percent", ytm)


def normalize_curve(points: Iterable[YieldCurvePoint]) -> tuple[YieldCurvePoint, ...]:
    """Отсортировать точки по сроку, убрав дубли и отрицательные сроки.

    Источник (MOEX ISS) отдаёт точки в произвольном порядке и может повторить
    срок; для интерполяции нужен строго возрастающий ряд.
    """
    by_tenor: dict[Decimal, Decimal] = {}
    for point in points:
        if point.tenor_years < ZERO:
            msg = f"Срок точки кривой не может быть отрицательным: {point.tenor_years}"
            raise CurveError(msg)
        by_tenor[point.tenor_years] = point.ytm_percent
    return tuple(
        YieldCurvePoint(tenor_years=tenor, ytm_percent=by_tenor[tenor])
        for tenor in sorted(by_tenor)
    )


def years_to_maturity(*, as_of: date, maturity_date: date) -> Decimal:
    """Срок до погашения в годах (ACT/365), округление 0.0001."""
    days = (maturity_date - as_of).days
    if days <= 0:
        return ZERO
    return (Decimal(days) / DAYS_IN_YEAR).quantize(TENOR_QUANT)


def days_to_maturity(*, as_of: date, maturity_date: date) -> int:
    """Срок до погашения в календарных днях (не отрицательный)."""
    return max(0, (maturity_date - as_of).days)


def interpolate_ofz_yield(
    points: Sequence[YieldCurvePoint] | Iterable[YieldCurvePoint],
    tenor_years: Decimal | int | str,
) -> Decimal | None:
    """Эталонная доходность ОФЗ для срока ``tenor_years`` (линейно, с clamping).

    :returns: доходность в процентах годовых или ``None``, если кривая пуста.
    """
    curve = normalize_curve(points)
    if not curve:
        return None
    tenor = ensure_decimal(tenor_years, field="tenor_years")
    if tenor <= curve[0].tenor_years:
        return curve[0].ytm_percent.quantize(PERCENT_QUANT)
    if tenor >= curve[-1].tenor_years:
        return curve[-1].ytm_percent.quantize(PERCENT_QUANT)

    for left, right in itertools.pairwise(curve):
        if left.tenor_years <= tenor <= right.tenor_years:
            span = right.tenor_years - left.tenor_years
            if span == ZERO:  # pragma: no cover - защита от вырожденной кривой
                return left.ytm_percent.quantize(PERCENT_QUANT)
            weight = (tenor - left.tenor_years) / span
            interpolated = left.ytm_percent + (right.ytm_percent - left.ytm_percent) * weight
            return interpolated.quantize(PERCENT_QUANT)
    return curve[-1].ytm_percent.quantize(PERCENT_QUANT)  # pragma: no cover


def spread_to_ofz_bps(
    issue_yield_percent: Decimal | int | str,
    ofz_yield_percent: Decimal | int | str | None,
) -> Decimal | None:
    """G-spread ЦФА к кривой ОФЗ в базисных пунктах (``None`` без кривой).

    Положительное значение — премия ЦФА к безрисковой кривой за кредитный риск
    эмитента, неликвидность и риск платформы.
    """
    if ofz_yield_percent is None:
        return None
    return spread_to_benchmark_bps(issue_yield_percent, ofz_yield_percent)
