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
from domain.scoring import NEUTRAL_FACTOR_CODES
from domain.types import CouponType, ExtractionStatus, RiskLevel

SortField = Literal[
    "gross_xirr",
    "net_xirr_13",
    "spread_to_ofz_bps",
    "spread_to_moex_bps",
    "placement_date",
    "maturity_date",
    "risk_level",
    "issuer_name",
    "title",
]
SortOrder = Literal["asc", "desc"]
#: Источник данных скринера: всё, только живые ОИС или только демо-seed.
DataScope = Literal["all", "live", "demo"]
#: Жизненный цикл выпуска для скринера (по датам/статусу источника).
Lifecycle = Literal["all", "active", "upcoming", "matured"]

DATA_SCOPES: tuple[DataScope, ...] = ("all", "live", "demo")
LIFECYCLES: tuple[Lifecycle, ...] = ("all", "active", "upcoming", "matured")

SORT_FIELDS: tuple[SortField, ...] = (
    "gross_xirr",
    "net_xirr_13",
    "spread_to_ofz_bps",
    "spread_to_moex_bps",
    "placement_date",
    "maturity_date",
    "risk_level",
    "issuer_name",
    "title",
)
DEFAULT_SORT: SortField = "net_xirr_13"

#: Статусы площадки, означающие погашение/невыход выпуска (для `lifecycle`).
MATURED_STATUSES: tuple[str, ...] = ("burned", "matured", "finished")
#: Статусы, при которых выпуск ещё не завершён (для `lifecycle=active`).
ACTIVE_EXCLUDED_STATUSES: tuple[str, ...] = ("burned", "matured", "failed")
#: Статусы будущих/открытых размещений (для `lifecycle=upcoming`).
UPCOMING_STATUSES: tuple[str, ...] = ("created", "open")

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
    #: Диапазон дат размещения (включительно; ``None`` — без границы).
    placement_from: date | None = None
    placement_to: date | None = None
    #: Диапазон дат погашения (включительно; ``None`` — без границы).
    maturity_from: date | None = None
    maturity_to: date | None = None
    #: Жизненный цикл выпуска; ``None`` — текущее поведение (см. ``only_active``).
    lifecycle: Lifecycle | None = None
    #: Скринер по умолчанию показывает только действующие выпуски: погашенные
    #: (``maturity_date < today``) скрываются, но из БД не удаляются. Применяется
    #: только когда ``lifecycle`` не задан (жизненный цикл имеет приоритет).
    only_active: bool = True
    #: Опорная дата для ``only_active``/``lifecycle`` (по умолчанию — сегодня по Москве).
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

    @property
    def data_gaps(self) -> tuple[str, ...]:
        """Коды пробелов данных строки (пусто — данных достаточно для оценки)."""
        return issue_data_gaps(self.issue, self.metrics, self.issue.issuer)

    @property
    def risk_data_status(self) -> RiskDataStatus:
        """Статус данных о риске: ``assessed`` / ``data_insufficient`` / ..."""
        return risk_data_status(self.issue, self.metrics, self.issue.issuer)


#: Статус данных о риске строки скринера (отличает пробел данных от риска).
#:
#: * ``assessed`` — риск эмитента подтверждён содержательными факторами;
#: * ``data_insufficient`` — эмитент есть, но его факторы — только пробелы данных;
#: * ``unknown`` — выпуск с ИНН есть, а эмитент не оценён (нет ``risk_reasons``);
#: * ``missing_inn`` — у выпуска нет ИНН эмитента;
#: * ``missing_metrics`` — нет материализованной доходности (``gross_xirr``).
RiskDataStatus = Literal[
    "assessed", "data_insufficient", "unknown", "missing_inn", "missing_metrics"
]
RISK_DATA_STATUSES: tuple[RiskDataStatus, ...] = (
    "assessed",
    "data_insufficient",
    "unknown",
    "missing_inn",
    "missing_metrics",
)


def _reason_codes(issuer: Issuer) -> set[str]:
    """Коды факторов риска материализованного эмитента (``risk_reasons``)."""
    codes: set[str] = set()
    for item in issuer.risk_reasons or []:
        if isinstance(item, dict) and item.get("code"):
            codes.add(str(item["code"]))
    return codes


def issue_data_gaps(
    issue: DfaIssue, metrics: IssueMetrics | None, issuer: Issuer | None
) -> tuple[str, ...]:
    """Явные пробелы данных строки скринера (пусто — данных достаточно).

    Отличает отсутствие данных (``missing_inn``, ``missing_metrics``,
    ``unknown``, ``data_insufficient``) от подтверждённого риска эмитента.
    Эмитент считается оценённым, если в его ``risk_reasons`` есть хотя бы один
    содержательный фактор (не только коды из :data:`domain.scoring.NEUTRAL_FACTOR_CODES`).
    """
    gaps: list[str] = []
    if not issue.issuer_inn:
        gaps.append("missing_inn")
    if metrics is None or metrics.gross_xirr is None:
        gaps.append("missing_metrics")
    if issue.issuer_inn:
        if issuer is None:
            gaps.append("unknown")
        else:
            codes = _reason_codes(issuer)
            if not codes or codes <= NEUTRAL_FACTOR_CODES:
                gaps.append("data_insufficient")
    return tuple(gaps)


