"""Материализация метрик выпусков: XIRR, G-spread к ОФЗ, премия к бонду MOEX.

Сервис связывает три источника и домен:

1. **график выплат** выпуска (`cashflows`), для флоатеров пересчитанный по живой
   ключевой ставке ЦБ (`cbr_key_rates`) через `domain.schedule`;
2. **кривую ОФЗ** (`ofz_yield_curve`) — интерполяция на срок выпуска и G-spread;
3. **облигации эмитента** (`moex_bonds`) — выбор бенчмарка (`domain.benchmark`).

Результат один раз пишется в `issue_metrics`; API и UI читают готовые значения и
ничего не пересчитывают (ADR `docs/adr/0004-materialized-issue-metrics.md`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, raiseload, selectinload

from core.time import moscow_today, now_utc
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.metrics import IssueMetrics
from db.models.moex import MoexBond
from db.models.rates import CbrKeyRate, OfzYieldCurve
from domain.benchmark import BondCandidate, select_benchmark
from domain.cashflow import CashFlow, CashFlowError, InvestmentPosition
from domain.money import HUNDRED, PERCENT_QUANT, MoneyError
from domain.ofz import (
    YieldCurvePoint,
    days_to_maturity,
    interpolate_ofz_yield,
    spread_to_ofz_bps,
    years_to_maturity,
)
from domain.returns import classify_premium, spread_to_benchmark_bps
from domain.schedule import (
    ScheduleError,
    floater_rate_percent,
    placement_investment,
    rescale_coupon_flows,
)
from domain.tax import NDFL_BASE_RATE, NDFL_PROGRESSIVE_RATE, net_position_flat
from domain.types import CouponType, ExtractionStatus, PremiumClass
from domain.xirr import XirrError, xirr

logger = structlog.get_logger(__name__)

#: Ошибки домена, которые не должны ронять пересчёт всего рынка.
DOMAIN_METRICS_ERRORS = (CashFlowError, XirrError, ScheduleError, MoneyError)


@dataclass(frozen=True, slots=True)
class MarketContext:
    """Срез рыночных данных на дату расчёта."""

    as_of: date
    key_rate_percent: Decimal | None
    key_rate_effective_date: date | None
    curve_date: date | None
    ofz_curve: tuple[YieldCurvePoint, ...]


@dataclass(frozen=True, slots=True)
class IssueMetricValues:
    """Рассчитанные метрики одного выпуска (до записи в БД)."""

    key_rate_used: Decimal | None
    gross_xirr: Decimal | None
    net_xirr_13: Decimal | None
    net_xirr_15: Decimal | None
    days_to_maturity: int
    benchmark_secid: str | None
    benchmark_ytm: Decimal | None
    spread_to_moex_bps: Decimal | None
    ofz_ytm: Decimal | None
    spread_to_ofz_bps: Decimal | None
    premium_class: PremiumClass | None


@dataclass(frozen=True, slots=True)
class MetricsRecomputeReport:
    """Итог пересчёта метрик (используется CLI и `sync_runs`)."""

    as_of: date
    issues_total: int
    metrics_written: int
    issues_skipped: int
    key_rate_percent: Decimal | None
    curve_date: date | None
    curve_points: int


def bond_candidates(bonds: Sequence[MoexBond]) -> tuple[BondCandidate, ...]:
    """ORM-облигации → доменные кандидаты в бенчмарк."""
    return tuple(
        BondCandidate(
            secid=bond.secid,
            short_name=bond.short_name,
            ytm_percent=bond.ytm,
            maturity_date=bond.maturity_date,
            liquidity_tier=bond.liquidity_tier,
            is_traded=bond.is_traded,
        )
        for bond in bonds
    )


def build_position(issue: DfaIssue, *, context: MarketContext) -> InvestmentPosition:
    """Позиция инвестора; купоны флоатера пересчитываются по живой ключевой ставке."""
    nominal = issue.nominal
    placement_date = issue.placement_date
    if nominal is None or placement_date is None:
        msg = "Для расчёта позиции нужны номинал и дата размещения"
        raise CashFlowError(msg)

    receipts: tuple[CashFlow, ...] = tuple(
        CashFlow(
            payment_date=record.payment_date,
            amount=record.amount,
            flow_type=record.flow_type,
        )
        for record in issue.cashflows
    )
    if (
        issue.coupon_type is CouponType.FLOATER
        and context.key_rate_percent is not None
        and issue.floater_spread is not None
        and receipts
    ):
        annual_rate = floater_rate_percent(
            key_rate_percent=context.key_rate_percent,
            spread_percent=issue.floater_spread,
        )
        receipts = rescale_coupon_flows(
            receipts,
            nominal=nominal,
            annual_rate_percent=annual_rate,
            acquisition_date=placement_date,
        )

    invested = placement_investment(
        nominal=nominal,
        placement_price_percent=issue.placement_price_percent,
    )
    return InvestmentPosition(
        invested_amount=invested,
        acquisition_date=placement_date,
        receipts=receipts,
    )


def _percent(value: Decimal) -> Decimal:
    """Доля (0.1842) → проценты годовых с точностью 0.0001."""
    return (value * HUNDRED).quantize(PERCENT_QUANT)


def compute_issue_metrics(
    issue: DfaIssue,
    *,
    bonds: Sequence[BondCandidate],
    context: MarketContext,
) -> IssueMetricValues:
    """Рассчитать материализуемые метрики выпуска (без I/O)."""
    maturity_date = issue.maturity_date
    if maturity_date is None:
        msg = "Для расчёта метрик нужна дата погашения выпуска"
        raise CashFlowError(msg)

    position = build_position(issue, context=context)
    gross = _percent(xirr(position.flows))
    net_13 = _percent(xirr(net_position_flat(position, rate=NDFL_BASE_RATE).flows))
    net_15 = _percent(xirr(net_position_flat(position, rate=NDFL_PROGRESSIVE_RATE).flows))

    tenure_days = days_to_maturity(as_of=context.as_of, maturity_date=maturity_date)
    tenor_years = years_to_maturity(as_of=context.as_of, maturity_date=maturity_date)
    ofz_ytm = interpolate_ofz_yield(context.ofz_curve, tenor_years)

    benchmark = select_benchmark(bonds, target_maturity=maturity_date, as_of=context.as_of)
    spread_moex = (
        spread_to_benchmark_bps(gross, benchmark.ytm_percent) if benchmark is not None else None
    )
    spread_ofz = spread_to_ofz_bps(gross, ofz_ytm)
    key_rate_used = context.key_rate_percent if issue.coupon_type is CouponType.FLOATER else None
    return IssueMetricValues(
        key_rate_used=key_rate_used,
        gross_xirr=gross,
        net_xirr_13=net_13,
        net_xirr_15=net_15,
        days_to_maturity=tenure_days,
        benchmark_secid=benchmark.secid if benchmark is not None else None,
        benchmark_ytm=benchmark.ytm_percent if benchmark is not None else None,
        spread_to_moex_bps=spread_moex,
        ofz_ytm=ofz_ytm,
        spread_to_ofz_bps=spread_ofz,
        premium_class=classify_premium(spread_moex),
    )


def safe_compute_issue_metrics(
    issue: DfaIssue,
    *,
    bonds: Sequence[BondCandidate],
    context: MarketContext,
) -> IssueMetricValues | None:
    """Как :func:`compute_issue_metrics`, но битый выпуск не роняет весь рынок.

    Выпуск со статусом ``needs_extraction`` (данные ждут разбора PDF) не имеет
    графика выплат и обязательных параметров — для него метрики не считаются,
    в скринере доходность остаётся ``NULL`` и строка уходит в конец
    (`NULLS LAST`).
    """
    if (
        issue.coupon_type is None
        or issue.nominal is None
        or issue.placement_date is None
        or issue.maturity_date is None
        or not issue.cashflows
    ):
        logger.debug(
            "issue_metrics_skipped_incomplete",
            issue_id=issue.id,
            ois_name=issue.ois_name,
            external_id=issue.external_id,
            extraction_status=str(issue.extraction_status),
        )
        return None
    try:
        return compute_issue_metrics(issue, bonds=bonds, context=context)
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


async def load_market_context(session: AsyncSession, *, as_of: date | None = None) -> MarketContext:
    """Прочитать актуальную ключевую ставку и последнюю кривую ОФЗ из БД."""
    today = as_of or moscow_today()
    key_rate_row = await session.scalar(
        select(CbrKeyRate)
        .where(CbrKeyRate.effective_date <= today)
        .order_by(CbrKeyRate.effective_date.desc())
        .limit(1)
    )
    curve_day = await session.scalar(
        select(func.max(OfzYieldCurve.curve_date)).where(OfzYieldCurve.curve_date <= today)
    )
    points: tuple[YieldCurvePoint, ...] = ()
    if curve_day is not None:
        curve_rows = list(
            await session.scalars(
                select(OfzYieldCurve)
                .where(OfzYieldCurve.curve_date == curve_day)
                .order_by(OfzYieldCurve.tenor_years)
            )
        )
        points = tuple(
            YieldCurvePoint(tenor_years=row.tenor_years, ytm_percent=row.ytm) for row in curve_rows
        )
    return MarketContext(
        as_of=today,
        key_rate_percent=key_rate_row.rate if key_rate_row is not None else None,
        key_rate_effective_date=(key_rate_row.effective_date if key_rate_row is not None else None),
        curve_date=curve_day,
        ofz_curve=points,
    )


async def load_issues_for_metrics(session: AsyncSession) -> list[DfaIssue]:
    """Загрузить выпуски с полными данными, графиком и облигациями эмитента.

    Выпуски со статусом ``needs_extraction`` не участвуют: их параметры ещё
    не извлечены из PDF, поэтому метрики для них не определены.
    """
    statement = (
        select(DfaIssue)
        .where(DfaIssue.extraction_status == ExtractionStatus.COMPLETE)
        .options(
            selectinload(DfaIssue.cashflows),
            joinedload(DfaIssue.issuer).options(
                selectinload(Issuer.moex_bonds),
                raiseload(Issuer.issues),
                raiseload(Issuer.financials),
            ),
        )
    )
    return list((await session.scalars(statement)).unique().all())


async def recompute_metrics(
    session: AsyncSession, *, as_of: date | None = None
) -> MetricsRecomputeReport:
    """Идемпотентно пересчитать `issue_metrics` для всех выпусков.

    Устаревшие строки (выпуски удалены или график стал некорректным) удаляются,
    поэтому таблица всегда соответствует текущему состоянию данных.
    """
    context = await load_market_context(session, as_of=as_of)
    issues = await load_issues_for_metrics(session)
    computed_at = now_utc()
    payload: list[dict[str, object]] = []
    skipped = 0

    for issue in issues:
        values = safe_compute_issue_metrics(
            issue,
            bonds=bond_candidates(issue.issuer.moex_bonds if issue.issuer is not None else ()),
            context=context,
        )
        if values is None:
            skipped += 1
            continue
        payload.append(
            {
                "issue_id": issue.id,
                "cbr_key_rate_used": values.key_rate_used,
                "gross_xirr": values.gross_xirr,
                "net_xirr_13": values.net_xirr_13,
                "net_xirr_15": values.net_xirr_15,
                "days_to_maturity": values.days_to_maturity,
                "moex_benchmark_secid": values.benchmark_secid,
                "moex_benchmark_ytm": values.benchmark_ytm,
                "spread_to_moex_bps": values.spread_to_moex_bps,
                "ofz_benchmark_ytm": values.ofz_ytm,
                "spread_to_ofz_bps": values.spread_to_ofz_bps,
                "computed_at": computed_at,
            }
        )

    if payload:
        statement = pg_insert(IssueMetrics).values(payload)
        statement = statement.on_conflict_do_update(
            index_elements=[IssueMetrics.issue_id],
            set_={
                column: statement.excluded[column]
                for column in (
                    "cbr_key_rate_used",
                    "gross_xirr",
                    "net_xirr_13",
                    "net_xirr_15",
                    "days_to_maturity",
                    "moex_benchmark_secid",
                    "moex_benchmark_ytm",
                    "spread_to_moex_bps",
                    "ofz_benchmark_ytm",
                    "spread_to_ofz_bps",
                    "computed_at",
                )
            },
        )
        await session.execute(statement)
        await session.execute(
            delete(IssueMetrics).where(
                IssueMetrics.issue_id.notin_([row["issue_id"] for row in payload])
            )
        )
    else:
        await session.execute(delete(IssueMetrics))

    await session.flush()
    report = MetricsRecomputeReport(
        as_of=context.as_of,
        issues_total=len(issues),
        metrics_written=len(payload),
        issues_skipped=skipped,
        key_rate_percent=context.key_rate_percent,
        curve_date=context.curve_date,
        curve_points=len(context.ofz_curve),
    )
    logger.info(
        "issue_metrics_recomputed",
        as_of=str(report.as_of),
        issues=report.issues_total,
        written=report.metrics_written,
        skipped=report.issues_skipped,
        key_rate=str(report.key_rate_percent),
        curve_date=str(report.curve_date),
        curve_points=report.curve_points,
    )
    return report
