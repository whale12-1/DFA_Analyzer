"""Материализация метрик выпусков: XIRR, G-spread к ОФЗ, премия к бонду MOEX.

Сервис связывает три источника и домен:

1. **график выплат** выпуска (`cashflows`), для флоатеров пересчитанный по живой
   ключевой ставке ЦБ (`cbr_key_rates`) через `domain.schedule` — пересчитываются
   только будущие выплаты (`payment_date > as_of`), прошедшие не переписываются;
2. **кривую ОФЗ** (`ofz_yield_curve`) — интерполяция на срок выпуска и G-spread
   с явным флагом клэмпинга края кривой (`ofz_curve_clamped`);
3. **облигации эмитента** (`moex_bonds`) — выбор бенчмарка (`domain.benchmark`):
   только торгуемые бумаги с реальными сделками и правдоподобной YTM.

Горизонты и даты разграничены:

* ``gross_xirr``/``net_xirr`` считаются от даты размещения (цена размещения +
  график) — это доходность на момент размещения;
* ``days_to_maturity`` — срок от даты расчёта ``as_of`` (текущий горизонт);
* ``rates_as_of`` — дата, на которую сопоставлены рыночные ориентиры (``as_of``
  для обращающихся выпусков, дата размещения для ещё не размещённых); вместе с
  ``ofz_curve_date`` это показывает, какие именно даты сравнивались;
* для погашенных выпусков (``maturity_date <= as_of``) рыночные спреды
  не считаются: ``metrics_skip_reason = matured``, XIRR остаётся историческим.

Независимо от полноты данных строка `issue_metrics` пишется всегда: если метрики
не рассчитаны, числовые поля ``NULL``, а причина — в ``metrics_skip_reason``
(`needs_extraction` / `needs_review` / `incomplete_data` / `missing_ofz_curve` /
`missing_benchmark` / ...). Отсутствие метрики не выглядит как «ноль».

Результат один раз пишется в `issue_metrics`; API и UI читают готовые значения и
ничего не пересчитывают (ADR `docs/adr/0004-materialized-issue-metrics.md`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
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
from domain.benchmark import BondCandidate, is_reasonable_spread, select_benchmark
from domain.cashflow import CashFlow, CashFlowError, InvestmentPosition
from domain.money import HUNDRED, PERCENT_QUANT, ZERO, MoneyError
from domain.ofz import (
    OfzYieldQuote,
    YieldCurvePoint,
    days_to_maturity,
    lookup_ofz_yield,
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
from domain.types import (
    CouponType,
    ExtractionStatus,
    FlowType,
    InstrumentKind,
    KeyRateSource,
    MetricsSkipReason,
    PremiumClass,
)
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
    key_rate_source: KeyRateSource | None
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
    ofz_curve_clamped: bool | None
    ofz_curve_date: date | None
    rates_as_of: date
    metrics_skip_reason: MetricsSkipReason | None


@dataclass(frozen=True, slots=True)
class IssueMetricResult:
    """Итог расчёта метрик одного выпуска: значения либо причина пропуска."""

    values: IssueMetricValues | None
    skip_reason: MetricsSkipReason | None

    @property
    def skipped(self) -> bool:
        """Метрики не рассчитаны вовсе (``values`` нет)."""
        return self.values is None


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
    skip_reasons: dict[str, int] = field(default_factory=dict)


def bond_candidates(bonds: Sequence[MoexBond]) -> tuple[BondCandidate, ...]:
    """ORM-облигации → доменные кандидаты в бенчмарк (со сделками и оборотом)."""
    return tuple(
        BondCandidate(
            secid=bond.secid,
            short_name=bond.short_name,
            ytm_percent=bond.ytm,
            maturity_date=bond.maturity_date,
            liquidity_tier=bond.liquidity_tier,
            is_traded=bond.is_traded,
            num_trades=bond.num_trades,
            turnover_rub=bond.turnover_rub,
        )
        for bond in bonds
    )


def floater_rate(
    issue: DfaIssue, *, context: MarketContext
) -> tuple[Decimal | None, KeyRateSource | None]:
    """Ключевая ставка и её источник для пересчёта купонов флоатера.

    Приоритет: живая ставка ЦБ (`cbr_key_rates`) → допущение выпуска
    (`dfa_issues.assumed_key_rate`, график из PDF) → ставки нет (`missing`).
    Для не-флоатеров возвращается ``(None, None)``.
    """
    if issue.coupon_type is not CouponType.FLOATER:
        return None, None
    if context.key_rate_percent is not None:
        return context.key_rate_percent, KeyRateSource.CBR
    if issue.assumed_key_rate is not None:
        return issue.assumed_key_rate, KeyRateSource.ASSUMED
    return None, KeyRateSource.MISSING


def build_position(issue: DfaIssue, *, context: MarketContext) -> InvestmentPosition:
    """Позиция инвестора; купоны флоатера пересчитываются по живой ключевой ставке.

    Пересчёт ограничен будущими выплатами (``payment_date > context.as_of``):
    уже состоявшиеся купоны сохраняют фактическую сумму. Если живой ставки нет,
    используется сохранённый график (построенный по `assumed_key_rate`) — без
    молчаливой подмены нулём (источник виден в ``key_rate_source``).
    """
    nominal = issue.nominal
    placement_date = issue.placement_date
    if nominal is None or nominal <= ZERO or placement_date is None:
        msg = "Для расчёта позиции нужны положительный номинал и дата размещения"
        raise CashFlowError(msg)

    receipts: tuple[CashFlow, ...] = tuple(
        CashFlow(
            payment_date=record.payment_date,
            amount=record.amount,
            flow_type=record.flow_type,
        )
        for record in issue.cashflows
    )
    key_rate_percent, _ = floater_rate(issue, context=context)
    if (
        issue.coupon_type is CouponType.FLOATER
        and key_rate_percent is not None
        and issue.floater_spread is not None
        and receipts
    ):
        annual_rate = floater_rate_percent(
            key_rate_percent=key_rate_percent,
            spread_percent=issue.floater_spread,
        )
        receipts = rescale_coupon_flows(
            receipts,
            nominal=nominal,
            annual_rate_percent=annual_rate,
            acquisition_date=placement_date,
            as_of=context.as_of,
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
    matured = maturity_date <= context.as_of
    # Доходность считается от даты размещения (цена размещения + график), поэтому
    # срок для сопоставления с рынком отсчитывается от той же опорной даты:
    # для будущего размещения — от placement_date, для обращающегося — от as_of.
    placement_date = issue.placement_date
    rates_as_of = (
        placement_date
        if placement_date is not None and placement_date > context.as_of
        else context.as_of
    )
    key_rate_percent, key_rate_source = floater_rate(issue, context=context)

    ofz_quote: OfzYieldQuote | None = None
    benchmark: BondCandidate | None = None
    if not matured:
        tenor_years = years_to_maturity(as_of=rates_as_of, maturity_date=maturity_date)
        ofz_quote = lookup_ofz_yield(context.ofz_curve, tenor_years)
        benchmark = select_benchmark(
            bonds,
            target_maturity=maturity_date,
            as_of=rates_as_of,
            key_rate_percent=context.key_rate_percent,
        )

    ofz_ytm = ofz_quote.ytm_percent if ofz_quote is not None else None
    spread_ofz = spread_to_ofz_bps(gross, ofz_ytm) if not matured else None

    spread_moex: Decimal | None = None
    if benchmark is not None:
        candidate_spread = spread_to_benchmark_bps(gross, benchmark.ytm_percent)
        if is_reasonable_spread(candidate_spread):
            spread_moex = candidate_spread
        else:
            # Бенчмарк с «мусорной» YTM даёт премию в тысячи б.п. — это не
            # рыночный сигнал, а дефект данных: бумагу не используем.
            logger.info(
                "issue_metrics_benchmark_discarded",
                issue_id=issue.id,
                ois_name=issue.ois_name,
                external_id=issue.external_id,
                secid=benchmark.secid,
                benchmark_ytm=str(benchmark.ytm_percent),
                spread_bps=str(candidate_spread),
            )
            benchmark = None

    skip_reason: MetricsSkipReason | None = None
    if matured:
        skip_reason = MetricsSkipReason.MATURED
    elif ofz_ytm is None:
        skip_reason = MetricsSkipReason.MISSING_OFZ_CURVE
    elif benchmark is None:
        skip_reason = MetricsSkipReason.MISSING_BENCHMARK

    return IssueMetricValues(
        key_rate_used=key_rate_percent,
        key_rate_source=key_rate_source,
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
        ofz_curve_clamped=(ofz_quote.clamped if ofz_quote is not None else None),
        ofz_curve_date=(context.curve_date if ofz_quote is not None else None),
        rates_as_of=rates_as_of,
        metrics_skip_reason=skip_reason,
    )


def _log_skip(issue: DfaIssue, reason: MetricsSkipReason) -> IssueMetricResult:
    """Залогировать пропуск расчёта и вернуть результат с причиной."""
    logger.debug(
        "issue_metrics_skipped",
        issue_id=issue.id,
        ois_name=issue.ois_name,
        external_id=issue.external_id,
        extraction_status=str(issue.extraction_status),
        reason=reason.value,
    )
    return IssueMetricResult(values=None, skip_reason=reason)


def evaluate_issue_metrics(
    issue: DfaIssue,
    *,
    bonds: Sequence[BondCandidate],
    context: MarketContext,
) -> IssueMetricResult:
    """Рассчитать метрики или вернуть явную причину пропуска (без исключений).

    Выпуск со статусом ``needs_extraction`` / ``needs_review`` / ``failed`` не
    имеет полных параметров и графика — для него метрики не считаются, но строка
    метрик пишется с причиной (`metrics_skip_reason`), чтобы отсутствие значения
    не выглядело как «ноль». Битый выпуск не роняет пересчёт всего рынка.
    """
    status = issue.extraction_status
    if status is not ExtractionStatus.COMPLETE:
        if issue.instrument_kind is not None and issue.instrument_kind is not InstrumentKind.DEBT:
            return _log_skip(issue, MetricsSkipReason.NON_DEBT_INSTRUMENT)
        if issue.document_unavailable_reason is not None:
            return _log_skip(issue, MetricsSkipReason.DOCUMENT_UNAVAILABLE)
    if status is ExtractionStatus.NEEDS_EXTRACTION:
        return _log_skip(issue, MetricsSkipReason.NEEDS_EXTRACTION)
    if status is ExtractionStatus.NEEDS_REVIEW:
        return _log_skip(issue, MetricsSkipReason.NEEDS_REVIEW)
    if status is ExtractionStatus.FAILED:
        return _log_skip(issue, MetricsSkipReason.FAILED)
    if (
        issue.coupon_type is None
        or issue.nominal is None
        or issue.nominal <= ZERO
        or issue.placement_date is None
        or issue.maturity_date is None
        or not issue.cashflows
    ):
        return _log_skip(issue, MetricsSkipReason.INCOMPLETE_DATA)
    if issue.maturity_date <= issue.placement_date:
        return _log_skip(issue, MetricsSkipReason.NEEDS_REVIEW)
    if issue.placement_price_percent is not None and (
        issue.placement_price_percent <= ZERO or issue.placement_price_percent > Decimal("200")
    ):
        return _log_skip(issue, MetricsSkipReason.NEEDS_REVIEW)
    redemption_sum = sum(
        (cf.amount for cf in issue.cashflows if cf.flow_type is FlowType.REDEMPTION),
        ZERO,
    )
    if redemption_sum > ZERO:
        ratio = redemption_sum / issue.nominal
        if ratio > Decimal("2") or ratio < Decimal("0.5"):
            return _log_skip(issue, MetricsSkipReason.NEEDS_REVIEW)
    try:
        values = compute_issue_metrics(issue, bonds=bonds, context=context)
    except DOMAIN_METRICS_ERRORS as exc:
        logger.warning(
            "issue_metrics_failed",
            issue_id=issue.id,
            ois_name=issue.ois_name,
            external_id=issue.external_id,
            error=type(exc).__name__,
            detail=str(exc),
        )
        return IssueMetricResult(values=None, skip_reason=MetricsSkipReason.CALCULATION_ERROR)
    return IssueMetricResult(values=values, skip_reason=values.metrics_skip_reason)


def safe_compute_issue_metrics(
    issue: DfaIssue,
    *,
    bonds: Sequence[BondCandidate],
    context: MarketContext,
) -> IssueMetricValues | None:
    """Как :func:`compute_issue_metrics`, но битый выпуск не роняет весь рынок.

    Обёртка над :func:`evaluate_issue_metrics`, возвращающая только значения
    (``None`` — метрики не рассчитаны; причина доступна в результате оценки).
    """
    return evaluate_issue_metrics(issue, bonds=bonds, context=context).values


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
    """Загрузить все выпуски с графиком и облигациями эмитента.

    Загружаются и неполные выпуски: по ним пишется строка метрик с причиной
    пропуска (`needs_extraction` / `needs_review` / `incomplete_data`), поэтому
    отсутствие доходности объяснимо, а не выглядит как ноль.
    """
    statement = (
        select(DfaIssue)
        .order_by(DfaIssue.id)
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


#: Сколько строк писать одним INSERT: asyncpg не принимает > 32767 параметров
#: на запрос (17 колонок × строки), поэтому upsert идёт батчами.
METRICS_UPSERT_CHUNK = 500

#: Колонки `issue_metrics`, которые обновляются при upsert.
METRICS_COLUMNS = (
    "cbr_key_rate_used",
    "key_rate_source",
    "gross_xirr",
    "net_xirr_13",
    "net_xirr_15",
    "days_to_maturity",
    "moex_benchmark_secid",
    "moex_benchmark_ytm",
    "spread_to_moex_bps",
    "ofz_benchmark_ytm",
    "spread_to_ofz_bps",
    "ofz_curve_clamped",
    "ofz_curve_date",
    "rates_as_of",
    "metrics_skip_reason",
    "computed_at",
)


def _metric_row(
    issue: DfaIssue,
    *,
    values: IssueMetricValues | None,
    skip_reason: MetricsSkipReason | None,
    computed_at: datetime,
) -> dict[str, object]:
    """Строка payload для upsert `issue_metrics` (значения или причина пропуска)."""
    row: dict[str, object] = {
        "issue_id": issue.id,
        "cbr_key_rate_used": None,
        "key_rate_source": None,
        "gross_xirr": None,
        "net_xirr_13": None,
        "net_xirr_15": None,
        "days_to_maturity": None,
        "moex_benchmark_secid": None,
        "moex_benchmark_ytm": None,
        "spread_to_moex_bps": None,
        "ofz_benchmark_ytm": None,
        "spread_to_ofz_bps": None,
        "ofz_curve_clamped": None,
        "ofz_curve_date": None,
        "rates_as_of": None,
        "metrics_skip_reason": skip_reason,
        "computed_at": computed_at,
    }
    if values is not None:
        row.update(
            {
                "cbr_key_rate_used": values.key_rate_used,
                "key_rate_source": values.key_rate_source,
                "gross_xirr": values.gross_xirr,
                "net_xirr_13": values.net_xirr_13,
                "net_xirr_15": values.net_xirr_15,
                "days_to_maturity": values.days_to_maturity,
                "moex_benchmark_secid": values.benchmark_secid,
                "moex_benchmark_ytm": values.benchmark_ytm,
                "spread_to_moex_bps": values.spread_to_moex_bps,
                "ofz_benchmark_ytm": values.ofz_ytm,
                "spread_to_ofz_bps": values.spread_to_ofz_bps,
                "ofz_curve_clamped": values.ofz_curve_clamped,
                "ofz_curve_date": values.ofz_curve_date,
                "rates_as_of": values.rates_as_of,
                "metrics_skip_reason": values.metrics_skip_reason,
            }
        )
    return row


async def recompute_metrics(
    session: AsyncSession, *, as_of: date | None = None
) -> MetricsRecomputeReport:
    """Идемпотентно пересчитать `issue_metrics` для всех выпусков.

    Строка пишется для каждого выпуска: рассчитанные метрики либо ``NULL`` +
    ``metrics_skip_reason``. Устаревшие строки (выпуски удалены) удаляются,
    поэтому таблица всегда соответствует текущему состоянию данных.
    """
    context = await load_market_context(session, as_of=as_of)
    issues = await load_issues_for_metrics(session)
    computed_at = now_utc()
    payload: list[dict[str, object]] = []
    skipped = 0
    written = 0
    skip_reasons: dict[str, int] = {}

    for issue in issues:
        result = evaluate_issue_metrics(
            issue,
            bonds=bond_candidates(issue.issuer.moex_bonds if issue.issuer is not None else ()),
            context=context,
        )
        values = result.values
        skip_reason = result.skip_reason
        if values is None:
            skipped += 1
        else:
            written += 1
        if skip_reason is not None:
            skip_reasons[skip_reason.value] = skip_reasons.get(skip_reason.value, 0) + 1
        payload.append(
            _metric_row(
                issue,
                values=values,
                skip_reason=skip_reason,
                computed_at=computed_at,
            )
        )

    if payload:
        for start in range(0, len(payload), METRICS_UPSERT_CHUNK):
            chunk = payload[start : start + METRICS_UPSERT_CHUNK]
            statement = pg_insert(IssueMetrics).values(chunk)
            statement = statement.on_conflict_do_update(
                index_elements=[IssueMetrics.issue_id],
                set_={column: statement.excluded[column] for column in METRICS_COLUMNS},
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
        metrics_written=written,
        issues_skipped=skipped,
        key_rate_percent=context.key_rate_percent,
        curve_date=context.curve_date,
        curve_points=len(context.ofz_curve),
        skip_reasons=skip_reasons,
    )
    logger.info(
        "issue_metrics_recomputed",
        as_of=str(report.as_of),
        issues=report.issues_total,
        written=report.metrics_written,
        skipped=report.issues_skipped,
        skip_reasons=report.skip_reasons,
        key_rate=str(report.key_rate_percent),
        curve_date=str(report.curve_date),
        curve_points=report.curve_points,
    )
    return report
