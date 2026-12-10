"""Справочники и рыночная сводка: `/api/v1/meta/*`."""

from __future__ import annotations

from fastapi import APIRouter

from api.deps import SessionDep
from api.schemas.common import percent_to_str, utc_now
from api.schemas.issues import IssueFiltersResponse, IssuerOption
from api.schemas.market import KeyRateSchema, MarketMetaResponse, SyncRunSchema
from domain.types import CouponType, RiskLevel
from services.issues import fetch_filter_options
from services.market import fetch_market_overview

router = APIRouter(prefix="/meta", tags=["meta"])


@router.get(
    "/filters",
    response_model=IssueFiltersResponse,
    summary="Справочники фильтров скринера",
    description="Список ОИС, поддерживаемых типов купона, уровней риска и эмитентов.",
)
async def get_filters(session: SessionDep) -> IssueFiltersResponse:
    """Значения для выпадающих списков на фронтенде."""
    ois_names, issuers = await fetch_filter_options(session)
    return IssueFiltersResponse(
        ois_names=ois_names,
        coupon_types=list(CouponType),
        risk_levels=list(RiskLevel),
        issuers=[
            IssuerOption(inn=inn, name=name, risk_level=risk_level)
            for inn, name, risk_level in issuers
        ],
    )


@router.get(
    "/market",
    response_model=MarketMetaResponse,
    summary="Рыночная сводка (шапка UI)",
    description=(
        "Актуальная ключевая ставка ЦБ РФ, дата и число точек кривой ОФЗ, статусы "
        "последних синхронизаций по источникам (cbr / moex / metrics) и объёмы базы."
    ),
)
async def get_market_meta(session: SessionDep) -> MarketMetaResponse:
    """Состояние рыночных данных для шапки скринера и карточки эмитента."""
    overview = await fetch_market_overview(session)
    key_rate = overview.key_rate
    return MarketMetaResponse(
        key_rate=(
            KeyRateSchema(
                value_percent=percent_to_str(key_rate.rate) or "0.0000",
                effective_date=key_rate.effective_date,
                fetched_at=key_rate.fetched_at,
            )
            if key_rate is not None
            else None
        ),
        ofz_curve_date=overview.curve_date,
        ofz_curve_points=overview.curve_points,
        latest_syncs=[
            SyncRunSchema(
                source=run.source,
                status=run.status,
                started_at=run.started_at,
                finished_at=run.finished_at,
                records_processed=run.records_processed,
                error_message=run.error_message,
            )
            for run in overview.latest_runs
        ],
        issues_total=overview.issues_total,
        issuers_total=overview.issuers_total,
        moex_bonds_total=overview.moex_bonds_total,
        live_issues_count=overview.live_issues_total,
        demo_issues_count=overview.demo_issues_total,
        needs_extraction_count=overview.needs_extraction_total,
        needs_review_count=overview.needs_review_total,
        last_pdf_extraction=(
            SyncRunSchema(
                source=overview.pdf_extraction_run.source,
                status=overview.pdf_extraction_run.status,
                started_at=overview.pdf_extraction_run.started_at,
                finished_at=overview.pdf_extraction_run.finished_at,
                records_processed=overview.pdf_extraction_run.records_processed,
                error_message=overview.pdf_extraction_run.error_message,
            )
            if overview.pdf_extraction_run is not None
            else None
        ),
        generated_at=utc_now(),
    )
