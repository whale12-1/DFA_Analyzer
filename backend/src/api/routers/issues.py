"""Скринер ЦФА: `GET /api/v1/issues`."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query

from api.deps import SessionDep
from api.schemas.common import utc_now
from api.schemas.issues import IssueListResponse
from domain.types import CouponType, RiskLevel
from services.issues import IssueFilters, IssueQuery, SortField, fetch_issues
from services.presenters import issue_list_item

router = APIRouter(prefix="/issues", tags=["issues"])


@router.get(
    "",
    response_model=IssueListResponse,
    summary="Скринер выпусков ЦФА",
    description=(
        "Возвращает выпуски ЦФА с рассчитанной эффективной доходностью (XIRR до и после НДФЛ) "
        "и премией к доходности облигации того же эмитента на Мосбирже. "
        "Фильтры: ОИС, тип купона, уровень риска, доступность неквалифицированным инвесторам, "
        "поиск по эмитенту/названию. Сортировка — по доходности, премии, сроку или объёму."
    ),
)
async def list_issues(
    session: SessionDep,
    ois_name: Annotated[
        str | None, Query(description="Информационная система (ОИС), например «Атомайз»")
    ] = None,
    coupon_type: Annotated[CouponType | None, Query(description="Тип купона")] = None,
    risk_level: Annotated[RiskLevel | None, Query(description="Уровень риска эмитента")] = None,
    available_to_non_qualified: Annotated[
        bool | None,
        Query(description="true — только доступные неквалифицированным инвесторам"),
    ] = None,
    search: Annotated[str | None, Query(description="Поиск по эмитенту, названию или ИНН")] = None,
    sort_by: Annotated[SortField, Query(description="Поле сортировки")] = "yield_net",
    sort_order: Annotated[Literal["asc", "desc"], Query(description="Направление сортировки")] = (
        "desc"
    ),
    limit: Annotated[int, Query(ge=1, le=200, description="Размер страницы")] = 50,
    offset: Annotated[int, Query(ge=0, description="Смещение")] = 0,
) -> IssueListResponse:
    """Список выпусков по фильтрам."""
    query = IssueQuery(
        filters=IssueFilters(
            ois_name=ois_name,
            coupon_type=coupon_type,
            risk_level=risk_level,
            available_to_non_qualified=available_to_non_qualified,
            search=search,
        ),
        sort_by=sort_by,
        sort_order=sort_order,
        limit=limit,
        offset=offset,
    )
    rows, total = await fetch_issues(session, query)
    return IssueListResponse(
        items=[issue_list_item(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
        generated_at=utc_now(),
    )
