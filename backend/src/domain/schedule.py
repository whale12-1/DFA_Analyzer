"""Построение графиков платежей по выпуску ЦФА (ACT/365, Europe/Moscow).

График — это только даты и суммы *выплат* инвестору (купон/погашение).
Отток на приобретение выпуска восстанавливается отдельно из цены размещения.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from domain.calendar import add_months, shift_to_business_day
from domain.cashflow import CashFlow
from domain.money import (
    HUNDRED,
    ZERO,
    ensure_decimal,
    percent_to_fraction,
    quantize_money,
)
from domain.types import FlowType

DAYS_IN_YEAR = Decimal(365)
ALLOWED_PAYMENTS_PER_YEAR = (1, 2, 4, 12)


class ScheduleError(ValueError):
    """Невозможно построить график по заданным параметрам."""


def _validate_period(*, placement_date: date, maturity_date: date, payments_per_year: int) -> None:
    if maturity_date <= placement_date:
        msg = f"Дата погашения {maturity_date} должна быть позже размещения {placement_date}"
        raise ScheduleError(msg)
    if payments_per_year not in ALLOWED_PAYMENTS_PER_YEAR:
        msg = (
            "payments_per_year должен быть одним из "
            f"{ALLOWED_PAYMENTS_PER_YEAR}, получено {payments_per_year}"
        )
        raise ScheduleError(msg)


def coupon_period_dates(
    *, placement_date: date, maturity_date: date, payments_per_year: int
) -> tuple[date, ...]:
    """Даты купонных выплат (с корректировкой на рабочий день), включая погашение."""
    _validate_period(
        placement_date=placement_date,
        maturity_date=maturity_date,
        payments_per_year=payments_per_year,
    )
    step = 12 // payments_per_year
    raw: list[date] = []
    index = 1
    while True:
        candidate = add_months(placement_date, step * index)
        if candidate >= maturity_date:
            break
        raw.append(candidate)
        index += 1
    raw.append(maturity_date)
    # Корректировка на рабочий день + гарантия строго возрастающего порядка
    unique: list[date] = []
    for item in raw:
        shifted = shift_to_business_day(item, convention="previous")
        if shifted <= placement_date:
            continue
        if unique and shifted <= unique[-1]:
            continue
        unique.append(shifted)
    return tuple(unique)


def build_coupon_schedule(
    *,
    nominal: Decimal | int | str,
    annual_rate_percent: Decimal | int | str,
    placement_date: date,
    maturity_date: date,
    payments_per_year: int = 2,
) -> tuple[CashFlow, ...]:
    """График купонных выплат + погашение по фиксированной/плавающей ставке.

    Купон за период = номинал × ставка × (фактические дни периода / 365).
    Ставка для флоатера передаётся уже рассчитанной (ключевая ставка + спред).
    """
    par = ensure_decimal(nominal, field="nominal")
    if par <= ZERO:
        msg = f"Номинал должен быть положительным, получено {par}"
        raise ScheduleError(msg)
    rate = percent_to_fraction(ensure_decimal(annual_rate_percent, field="annual_rate_percent"))
    if rate < ZERO:
        msg = f"Ставка купона не может быть отрицательной: {annual_rate_percent}"
        raise ScheduleError(msg)

    dates = coupon_period_dates(
        placement_date=placement_date,
        maturity_date=maturity_date,
        payments_per_year=payments_per_year,
    )
    if not dates:  # pragma: no cover - защита от вырожденного графика
        msg = "График должен содержать хотя бы одну дату выплаты"
        raise ScheduleError(msg)

    flows: list[CashFlow] = []
    previous = placement_date
    for payment_date in dates:
        days = (payment_date - previous).days
        amount = quantize_money(par * rate * Decimal(days) / DAYS_IN_YEAR)
        if amount > ZERO:
            flows.append(
                CashFlow(payment_date=payment_date, amount=amount, flow_type=FlowType.COUPON)
            )
        previous = payment_date
    # Погашение номинала в дату последней выплаты (купон и номинал — разные потоки).
    flows.append(
        CashFlow(
            payment_date=dates[-1],
            amount=quantize_money(par),
            flow_type=FlowType.REDEMPTION,
        )
    )
    return tuple(flows)


def build_coupon_schedule_from_dates(
    *,
    nominal: Decimal | int | str,
    annual_rate_percent: Decimal | int | str,
    acquisition_date: date,
    payment_dates: Sequence[date],
    redemption_amount: Decimal | int | str | None = None,
) -> tuple[CashFlow, ...]:
    """График выплат по **готовому** календарю дат из источника.

    Нужен, когда ОИС отдаёт точный календарь выплат (например, Токеон —
    ``schedule_redeem_date``), а не периодичность «раз в N месяцев». Конвенция
    начисления та же, что в :func:`build_coupon_schedule`: купон за период =
    номинал × ставка × (фактические дни периода / 365), ставка — проценты годовых.

    Погашение добавляется в последнюю дату графика (``redemption_amount`` по
    умолчанию равен номиналу). Купоны с нулевой суммой не создаются: нулевой
    денежный поток искажает XIRR.
    """
    par = ensure_decimal(nominal, field="nominal")
    if par <= ZERO:
        msg = f"Номинал должен быть положительным, получено {par}"
        raise ScheduleError(msg)
    rate = percent_to_fraction(ensure_decimal(annual_rate_percent, field="annual_rate_percent"))
    if rate < ZERO:
        msg = f"Ставка купона не может быть отрицательной: {annual_rate_percent}"
        raise ScheduleError(msg)

    dates = sorted(set(payment_dates))
    if not dates:
        msg = "График должен содержать хотя бы одну дату выплаты"
        raise ScheduleError(msg)
    if dates[0] <= acquisition_date:
        msg = (
            "Дата первой выплаты должна быть позже даты приобретения: "
            f"{dates[0]} <= {acquisition_date}"
        )
        raise ScheduleError(msg)

    flows: list[CashFlow] = []
    previous = acquisition_date
    for payment_date in dates:
        days = (payment_date - previous).days
        amount = quantize_money(par * rate * Decimal(days) / DAYS_IN_YEAR)
        if amount > ZERO:
            flows.append(
                CashFlow(payment_date=payment_date, amount=amount, flow_type=FlowType.COUPON)
            )
        previous = payment_date

    redemption = quantize_money(par if redemption_amount is None else redemption_amount)
    if redemption > ZERO:
        flows.append(
            CashFlow(payment_date=dates[-1], amount=redemption, flow_type=FlowType.REDEMPTION)
        )
    if not flows:
        msg = "После расчёта не осталось ни одной выплаты"
        raise ScheduleError(msg)
    return tuple(flows)


def build_discount_schedule(
    *,
    nominal: Decimal | int | str,
    placement_date: date,
    maturity_date: date,
) -> tuple[CashFlow, ...]:
    """Дисконтный выпуск: единственная выплата — погашение по номиналу."""
    par = ensure_decimal(nominal, field="nominal")
    if par <= ZERO:
        msg = f"Номинал должен быть положительным, получено {par}"
        raise ScheduleError(msg)
    if maturity_date <= placement_date:
        msg = f"Дата погашения {maturity_date} должна быть позже размещения {placement_date}"
        raise ScheduleError(msg)
    return (
        CashFlow(
            payment_date=shift_to_business_day(maturity_date, convention="previous"),
            amount=quantize_money(par),
            flow_type=FlowType.REDEMPTION,
        ),
    )


def floater_rate_percent(
    *, key_rate_percent: Decimal | int | str, spread_percent: Decimal | int | str
) -> Decimal:
    """Ставка флоатера «ключевая ставка + спред» в процентах годовых."""
    key_rate = ensure_decimal(key_rate_percent, field="key_rate_percent")
    spread = ensure_decimal(spread_percent, field="spread_percent")
    return key_rate + spread


def rescale_coupon_flows(
    flows: Sequence[CashFlow],
    *,
    nominal: Decimal | int | str,
    annual_rate_percent: Decimal | int | str,
    acquisition_date: date,
    as_of: date | None = None,
) -> tuple[CashFlow, ...]:
    """Пересчитать купонные выплаты под новую ставку, сохранив даты графика.

    Используется для флоатеров: живая ключевая ставка ЦБ меняет размер купонов,
    но не календарь выплат (он уже нормализован с переносами на рабочий день и
    при необходимости обрезан по call-опциону). Погашение остаётся неизменным.

    ``as_of`` ограничивает пересчёт **будущими** выплатами (``payment_date >
    as_of``): уже прошедшие купоны — исторические факты, их суммы задним числом
    не переписываются. Без ``as_of`` пересчитываются все купонные потоки.

    Купон за период = номинал × ставка × (фактические дни периода / 365), ровно
    та же конвенция, что и в :func:`build_coupon_schedule`.
    """
    par = ensure_decimal(nominal, field="nominal")
    if par <= ZERO:
        msg = f"Номинал должен быть положительным, получено {par}"
        raise ScheduleError(msg)
    rate = percent_to_fraction(ensure_decimal(annual_rate_percent, field="annual_rate_percent"))
    if rate < ZERO:
        msg = f"Ставка купона не может быть отрицательной: {annual_rate_percent}"
        raise ScheduleError(msg)

    ordered = sorted(
        flows, key=lambda flow: (flow.payment_date, 0 if flow.flow_type is FlowType.COUPON else 1)
    )
    previous = acquisition_date
    result: list[CashFlow] = []
    for flow in ordered:
        if flow.payment_date < acquisition_date:
            msg = (
                "Выплата не может быть раньше даты приобретения: "
                f"{flow.payment_date} < {acquisition_date}"
            )
            raise ScheduleError(msg)
        if flow.flow_type is FlowType.COUPON:
            if as_of is not None and flow.payment_date <= as_of:
                # Прошедшая выплата уже состоялась: сохраняем фактическую сумму.
                paid = quantize_money(flow.amount)
                if paid > ZERO:
                    result.append(
                        CashFlow(
                            payment_date=flow.payment_date,
                            amount=paid,
                            flow_type=FlowType.COUPON,
                        )
                    )
            else:
                days = (flow.payment_date - previous).days
                amount = quantize_money(par * rate * Decimal(days) / DAYS_IN_YEAR)
                if amount > ZERO:
                    result.append(
                        CashFlow(
                            payment_date=flow.payment_date,
                            amount=amount,
                            flow_type=FlowType.COUPON,
                        )
                    )
        else:
            result.append(
                CashFlow(
                    payment_date=flow.payment_date,
                    amount=quantize_money(flow.amount),
                    flow_type=FlowType.REDEMPTION,
                )
            )
        previous = flow.payment_date
    if not result:  # pragma: no cover - защита от вырожденного набора
        msg = "После пересчёта не осталось ни одной выплаты"
        raise ScheduleError(msg)
    return tuple(result)


def placement_investment(
    *, nominal: Decimal | int | str, placement_price_percent: Decimal | int | str
) -> Decimal:
    """Сумма вложения при покупке по цене в % от номинала (100 = по номиналу)."""
    par = ensure_decimal(nominal, field="nominal")
    price = ensure_decimal(placement_price_percent, field="placement_price_percent")
    if price <= ZERO:
        msg = f"Цена размещения должна быть положительной, получено {price}"
        raise ScheduleError(msg)
    return quantize_money(par * price / HUNDRED)


def discount_rate_percent(
    *, nominal: Decimal | int | str, placement_price_percent: Decimal | int | str
) -> Decimal:
    """Величина дисконта к номиналу в процентах (100 − цена размещения)."""
    price = ensure_decimal(placement_price_percent, field="placement_price_percent")
    if price <= ZERO or price > HUNDRED:
        msg = f"Цена размещения должна быть в (0, 100], получено {price}"
        raise ScheduleError(msg)
    return HUNDRED - price
