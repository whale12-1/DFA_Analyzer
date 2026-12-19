"""Рыночная сводка для шапки UI: ключевая ставка, кривая ОФЗ, статусы синхронизаций."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.time import moscow_today
from db.models.bank_metrics import IssuerBankMetrics
from db.models.issue import DfaIssue
from db.models.issuer import Issuer, IssuerFinancial
from db.models.litigation import IssuerLitigationSnapshot
from db.models.moex import MoexBond
from db.models.rates import CbrKeyRate, OfzYieldCurve
from db.models.rating import IssuerRating
from db.models.sync import SyncRun
from domain.types import ExtractionStatus, InstrumentKind, MarketSource


@dataclass(frozen=True, slots=True)
class MarketOverview:
    """Актуальное состояние рыночных данных в БД."""

    key_rate: CbrKeyRate | None
    curve_date: date | None
    curve_points: int
    latest_runs: tuple[SyncRun, ...]
    issues_total: int
    issuers_total: int
    moex_bonds_total: int
    live_issues_total: int = 0
    demo_issues_total: int = 0
    needs_extraction_total: int = 0
    needs_review_total: int = 0
    awaiting_document_total: int = 0
    parser_gap_total: int = 0
    non_debt_total: int = 0
    document_unavailable_total: int = 0
    pdf_extraction_run: SyncRun | None = None
    girbo_run: SyncRun | None = None
    ratings_acra_run: SyncRun | None = None
    ratings_raexpert_run: SyncRun | None = None
    issuers_with_financials_total: int = 0
    issuers_with_ratings_total: int = 0
    issuers_with_bank_metrics_total: int = 0
    issuers_with_litigation_total: int = 0


async def fetch_market_overview(session: AsyncSession) -> MarketOverview:
    """Собрать сводку: ставка ЦБ, дата кривой ОФЗ, последние запуски, счётчики."""
    today = moscow_today()
    key_rate = await session.scalar(
        select(CbrKeyRate)
        .where(CbrKeyRate.effective_date <= today)
        .order_by(CbrKeyRate.effective_date.desc())
        .limit(1)
    )
    curve_date = await session.scalar(select(func.max(OfzYieldCurve.curve_date)))
    curve_points = 0
    if curve_date is not None:
        curve_points = (
            await session.scalar(
                select(func.count())
                .select_from(OfzYieldCurve)
                .where(OfzYieldCurve.curve_date == curve_date)
            )
            or 0
        )

    # Последний запуск по каждому источнику: id растёт с каждым прогоном,
    # поэтому max(id) в группе источника — это самый свежий `sync_runs`-ряд.
    latest_ids = select(func.max(SyncRun.id)).group_by(SyncRun.source)
    latest_runs = tuple(
        (
            await session.scalars(
                select(SyncRun).where(SyncRun.id.in_(latest_ids)).order_by(SyncRun.source)
            )
        ).all()
    )

    issues_total = await session.scalar(select(func.count()).select_from(DfaIssue)) or 0
    issuers_total = await session.scalar(select(func.count()).select_from(Issuer)) or 0
    bonds_total = await session.scalar(select(func.count()).select_from(MoexBond)) or 0
    live_issues_total = (
        await session.scalar(
            select(func.count()).select_from(DfaIssue).where(DfaIssue.is_demo.is_(False))
        )
        or 0
    )
    demo_issues_total = (
        await session.scalar(
            select(func.count()).select_from(DfaIssue).where(DfaIssue.is_demo.is_(True))
        )
        or 0
    )
    needs_extraction_total = (
        await session.scalar(
            select(func.count())
            .select_from(DfaIssue)
            .where(DfaIssue.extraction_status == ExtractionStatus.NEEDS_EXTRACTION)
        )
        or 0
    )
    needs_review_total = (
        await session.scalar(
            select(func.count())
            .select_from(DfaIssue)
            .where(DfaIssue.extraction_status == ExtractionStatus.NEEDS_REVIEW)
        )
        or 0
    )
    # Честная разбивка needs_extraction (без смешивания с уже скачанным PDF и недолговыми).
    awaiting_document_total = (
        await session.scalar(
            select(func.count())
            .select_from(DfaIssue)
            .where(
                DfaIssue.extraction_status == ExtractionStatus.NEEDS_EXTRACTION,
                DfaIssue.document_raw_id.is_(None),
                DfaIssue.document_unavailable_reason.is_(None),
            )
        )
        or 0
    )
    parser_gap_total = (
        await session.scalar(
            select(func.count())
            .select_from(DfaIssue)
            .where(
                DfaIssue.extraction_status == ExtractionStatus.NEEDS_EXTRACTION,
                DfaIssue.document_raw_id.is_not(None),
                DfaIssue.instrument_kind.is_(None),
            )
        )
        or 0
    )
    non_debt_total = (
        await session.scalar(
            select(func.count())
            .select_from(DfaIssue)
            .where(
                DfaIssue.extraction_status == ExtractionStatus.NEEDS_EXTRACTION,
                DfaIssue.document_raw_id.is_not(None),
                DfaIssue.instrument_kind.is_not(None),
                DfaIssue.instrument_kind != InstrumentKind.DEBT,
            )
        )
        or 0
    )
    document_unavailable_total = (
        await session.scalar(
            select(func.count())
            .select_from(DfaIssue)
            .where(
                DfaIssue.extraction_status == ExtractionStatus.NEEDS_EXTRACTION,
                DfaIssue.document_raw_id.is_(None),
                DfaIssue.document_unavailable_reason.is_not(None),
            )
        )
        or 0
    )
    pdf_extraction_run = next(
        (run for run in latest_runs if run.source == MarketSource.PDF_EXTRACTION.value), None
    )
    girbo_run = next((run for run in latest_runs if run.source == MarketSource.GIRBO.value), None)
    ratings_acra_run = next(
        (run for run in latest_runs if run.source == MarketSource.RATINGS_ACRA.value), None
    )
    ratings_raexpert_run = next(
        (run for run in latest_runs if run.source == MarketSource.RATINGS_RAEXPERT.value), None
    )
    issuers_with_financials_total = (
        await session.scalar(select(func.count(distinct(IssuerFinancial.issuer_inn)))) or 0
    )
    issuers_with_ratings_total = (
        await session.scalar(
            select(func.count(distinct(IssuerRating.issuer_inn))).where(
                IssuerRating.is_withdrawn.is_(False)
            )
        )
        or 0
    )
    issuers_with_bank_metrics_total = (
        await session.scalar(select(func.count(distinct(IssuerBankMetrics.issuer_inn)))) or 0
    )
    issuers_with_litigation_total = (
        await session.scalar(select(func.count(distinct(IssuerLitigationSnapshot.issuer_inn)))) or 0
    )

    return MarketOverview(
        key_rate=key_rate,
        curve_date=curve_date,
        curve_points=curve_points,
        latest_runs=latest_runs,
        issues_total=issues_total,
        issuers_total=issuers_total,
        moex_bonds_total=bonds_total,
        live_issues_total=live_issues_total,
        demo_issues_total=demo_issues_total,
        needs_extraction_total=needs_extraction_total,
        needs_review_total=needs_review_total,
        awaiting_document_total=awaiting_document_total,
        parser_gap_total=parser_gap_total,
        non_debt_total=non_debt_total,
        document_unavailable_total=document_unavailable_total,
        pdf_extraction_run=pdf_extraction_run,
        girbo_run=girbo_run,
        ratings_acra_run=ratings_acra_run,
        ratings_raexpert_run=ratings_raexpert_run,
        issuers_with_financials_total=issuers_with_financials_total,
        issuers_with_ratings_total=issuers_with_ratings_total,
        issuers_with_bank_metrics_total=issuers_with_bank_metrics_total,
        issuers_with_litigation_total=issuers_with_litigation_total,
    )
