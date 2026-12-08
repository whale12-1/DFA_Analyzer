"""Запросы по выпускам ЦФА: фильтрация, сортировка, расчёт метрик."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, noload, selectinload

from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from domain.money import ZERO
from domain.types import CouponType, RiskLevel
from services.metrics import IssueMetrics, safe_compute_metrics

SortField = Literal[
    "yield_net",
    "yield_gross",
    "premium_bps",
    "maturity_date",
    "issue_volume",
    "issuer_name",
    "coupon_rate",
]
SortOrder = Literal["asc", "desc"]

SORT_FIELDS: tuple[SortField, ...] = (
    "yield_net",
    "yield_gross",
    "premium_bps",
    "maturity_date",
    "issue_volume",
    "issuer_name",
    "coupon_rate",
)


@dataclass(frozen=True, slots=True)
class IssueFilters:
    """Набор фильтров скринера."""

    ois_name: str | None = None
    coupon_type: CouponType | None = None
    risk_level: RiskLevel | None = None
    available_to_non_qualified: bool | None = None
    search: str | None = None


@dataclass(frozen=True, slots=True)
class IssueQuery:
    """Параметры запроса скринера (фильтры + сортировка + страница)."""

    filters: IssueFilters = field(default_factory=IssueFilters)
    sort_by: SortField = "yield_net"
    sort_order: SortOrder = "desc"
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class IssueRow:
    """Строка результата: выпуск + рассчитанная аналитика."""

    issue: DfaIssue
    metrics: IssueMetrics


def _apply_filters(stmt: Select[Any], filters: IssueFilters) -> Select[Any]:
    if filters.ois_name:
        stmt = stmt.where(DfaIssue.ois_name == filters.ois_name)
    if filters.coupon_type is not None:
        stmt = stmt.where(DfaIssue.coupon_type == filters.coupon_type)
    if filters.risk_level is not None:
        stmt = stmt.where(Issuer.risk_level == filters.risk_level)
    if filters.available_to_non_qualified is not None:
        stmt = stmt.where(DfaIssue.is_qualified_only.is_(not filters.available_to_non_qualified))
    if filters.search:
        pattern = f"%{filters.search.strip().lower()}%"
        stmt = stmt.where(
            or_(
                func.lower(Issuer.name).like(pattern),
                func.lower(Issuer.short_name).like(pattern),
                func.lower(DfaIssue.title).like(pattern),
                func.lower(DfaIssue.external_id).like(pattern),
                Issuer.inn.like(f"%{filters.search.strip()}%"),
            )
        )
    return stmt


def _sort_key(row: IssueRow, sort_by: SortField) -> tuple[Decimal, int]:
    summary = row.metrics.summary
    if sort_by == "yield_gross":
        return (summary.yield_gross_percent, 0)
    if sort_by == "premium_bps":
        spread = row.metrics.spread_bps
        return (spread if spread is not None else Decimal("-100000"), 0)
    if sort_by == "maturity_date":
        return (Decimal(row.issue.maturity_date.toordinal()), 0)
    if sort_by == "issue_volume":
        return (Decimal(row.issue.issue_volume), 0)
    if sort_by == "coupon_rate":
        return (row.issue.coupon_rate if row.issue.coupon_rate is not None else ZERO, 0)
    if sort_by == "issuer_name":
        return (Decimal(0), 0)
    return (summary.yield_net_percent, 0)


async def fetch_issues(session: AsyncSession, query: IssueQuery) -> tuple[list[IssueRow], int]:
    """Получить страницу выпусков и общее количество по фильтру.

    Особенность walking skeleton: доходность и премия считаются в домене, поэтому
    сортировка по ним выполняется в памяти на ограниченном наборе (см.
    `docs/architecture.md`, раздел «Известные ограничения»). Материализация
    метрик в таблицу появится на этапе 3.
    """
    stmt = (
        select(DfaIssue)
        .join(Issuer, Issuer.inn == DfaIssue.issuer_inn)
        .options(
            selectinload(DfaIssue.cashflows),
            joinedload(DfaIssue.issuer).options(
                selectinload(Issuer.moex_bonds),
                noload(Issuer.issues),
                noload(Issuer.financials),
            ),
        )
    )
    stmt = _apply_filters(stmt, query.filters)

    count_stmt = (
        select(func.count()).select_from(DfaIssue).join(Issuer, Issuer.inn == DfaIssue.issuer_inn)
    )
    count_stmt = _apply_filters(count_stmt, query.filters)

    total = await session.scalar(count_stmt) or 0
    issues = list((await session.scalars(stmt.limit(1000))).unique().all())

    rows = []
    for issue in issues:
        metrics = safe_compute_metrics(issue, issue.issuer.moex_bonds)
        if metrics is None:
            continue
        rows.append(IssueRow(issue=issue, metrics=metrics))

    if query.sort_by == "issuer_name":
        rows.sort(
            key=lambda row: row.issue.issuer.name.lower(),
            reverse=query.sort_order == "desc",
        )
    else:
        rows.sort(key=lambda row: _sort_key(row, query.sort_by), reverse=query.sort_order == "desc")

    return rows[query.offset : query.offset + query.limit], total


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
