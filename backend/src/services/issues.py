"""Запросы по выпускам ЦФА: фильтрация, серверная сортировка и пагинация.

Все метрики (XIRR, спреды, срок) уже материализованы в ``issue_metrics``, поэтому
сортировка и пагинация выполняются в SQL, а не в памяти процесса. `NULLS LAST`
обязателен: выпуск без бенчмарка не должен «всплывать» в топ по спреду.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from sqlalchemy import Select, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, raiseload, selectinload

from core.time import moscow_today
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.metrics import IssueMetrics
from domain.types import CouponType, ExtractionStatus, RiskLevel

SortField = Literal[
    "gross_xirr",
    "net_xirr_13",
    "spread_to_ofz_bps",
    "spread_to_moex_bps",
    "maturity_date",
    "risk_level",
]
SortOrder = Literal["asc", "desc"]
#: Источник данных скринера: всё, только живые ОИС или только демо-seed.
DataScope = Literal["all", "live", "demo"]

DATA_SCOPES: tuple[DataScope, ...] = ("all", "live", "demo")

SORT_FIELDS: tuple[SortField, ...] = (
    "gross_xirr",
    "net_xirr_13",
    "spread_to_ofz_bps",
    "spread_to_moex_bps",
    "maturity_date",
    "risk_level",
)
DEFAULT_SORT: SortField = "net_xirr_13"

#: Числовой вес уровня риска для SQL-сортировки (low < medium < high).
#: У выпуска без связанного эмитента риск неизвестен → NULL (уходит в конец).
RISK_SEVERITY = case(
    (Issuer.risk_level == RiskLevel.LOW, 1),
    (Issuer.risk_level == RiskLevel.MEDIUM, 2),
    (Issuer.risk_level == RiskLevel.HIGH, 3),
    else_=None,
)


@dataclass(frozen=True, slots=True)
class IssueFilters:
    """Набор фильтров скринера."""

    ois_name: str | None = None
    coupon_type: CouponType | None = None
    risk_level: RiskLevel | None = None
    available_to_non_qualified: bool | None = None
    search: str | None = None
    data_scope: DataScope = "all"
    extraction_status: ExtractionStatus | None = None
    #: Скринер по умолчанию показывает только действующие выпуски: погашенные
    #: (``maturity_date < today``) скрываются, но из БД не удаляются.
    only_active: bool = True
    #: Опорная дата для ``only_active`` (по умолчанию — сегодня по Москве).
    today: date | None = None


@dataclass(frozen=True, slots=True)
class IssueQuery:
    """Параметры запроса скринера (фильтры + сортировка + страница)."""

    filters: IssueFilters = field(default_factory=IssueFilters)
    sort_by: SortField = DEFAULT_SORT
    sort_order: SortOrder = "desc"
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class IssueRow:
    """Строка результата: выпуск + его материализованные метрики."""

    issue: DfaIssue
    metrics: IssueMetrics | None


async def fetch_issue_card(session: AsyncSession, issue_id: int) -> IssueRow | None:
    """Полная карточка выпуска: сам выпуск (с графиком и эмитентом) + метрики."""
    statement = (
        select(DfaIssue, IssueMetrics)
        .outerjoin(IssueMetrics, IssueMetrics.issue_id == DfaIssue.id)
        .where(DfaIssue.id == issue_id)
        .options(
            selectinload(DfaIssue.cashflows),
            joinedload(DfaIssue.issuer).options(
                selectinload(Issuer.moex_bonds),
                selectinload(Issuer.ratings),
                raiseload(Issuer.issues),
                raiseload(Issuer.financials),
            ),
        )
        # Карточка всегда отражает БД, даже если объект уже в identity map сессии.
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(statement)).unique().first()
    if row is None:
        return None
    issue, metrics = row
    return IssueRow(issue=issue, metrics=metrics)


#: `Select` может выбирать одну сущность, кортеж сущностей или count —
#: параметризуем вариативно, чтобы фильтры не теряли исходный тип выборки.
def _apply_filters[*SelectTs](stmt: Select[*SelectTs], filters: IssueFilters) -> Select[*SelectTs]:
    """Применить фильтры скринера к запросу (условия не меняют тип выборки)."""
    if filters.data_scope == "live":
        stmt = stmt.where(DfaIssue.is_demo.is_(False))
    elif filters.data_scope == "demo":
        stmt = stmt.where(DfaIssue.is_demo.is_(True))
    if filters.extraction_status is not None:
        stmt = stmt.where(DfaIssue.extraction_status == filters.extraction_status)
    if filters.ois_name:
        stmt = stmt.where(DfaIssue.ois_name == filters.ois_name)
    if filters.coupon_type is not None:
        stmt = stmt.where(DfaIssue.coupon_type == filters.coupon_type)
    if filters.risk_level is not None:
        stmt = stmt.where(Issuer.risk_level == filters.risk_level)
    if filters.available_to_non_qualified is not None:
        stmt = stmt.where(DfaIssue.is_qualified_only.is_(not filters.available_to_non_qualified))
    if filters.only_active:
        today = filters.today or moscow_today()
        # Выпуск без даты погашения не считается погашенным: дата могла не
        # извлечься из PDF, и скрывать его из скринера нельзя.
        stmt = stmt.where(or_(DfaIssue.maturity_date.is_(None), DfaIssue.maturity_date >= today))
    if filters.search:
        pattern = f"%{filters.search.strip().lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(Issuer.name).like(pattern),
                func.lower(Issuer.short_name).like(pattern),
                func.lower(DfaIssue.issuer_name).like(pattern),
                func.lower(DfaIssue.title).like(pattern),
                func.lower(DfaIssue.external_id).like(pattern),
                Issuer.inn.like(f"%{filters.search.strip()}%"),
            )
        )
    return stmt


def sort_expression(sort_by: SortField) -> Any:
    """SQL-выражение для поля сортировки скринера."""
    if sort_by == "gross_xirr":
        return IssueMetrics.gross_xirr
    if sort_by == "net_xirr_13":
        return IssueMetrics.net_xirr_13
    if sort_by == "spread_to_ofz_bps":
        return IssueMetrics.spread_to_ofz_bps
    if sort_by == "spread_to_moex_bps":
        return IssueMetrics.spread_to_moex_bps
    if sort_by == "maturity_date":
        return DfaIssue.maturity_date
    return RISK_SEVERITY


def _order_by(sort_by: SortField, sort_order: SortOrder) -> tuple[Any, ...]:
    """ORDER BY с ``NULLS LAST`` и стабильным tie-breaker по id."""
    column = sort_expression(sort_by)
    primary = column.desc() if sort_order == "desc" else column.asc()
    return (primary.nulls_last(), DfaIssue.id.asc())


async def fetch_issues(session: AsyncSession, query: IssueQuery) -> tuple[list[IssueRow], int]:
    """Получить страницу выпусков и общее количество по фильтру.

    Сортировка и пагинация выполняются БД (LEFT JOIN ``issue_metrics``):
    выпуски без материализованных метрик остаются в выдаче и уходят в конец
    при сортировке по метрикам (``NULLS LAST``).
    """
    base = (
        select(DfaIssue, IssueMetrics)
        .outerjoin(Issuer, Issuer.inn == DfaIssue.issuer_inn)
        .outerjoin(IssueMetrics, IssueMetrics.issue_id == DfaIssue.id)
        .options(
            selectinload(DfaIssue.cashflows),
            joinedload(DfaIssue.issuer).options(
                selectinload(Issuer.moex_bonds),
                selectinload(Issuer.ratings),
                raiseload(Issuer.issues),
                raiseload(Issuer.financials),
            ),
        )
    )
    statement = (
        _apply_filters(base, query.filters)
        .order_by(*_order_by(query.sort_by, query.sort_order))
        .limit(query.limit)
        .offset(query.offset)
    )

    count_statement: Select[Any] = _apply_filters(
        select(func.count())
        .select_from(DfaIssue)
        .outerjoin(Issuer, Issuer.inn == DfaIssue.issuer_inn)
        .outerjoin(IssueMetrics, IssueMetrics.issue_id == DfaIssue.id),
        query.filters,
    )

    total = int(await session.scalar(count_statement) or 0)
    result = await session.execute(statement)
    rows = [IssueRow(issue=issue, metrics=metrics) for issue, metrics in result.unique().all()]
    return rows, total


async def fetch_filter_options(
    session: AsyncSession,
) -> tuple[list[str], list[tuple[str, str, RiskLevel]]]:
    """Справочники для панели фильтров: список ОИС и эмитентов."""
    ois_names = list(
        (await session.scalars(select(DfaIssue.ois_name).distinct().order_by(DfaIssue.ois_name)))
        .unique()
        .all()
    )
    issuers = (
        await session.execute(
            select(Issuer.inn, Issuer.name, Issuer.risk_level).order_by(Issuer.name)
        )
    ).all()
    return ois_names, [(row[0], row[1], RiskLevel(row[2])) for row in issuers]
