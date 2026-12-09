"""НДФЛ по выплатам ЦФА (13% / 15%) — прогрессивная шкала с 2025 года.

Модель (документированное упрощение, см. `docs/domain-glossary.md`):

* налогом облагается **доход**, а не вся сумма погашения: для погашения
  налоговая база = сумма погашения − вложенный капитал (дисконтный доход);
* купонные выплаты облагаются полностью;
* прогрессия считается кумулятивно внутри календарного года: сумма до
  5 млн ₽ — 13%, превышение — 15%;
* налог удерживается в момент выплаты (как налоговый агент эмитента/платформы).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from domain.cashflow import CashFlow, InvestmentPosition
from domain.money import MONEY_QUANT, ZERO, ensure_decimal
from domain.types import FlowType

NDFL_BASE_RATE = Decimal("0.13")
NDFL_PROGRESSIVE_RATE = Decimal("0.15")
NDFL_PROGRESSIVE_THRESHOLD = Decimal("5000000")


def ndfl_rate_for_income(annual_income: Decimal | int | str) -> Decimal:
    """Эффективная ставка НДФЛ для годового дохода (13% до 5 млн ₽, далее 15%)."""
    income = ensure_decimal(annual_income, field="annual_income")
    if income <= ZERO:
        return ZERO
    if income <= NDFL_PROGRESSIVE_THRESHOLD:
        return NDFL_BASE_RATE
    tax = (
        NDFL_PROGRESSIVE_THRESHOLD * NDFL_BASE_RATE
        + (income - NDFL_PROGRESSIVE_THRESHOLD) * NDFL_PROGRESSIVE_RATE
    )
    return (tax / income).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


def ndfl_amount(taxable_income: Decimal, *, already_taxed_income: Decimal = ZERO) -> Decimal:
    """НДФЛ с очередной выплаты с учётом уже полученного дохода за год."""
    income = ensure_decimal(taxable_income, field="taxable_income")
    if income <= ZERO:
        return ZERO
    used = ensure_decimal(already_taxed_income, field="already_taxed_income")
    headroom = max(ZERO, NDFL_PROGRESSIVE_THRESHOLD - used)
    at_base = min(income, headroom)
    at_progressive = income - at_base
    tax = at_base * NDFL_BASE_RATE + at_progressive * NDFL_PROGRESSIVE_RATE
    return tax.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _taxable_base(flow: CashFlow, *, invested_amount: Decimal) -> Decimal:
    """Налоговая база по конкретной выплате."""
    if flow.flow_type is FlowType.COUPON:
        return flow.amount
    # Погашение: налогом облагается только доход (номинал сверх вложений).
    return max(ZERO, flow.amount - invested_amount)


def net_receipts(position: InvestmentPosition) -> tuple[CashFlow, ...]:
    """Выплаты позиции после удержания НДФЛ (потоки остаются положительными)."""
    invested = position.invested_amount
    income_by_year: dict[int, Decimal] = {}
    result: list[CashFlow] = []
    for flow in sorted(position.receipts, key=lambda item: item.payment_date):
        taxable = _taxable_base(flow, invested_amount=invested)
        year = flow.payment_date.year
        already = income_by_year.get(year, ZERO)
        tax = ndfl_amount(taxable, already_taxed_income=already)
        income_by_year[year] = already + taxable
        net_amount = flow.amount - tax
        result.append(
            CashFlow(
                payment_date=flow.payment_date,
                amount=net_amount,
                flow_type=flow.flow_type,
            )
        )
    return tuple(result)


def net_position(position: InvestmentPosition) -> InvestmentPosition:
    """Позиция с выплатами после НДФЛ (вложения не меняются)."""
    return InvestmentPosition(
        invested_amount=position.invested_amount,
        acquisition_date=position.acquisition_date,
        receipts=net_receipts(position),
    )


def net_receipts_flat(position: InvestmentPosition, *, rate: Decimal) -> tuple[CashFlow, ...]:
    """Выплаты после НДФЛ по **плоской** ставке (сценарии 13% и 15% без прогрессии).

    Используется для материализованных метрик ``net_xirr_13`` / ``net_xirr_15``:
    инвестор видит доходность при обеих граничных ставках и сам оценивает, в какую
    ступень прогрессии попадёт его доход. Налоговая база — та же, что и в
    :func:`net_receipts` (купон целиком, погашение — только дисконт).
    """
    flat_rate = ensure_decimal(rate, field="rate")
    if not ZERO <= flat_rate <= 1:
        msg = f"Ставка НДФЛ должна быть долей в [0, 1], получено {flat_rate}"
        raise ValueError(msg)
    invested = position.invested_amount
    result: list[CashFlow] = []
    for flow in sorted(position.receipts, key=lambda item: item.payment_date):
        taxable = _taxable_base(flow, invested_amount=invested)
        tax = (taxable * flat_rate).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
        result.append(
            CashFlow(
                payment_date=flow.payment_date,
                amount=flow.amount - tax,
                flow_type=flow.flow_type,
            )
        )
    return tuple(result)


def net_position_flat(position: InvestmentPosition, *, rate: Decimal) -> InvestmentPosition:
    """Позиция после НДФЛ по плоской ставке (``13%`` или ``15%``)."""
    return InvestmentPosition(
        invested_amount=position.invested_amount,
        acquisition_date=position.acquisition_date,
        receipts=net_receipts_flat(position, rate=rate),
    )


def tax_burden_by_date(position: InvestmentPosition) -> Mapping[date, Decimal]:
    """Справочно: сумма удержанного налога по датам выплат."""
    gross = {flow.payment_date: flow.amount for flow in position.receipts}
    net = {flow.payment_date: flow.amount for flow in net_receipts(position)}
    return {payment_date: gross[payment_date] - net[payment_date] for payment_date in gross}