def risk_data_status(
    issue: DfaIssue, metrics: IssueMetrics | None, issuer: Issuer | None
) -> RiskDataStatus:
    """Главный статус данных о риске (первый по приоритету пробел).

    Приоритет: ``missing_inn`` → ``missing_metrics`` → ``unknown`` →
    ``data_insufficient`` → ``assessed``. Статус не подменяет ``risk_level``:
    он отвечает на вопрос «можно ли верить отсутствию/наличию риска».
    """
    gaps = set(issue_data_gaps(issue, metrics, issuer))
    priority: tuple[RiskDataStatus, ...] = (
        "missing_inn",
        "missing_metrics",
        "unknown",
        "data_insufficient",
    )
    for status in priority:
        if status in gaps:
            return status
    return "assessed"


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
    if filters.placement_from is not None:
        stmt = stmt.where(DfaIssue.placement_date >= filters.placement_from)
    if filters.placement_to is not None:
        stmt = stmt.where(DfaIssue.placement_date <= filters.placement_to)
    if filters.maturity_from is not None:
        stmt = stmt.where(DfaIssue.maturity_date >= filters.maturity_from)
    if filters.maturity_to is not None:
        stmt = stmt.where(DfaIssue.maturity_date <= filters.maturity_to)
    today = filters.today or moscow_today()
    if filters.lifecycle is None:
        if filters.only_active:
            # Выпуск без даты погашения не считается погашенным: дата могла не
            # извлечься из PDF, и скрывать его из скринера нельзя.
            stmt = stmt.where(
                or_(DfaIssue.maturity_date.is_(None), DfaIssue.maturity_date >= today)
            )
    elif filters.lifecycle == "upcoming":
        # Будущие и открытые размещения: статус источника или дата начала в будущем.
        stmt = stmt.where(
            or_(
                DfaIssue.status.in_(UPCOMING_STATUSES),
                DfaIssue.placement_date > today,
            )
        )
    elif filters.lifecycle == "active":
        # Действующие не погашенные выпуски: дата погашения не в прошлом и статус
        # не говорит о погашении/срыве размещения (NULL — источник не сообщил).
        stmt = stmt.where(
            or_(DfaIssue.maturity_date.is_(None), DfaIssue.maturity_date >= today),
            or_(
                DfaIssue.status.is_(None),
                DfaIssue.status.notin_(ACTIVE_EXCLUDED_STATUSES),
            ),
        )
    elif filters.lifecycle == "matured":
        # Погашенные: дата погашения в прошлом или статус источника об этом.
        stmt = stmt.where(
            or_(
                DfaIssue.maturity_date < today,
                DfaIssue.status.in_(MATURED_STATUSES),
            )
        )
    if filters.search:
        raw = filters.search.strip()
        escaped = raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped.lower()}%"
        inn_pattern = f"%{escaped}%"
        stmt = stmt.where(
            or_(
                func.lower(Issuer.name).like(pattern, escape="\\"),
                func.lower(Issuer.short_name).like(pattern, escape="\\"),
                func.lower(DfaIssue.issuer_name).like(pattern, escape="\\"),
                func.lower(DfaIssue.title).like(pattern, escape="\\"),
                func.lower(DfaIssue.external_id).like(pattern, escape="\\"),
                Issuer.inn.like(inn_pattern, escape="\\"),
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
    if sort_by == "placement_date":
        return DfaIssue.placement_date
    if sort_by == "maturity_date":
        return DfaIssue.maturity_date
    if sort_by == "issuer_name":
        return func.lower(func.coalesce(Issuer.short_name, Issuer.name, DfaIssue.issuer_name))
    if sort_by == "title":
        return func.lower(func.coalesce(DfaIssue.external_id, DfaIssue.title))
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
        (
            await session.scalars(
                select(DfaIssue.ois_name)
                .where(DfaIssue.is_demo.is_(False))
                .distinct()
                .order_by(DfaIssue.ois_name)
            )
        )
        .unique()
        .all()
    )
    issuers = (
        await session.execute(
            select(Issuer.inn, Issuer.name, Issuer.risk_level).order_by(Issuer.name)
        )
    ).all()
    return ois_names, [(row[0], row[1], RiskLevel(row[2])) for row in issuers]
