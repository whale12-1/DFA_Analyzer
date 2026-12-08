"""Метрики доходности: XIRR до/после НДФЛ и спред к эталонной облигации Мосбиржи."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from domain.cashflow import InvestmentPosition
from domain.money import (
    BPS_QUANT,
    HUNDRED,
    PERCENT_QUANT,
    ZERO,
    ensure_decimal,
)
from domain.tax import net_position
from domain.types import PremiumClass
from domain.xirr import xirr

# Порог, при котором премия ЦФА к облигации считается отрицательной (−50 б.п.).
NEGATIVE_PREMIUM_THRESHOLD_BPS = Decimal("-50")
MODERATE_PREMIUM_THRESHOLD_BPS = Decimal("150")
HIGH_PREMIUM_THRESHOLD_BPS = Decimal("400")
CRITICAL_PREMIUM_THRESHOLD_BPS = Decimal("800")


@dataclass(frozen=True, slots=True)
class YieldSummary:
    """Готовая к выдаче в API сводка доходности по выпуску."""

    yield_gross_percent: Decimal
    yield_net_percent: Decimal
    coupon_income: Decimal
    redemption_amount: Decimal
    total_received: Decimal
    invested_amount: Decimal
    tax_amount: Decimal

    @property
    def total_income(self) -> Decimal:
        """Совокупный доход инвестора (выплаты минус вложения)."""
        return self.total_received - self.invested_amount


def effective_yield(position: InvestmentPosition) -> Decimal:
    """Эффективная годовая доходность (XIRR) до налогов, в долях (0.1842 = 18.42%)."""
    return xirr(position.flows)


def effective_yield_percent(position: InvestmentPosition) -> Decimal:
    """Эффективная доходность до налогов, в процентах годовых (округление 0.0001)."""
    return (effective_yield(position) * HUNDRED).quantize(PERCENT_QUANT)


def net_effective_yield(position: InvestmentPosition) -> Decimal:
    """Эффективная годовая доходность после НДФЛ, в долях."""
    return xirr(net_position(position).flows)


def net_effective_yield_percent(position: InvestmentPosition) -> Decimal:
    """Эффективная доходность после НДФЛ, в процентах годовых."""
    return (net_effective_yield(position) * HUNDRED).quantize(PERCENT_QUANT)


def spread_to_benchmark_bps(
    issue_yield_percent: Decimal | int | str,
    benchmark_yield_percent: Decimal | int | str,
) -> Decimal:
    """Спред доходности ЦФА к эталонной облигации эмитента, в базисных пунктах.

    ``issue_yield_percent`` и ``benchmark_yield_percent`` — проценты годовых
    (18.42 и 16.10 => 232 б.п.). Положительный спред = премия за неликвидность.
    """
    issue = ensure_decimal(issue_yield_percent, field="issue_yield_percent")
    benchmark = ensure_decimal(benchmark_yield_percent, field="benchmark_yield_percent")
    return ((issue - benchmark) * HUNDRED).quantize(BPS_QUANT)


def classify_premium(spread_bps: Decimal | int | str | None) -> PremiumClass | None:
    """Классифицировать премию для подсветки в UI."""
    if spread_bps is None:
        return None
    spread = ensure_decimal(spread_bps, field="spread_bps")
    if spread < NEGATIVE_PREMIUM_THRESHOLD_BPS:
        return PremiumClass.NEGATIVE
    if spread >= CRITICAL_PREMIUM_THRESHOLD_BPS:
        return PremiumClass.CRITICAL
    if spread >= HIGH_PREMIUM_THRESHOLD_BPS:
        return PremiumClass.HIGH
    if spread >= MODERATE_PREMIUM_THRESHOLD_BPS:
        return PremiumClass.MODERATE
    return PremiumClass.INLINE


def summarize_yields(position: InvestmentPosition) -> YieldSummary:
    """Полная сводка доходности позиции (gross/net XIRR, налог, суммы выплат)."""
    net = net_position(position)
    gross_yield = effective_yield(position)
    net_yield = xirr(net.flows)
    gross_received = position.total_received
    net_received = net.total_received
    return YieldSummary(
        yield_gross_percent=(gross_yield * HUNDRED).quantize(PERCENT_QUANT),
        yield_net_percent=(net_yield * HUNDRED).quantize(PERCENT_QUANT),
        coupon_income=position.coupon_income,
        redemption_amount=position.redemption_amount,
        total_received=gross_received,
        invested_amount=position.invested_amount,
        tax_amount=gross_received - net_received,
    )


def current_yield_percent(coupon_income: Decimal, invested_amount: Decimal) -> Decimal:
    """Текущая купонная доходность к вложенной сумме (справочный показатель)."""
    invested = ensure_decimal(invested_amount, field="invested_amount")
    if invested <= ZERO:
        return ZERO
    return (ensure_decimal(coupon_income) / invested * HUNDRED).quantize(PERCENT_QUANT)
