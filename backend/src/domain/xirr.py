"""XIRR — эффективная годовая доходность по массиву денежных потоков.

Реализация полностью в ``Decimal`` (никаких ``float``): ставка ищется методом
бисекции по NPV-функции, а дисконтирование выполняется через ``Decimal.ln/exp``.

Конвенция: ACT/365, годовая эффективная ставка (annual effective yield),
приведение к дате первого потока (дата приобретения).
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, localcontext

from domain.cashflow import MoneyFlow
from domain.money import ONE, ZERO, ensure_decimal

DAYS_IN_YEAR = Decimal(365)
MAX_ITERATIONS = 300
TOLERANCE = Decimal("1e-20")
LOWER_BOUND = Decimal("-0.9999")  # ставка не может быть <= -100%
UPPER_BOUND = Decimal("10")  # 1000% годовых — верхняя разумная граница
PRECISION = 28


class XirrError(ValueError):
    """XIRR не может быть найден для данного набора потоков."""


def discount_factor(rate: Decimal, *, days: int) -> Decimal:
    """Дисконтный множитель ``(1 + rate) ** (-days / 365)`` в Decimal-арифметике."""
    rate_value = ensure_decimal(rate, field="rate")
    growth = ONE + rate_value
    if growth <= ZERO:
        msg = f"Ставка дисконтирования должна быть > -100%, получено {rate_value}"
        raise XirrError(msg)
    years = Decimal(days) / DAYS_IN_YEAR
    return (-years * growth.ln()).exp()


def npv(rate: Decimal, flows: Sequence[MoneyFlow], *, anchor_date: object | None = None) -> Decimal:
    """Чистая приведённая стоимость потоков по ставке ``rate`` (годовая эффективная)."""
    rate_value = ensure_decimal(rate, field="rate")
    if not flows:
        msg = "NPV требует хотя бы одного потока"
        raise XirrError(msg)
    anchor = anchor_date or min(flow.payment_date for flow in flows)
    if not hasattr(anchor, "toordinal"):
        msg = "anchor_date должен быть датой"
        raise XirrError(msg)
    total = ZERO
    for flow in flows:
        days = (flow.payment_date - anchor).days  # type: ignore[operator]
        total += flow.amount * discount_factor(rate_value, days=days)
    return total


def xirr(flows: Sequence[MoneyFlow]) -> Decimal:
    """Найти годовую эффективную доходность (XIRR) для набора подписанных потоков.

    :raises XirrError: если потоков меньше двух, нет и притоков и оттоков одновременно
        или корень не найден на отрезке [-99.99%, 1000%].
    """
    if len(flows) < 2:
        msg = f"XIRR требует минимум 2 денежных потока, получено {len(flows)}"
        raise XirrError(msg)
    ordered = tuple(sorted(flows, key=lambda flow: flow.payment_date))
    if not any(flow.amount > ZERO for flow in ordered) or not any(
        flow.amount < ZERO for flow in ordered
    ):
        msg = "XIRR требует наличия и вложений (поток < 0), и выплат (поток > 0)"
        raise XirrError(msg)

    with localcontext() as ctx:
        ctx.prec = PRECISION
        low, high = LOWER_BOUND, UPPER_BOUND
        npv_low = npv(low, ordered)
        npv_high = npv(high, ordered)
        if npv_low * npv_high > ZERO:
            msg = (
                "Не удалось найти XIRR на отрезке "
                f"[{LOWER_BOUND}, {UPPER_BOUND}]: NPV не меняет знак"
            )
            raise XirrError(msg)

        mid = (low + high) / 2
        for _ in range(MAX_ITERATIONS):
            mid = (low + high) / 2
            if mid in (low, high):
                break
            npv_mid = npv(mid, ordered)
            if abs(npv_mid) < TOLERANCE:
                break
            if (npv_mid > ZERO) == (npv_low > ZERO):
                low, npv_low = mid, npv_mid
            else:
                high = mid
        return +mid
