"""Справочники для фильтров: `GET /api/v1/meta/filters`."""

from __future__ import annotations

from fastapi import APIRouter

from api.deps import SessionDep
from api.schemas.issues import IssueFiltersResponse, IssuerOption
from domain.types import CouponType, RiskLevel
from services.issues import fetch_filter_options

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
