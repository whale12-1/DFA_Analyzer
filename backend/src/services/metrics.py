"""Расчёт метрик выпуска: позиция инвестора, XIRR, спред к облигации эмитента.

Слой `services` — единственное место, где ORM-модели превращаются в доменные
структуры. Здесь же решается, какая облигация Мосбиржи является бенчмарком.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import structlog

from db.models.issue import DfaIssue
from db.models.moex import MoexBond
from domain.cashflow import CashFlow, CashFlowError, InvestmentPosition
from domain.money import MoneyError
from domain.returns import YieldSummary, classify_premium, spread_to_benchmark_bps, summarize_yields
from domain.schedule import ScheduleError, placement_investment
from domain.types import PremiumClass
from domain.xirr import XirrError

logger = structlog.get_logger(__name__)

# Ошибки домена, которые не должны ронять весь скринер: битый выпуск пропускается.
DOMAIN_METRICS_ERRORS = (CashFlowError, XirrError, ScheduleError, MoneyError)


@dataclass(frozen=True, slots=True)
class IssueMetrics:
    """Готовая аналитика по выпуску."""

    position: InvestmentPosition
    summary: YieldSummary
    benchmark: MoexBond | None
    spread_bps: Decimal | None
    premium_class: PremiumClass | None


def select_benchmark(bonds: list[MoexBond], *, target_maturity: date) -> MoexBond | None:
    """Выбрать облигацию-бенчмарк: минимальная разница в дате погашения.

    Правило простое и объяснимое: сравниваем бумаги сопоставимой дюрации.
    При равенстве предпочитаем более ликвидный выпуск (tier high > medium > low).
    """
    if not bonds:
        return None
    tier_weight = {"high": 0, "medium": 1, "low": 2}

    def sort_key(bond: MoexBond) -> tuple[int, int]:
        distance = abs((bond.maturity_date - target_maturity).days)
        return (distance, tier_weight.get(bond.liquidity_tier.value, 3))

    return min(bonds, key=sort_key)


def build_position(issue: DfaIssue) -> InvestmentPosition:
    """Собрать позицию инвестора из графика выплат и цены размещения."""
    receipts = tuple(
        CashFlow(
            payment_date=record.payment_date,
            amount=record.amount,
            flow_type=record.flow_type,
        )
        for record in issue.cashflows
    )
    invested = placement_investment(
        nominal=issue.nominal,
        placement_price_percent=issue.placement_price_percent,
    )
    return InvestmentPosition(
        invested_amount=invested,
        acquisition_date=issue.placement_date,
        receipts=receipts,
    )


def compute_metrics(issue: DfaIssue, bonds: list[MoexBond]) -> IssueMetrics:
    """Рассчитать доходность и премию к облигационному бенчмарку."""
    position = build_position(issue)
    summary = summarize_yields(position)
    benchmark = select_benchmark(bonds, target_maturity=issue.maturity_date)
    spread: Decimal | None = None
    if benchmark is not None:
        # YTM Мосбиржи публикуется до НДФЛ — сравниваем «до налога с налогом».
        spread = spread_to_benchmark_bps(summary.yield_gross_percent, benchmark.ytm)
    return IssueMetrics(
        position=position,
        summary=summary,
        benchmark=benchmark,
        spread_bps=spread,
        premium_class=classify_premium(spread),
    )


def safe_compute_metrics(issue: DfaIssue, bonds: list[MoexBond]) -> IssueMetrics | None:
    """Как `compute_metrics`, но не роняет запрос из-за одного битого выпуска.

    Некорректный график платежей (например, пустой) не должен делать скринер
    недоступным: выпуск пропускается, в лог пишется предупреждение.
    """
    try:
        return compute_metrics(issue, bonds)
    except DOMAIN_METRICS_ERRORS as exc:
        logger.warning(
            "issue_metrics_failed",
            issue_id=issue.id,
            ois_name=issue.ois_name,
            external_id=issue.external_id,
            error=type(exc).__name__,
            detail=str(exc),
        )
        return None
