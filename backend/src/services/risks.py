"""Пересчёт объяснимого риска эмитентов («светофор») по данным ГИР БО и ЦФА.

Сервис связывает ORM и домен:

1. читает эмитентов с отчётностью (`issuer_financials`), выпусками ЦФА и
   облигациями Мосбиржи (признак публичности для трактовки отсутствия БФО);
2. переводит строки в доменные DTO (`FinancialYear`, `DfaIssueSnapshot`);
3. зовёт `domain.scoring.score_issuer` — правила и пороги живут только в домене;
4. идемпотентно материализует результат в `issuers.risk_level` /
   `issuers.risk_reasons` (JSONB), не создавая новых строк и не трогая
   демо-эмитентов seed без отчётности.

Именно этот пересчёт вызывают `scripts/recompute.py` и `scripts/sync_issuers.py`,
поэтому после загрузки ГИР БО риск в БД всегда соответствует свежим данным.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.time import moscow_today
from db.models.bank_metrics import IssuerBankMetrics
from db.models.issue import DfaIssue
from db.models.issuer import Issuer, IssuerFinancial
from db.models.litigation import IssuerLitigationSnapshot
from db.models.rating import IssuerRating
from domain.arbitration import BankCapitalSnapshot, LitigationSnapshot
from domain.debt_spiral import DfaIssueSnapshot
from domain.ratings import IssuerRatingSnapshot
from domain.ratios import FinancialYear
from domain.scoring import IssuerProfile, IssuerRiskScoring, score_issuer
from domain.types import ExtractionStatus, RiskLevel

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RiskRecomputeReport:
    """Итог пересчёта рисков (используется CLI и логами)."""

    as_of: date
    issuers_total: int
    issuers_scored: int
    issuers_updated: int
    issuers_skipped: int
    with_financials: int
    with_spiral_signals: int
    with_ratings: int = 0
    by_level: tuple[tuple[str, int], ...] = ()

    @property
    def level_counts(self) -> dict[str, int]:
        """Счётчики по уровням риска: ``{"low": 3, "medium": 8, "high": 2}``."""
        return dict(self.by_level)

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        levels = ", ".join(f"{level}: {count}" for level, count in self.by_level)
        return [
            f"риски: эмитентов {self.issuers_total}, оценено {self.issuers_scored}, "
            f"обновлено {self.issuers_updated}, пропущено {self.issuers_skipped}",
            f"уровни риска: {levels or 'нет данных'}",
            f"с отчётностью ГИР БО: {self.with_financials}, "
            f"с сигналами долговой спирали: {self.with_spiral_signals}, "
            f"с действующим рейтингом: {self.with_ratings}",
        ]


def financial_year(financial: IssuerFinancial) -> FinancialYear:
    """ORM-строка отчётности → доменный DTO (``None`` остаётся ``None``)."""
    return FinancialYear(
        year=financial.year,
        revenue=financial.revenue,
        net_profit=financial.net_profit,
        total_debt=financial.total_debt,
        short_term_debt=financial.short_term_debt,
        long_term_debt=financial.long_term_debt,
        equity=financial.equity,
        cash=financial.cash,
        current_assets=financial.current_assets,
        total_assets=financial.total_assets,
        interest_expense=financial.interest_expense,
        profit_before_tax=financial.profit_before_tax,
        receivables=financial.receivables,
    )


def issue_snapshot(issue: DfaIssue) -> DfaIssueSnapshot:
    """ORM-выпуск → доменный снимок для детектора долговой спирали."""
    return DfaIssueSnapshot(
        external_id=issue.external_id,
        placement_date=issue.placement_date,
        maturity_date=issue.maturity_date,
        issue_volume=issue.issue_volume,
        coupon_rate=issue.coupon_rate,
        floater_spread=issue.floater_spread,
        coupon_type=issue.coupon_type,
        is_verified=(
            issue.extraction_status is ExtractionStatus.COMPLETE
            and not issue.external_id.startswith("CFARF-")
        ),
    )


def rating_snapshot(rating: IssuerRating) -> IssuerRatingSnapshot:
    """ORM-строка `issuer_ratings` → доменный снимок рейтинга (без I/O)."""
    return IssuerRatingSnapshot(
        agency=rating.agency,
        rating=rating.rating,
        outlook=rating.outlook,
        rating_date=rating.rating_date,
        is_withdrawn=rating.is_withdrawn,
        source_url=rating.source_url,
        fetched_at=rating.fetched_at,
    )


def bank_metrics_snapshot(row: IssuerBankMetrics | None) -> BankCapitalSnapshot | None:
    """ORM-строка `issuer_bank_metrics` → доменный снимок капитала банка."""
    if row is None:
        return None
    return BankCapitalSnapshot(
        report_date=row.report_date,
        capital_f123=row.capital_f123,
        total_assets_f806=row.total_assets_f806,
        equity_f806=row.equity_f806,
        net_profit_f807=row.net_profit_f807,
        n1_0=row.n1_0,
        n1_1=row.n1_1,
        n1_2=row.n1_2,
    )


def litigation_snapshot(row: IssuerLitigationSnapshot | None) -> LitigationSnapshot | None:
    """ORM-строка `issuer_litigation_snapshots` → доменный снимок исков/банкротств."""
    if row is None:
        return None
    return LitigationSnapshot(
        as_of_date=row.as_of_date,
        source=row.source,
        def_count_90d=row.def_count_90d,
        def_sum_90d=row.def_sum_90d,
        def_count_180d=row.def_count_180d,
        def_sum_180d=row.def_sum_180d,
        def_count_prev_365d=row.def_count_prev_365d,
        def_sum_prev_365d=row.def_sum_prev_365d,
        def_active_count=row.def_active_count,
        def_active_sum=row.def_active_sum,
        bankruptcy_cases_active=row.bankruptcy_cases_active,
        fedresurs_status_code=row.fedresurs_status_code,
        fedresurs_is_bankrupt=row.fedresurs_is_bankrupt,
        fedresurs_debtor_intentions_90d=row.fedresurs_debtor_intentions_90d,
        fedresurs_last_debtor_intention_date=row.fedresurs_last_debtor_intention_date,
    )


def issuer_profile(
    issuer: Issuer,
    *,
    reference_date: date,
    bank_metrics: IssuerBankMetrics | None = None,
    litigation: IssuerLitigationSnapshot | None = None,
) -> IssuerProfile:
    """Собрать вход «светофора» из ORM-эмитента и его зависимостей."""
    return IssuerProfile(
        inn=issuer.inn,
        name=issuer.name,
        short_name=issuer.short_name,
        credit_rating=issuer.credit_rating,
        financials=tuple(financial_year(item) for item in issuer.financials),
        issues=tuple(issue_snapshot(item) for item in issuer.issues),
        has_moex_bonds=bool(issuer.moex_bonds),
        reference_date=reference_date,
        ratings=tuple(rating_snapshot(item) for item in issuer.ratings),
        moex_gspread_bps=issuer.moex_bond_gspread_bps,
        moex_bond_count=issuer.moex_bond_count,
        bank_metrics=bank_metrics_snapshot(bank_metrics),
        litigation=litigation_snapshot(litigation),
    )


def apply_scoring(issuer: Issuer, scoring: IssuerRiskScoring) -> bool:
    """Записать результат скоринга в эмитента; ``True`` — если что-то изменилось."""
    payload = scoring.as_payload()
    if issuer.risk_level == scoring.level and issuer.risk_reasons == payload:
        return False
    issuer.risk_level = scoring.level
    issuer.risk_reasons = payload
    return True


async def load_issuers_for_risk(session: AsyncSession) -> list[Issuer]:
    """Загрузить всех эмитентов с отчётностью, выпусками, облигациями и рейтингами."""
    statement = select(Issuer).options(
        selectinload(Issuer.financials),
        selectinload(Issuer.issues),
        selectinload(Issuer.moex_bonds),
        selectinload(Issuer.ratings),
    )
    return list((await session.scalars(statement)).unique().all())


async def load_issuer_bank_metrics(
    session: AsyncSession, inn: str
) -> tuple[IssuerBankMetrics, ...]:
    """Все срезы банковской отчётности ЦБ РФ по ИНН (от новых к старым)."""
    rows = await session.scalars(
        select(IssuerBankMetrics)
        .where(IssuerBankMetrics.issuer_inn == inn)
        .order_by(IssuerBankMetrics.report_date.desc())
    )
    return tuple(rows.all())


async def load_issuer_latest_litigation(
    session: AsyncSession, inn: str
) -> IssuerLitigationSnapshot | None:
    """Последний снимок арбитража/Федресурса по ИНН."""
    return await session.scalar(
        select(IssuerLitigationSnapshot)
        .where(IssuerLitigationSnapshot.issuer_inn == inn)
        .order_by(IssuerLitigationSnapshot.as_of_date.desc(), IssuerLitigationSnapshot.id.desc())
        .limit(1)
    )


async def _load_latest_bank_metrics(session: AsyncSession) -> dict[str, IssuerBankMetrics]:
    latest = (
        select(
            IssuerBankMetrics.issuer_inn,
            func.max(IssuerBankMetrics.report_date).label("max_date"),
        )
        .group_by(IssuerBankMetrics.issuer_inn)
        .subquery()
    )
    rows = await session.scalars(
        select(IssuerBankMetrics).join(
            latest,
            (IssuerBankMetrics.issuer_inn == latest.c.issuer_inn)
            & (IssuerBankMetrics.report_date == latest.c.max_date),
        )
    )
    return {row.issuer_inn: row for row in rows}


async def _load_latest_litigation(
    session: AsyncSession,
) -> dict[str, IssuerLitigationSnapshot]:
    latest = (
        select(
            IssuerLitigationSnapshot.issuer_inn,
            func.max(IssuerLitigationSnapshot.id).label("max_id"),
        )
        .group_by(IssuerLitigationSnapshot.issuer_inn)
        .subquery()
    )
    rows = await session.scalars(
        select(IssuerLitigationSnapshot).join(
            latest, IssuerLitigationSnapshot.id == latest.c.max_id
        )
    )
    return {row.issuer_inn: row for row in rows}


async def recompute_risks(
    session: AsyncSession, *, as_of: date | None = None
) -> RiskRecomputeReport:
    """Идемпотентно пересчитать риск всех эмитентов.

    Демо-эмитенты seed без отчётности пропускаются: их уровень задан
    демонстрационными данными и не должен меняться пересчётом по живой БД.
    """
    today = as_of or moscow_today()
    issuers = await load_issuers_for_risk(session)
    bank_metrics_map = await _load_latest_bank_metrics(session)
    litigation_map = await _load_latest_litigation(session)
    counts: dict[RiskLevel, int] = dict.fromkeys(RiskLevel, 0)
    updated = 0
    skipped = 0
    with_financials = 0
    with_spiral = 0
    with_ratings = 0
    scored = 0

    for issuer in issuers:
        if issuer.is_demo and not issuer.financials:
            skipped += 1
            continue
        profile = issuer_profile(
            issuer,
            reference_date=today,
            bank_metrics=bank_metrics_map.get(issuer.inn),
            litigation=litigation_map.get(issuer.inn),
        )
        scoring = score_issuer(profile)
        scored += 1
        if apply_scoring(issuer, scoring):
            updated += 1
        counts[scoring.level] += 1
        if scoring.ratios.has_data:
            with_financials += 1
        if scoring.debt_spiral.has_signals:
            with_spiral += 1
        if profile.best_rating is not None:
            with_ratings += 1

    await session.flush()
    report = RiskRecomputeReport(
        as_of=today,
        issuers_total=len(issuers),
        issuers_scored=scored,
        issuers_updated=updated,
        issuers_skipped=skipped,
        with_financials=with_financials,
        with_spiral_signals=with_spiral,
        with_ratings=with_ratings,
        by_level=tuple((level.value, counts[level]) for level in RiskLevel),
    )
    logger.info(
        "issuer_risks_recomputed",
        as_of=str(report.as_of),
        issuers=report.issuers_total,
        scored=report.issuers_scored,
        updated=report.issuers_updated,
        skipped=report.issuers_skipped,
        with_financials=report.with_financials,
        with_spiral_signals=report.with_spiral_signals,
        with_ratings=report.with_ratings,
        by_level=report.level_counts,
    )
    return report
