"""Объединённая лента радара скорых размещений ЦФА (этап 6.1).

Выдача собирается из двух источников **без дублей**:

1. подтверждённые открытые/будущие выпуски из `dfa_issues` (каталоги ОИС);
   к карточке прикрепляются ссылки на ранние анонсы, если они сматчились;
2. ранние неподтверждённые анонсы из `placement_announcements`
   (``open_book`` / ``scheduled`` / ``early_announcement``); анонсы со стадией
   ``confirmed_by_ois`` в ленту не попадают — они уже представлены выпуском.

Обогащение берётся из нашей БД: рейтинг (АКРА / Эксперт РА), уровень и вес
риска, медианный G-spread облигаций Мосбиржи и наличие кэша ИИ-аудита.
Никаких расчётов доходности здесь нет — только чтение и сортировка.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, raiseload, selectinload

from core.config import Settings
from core.time import MOSCOW_TZ, moscow_date_to_utc_midnight, now_utc
from db.models.announcement import PlacementAnnouncement
from db.models.audit import IssuerAudit
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.metrics import IssueMetrics
from db.models.sync import SyncRun
from domain.ratings import best_active_rating
from domain.types import (
    AnnouncementCouponKind,
    AnnouncementSourceKind,
    AnnouncementStage,
    RiskLevel,
)
from domain.upcoming import OIS_SLUG_TO_NAME, reason_score, time_left, web_source_name
from services.risks import rating_snapshot

#: Фильтр стадии радара в API.
UpcomingStageFilter = Literal["all", "open_book", "scheduled", "early_announcement"]
#: Фильтр типа источника: ``ois`` — подтверждённые выпуски каталогов ОИС.
UpcomingSourceFilter = Literal["all", "ois", "telegram", "rss", "web"]
#: Статусы площадок, означающие открытый сбор заявок.
OIS_OPEN_STATUSES: tuple[str, ...] = ("open",)
#: Статусы площадок, означающие зарегистрированное будущее размещение.
OIS_SCHEDULED_STATUSES: tuple[str, ...] = ("created",)
#: Стадии, которые попадают в объединённую ленту анонсов.
FEED_STAGES: tuple[AnnouncementStage, ...] = (
    AnnouncementStage.OPEN_BOOK,
    AnnouncementStage.SCHEDULED,
    AnnouncementStage.EARLY_ANNOUNCEMENT,
)


@dataclass(frozen=True, slots=True)
class UpcomingFilters:
    """Фильтры ленты радара."""

    stage: UpcomingStageFilter = "all"
    source_kind: UpcomingSourceFilter = "all"
    ois: str | None = None
    only_non_qual: bool = False
    search: str | None = None
    limit: int = 50
    offset: int = 0


@dataclass(frozen=True, slots=True)
class UpcomingIssuerInfo:
    """Данные эмитента из нашей БД (для обогащения карточки радара)."""

    issuer_id: int | None = None
    issuer_inn: str | None = None
    issuer_name: str | None = None
    credit_rating: str | None = None
    risk_level: RiskLevel | None = None
    risk_score: int | None = None
    moex_bond_gspread_bps: Decimal | None = None
    has_cached_audit: bool = False


@dataclass(frozen=True, slots=True)
class AnnouncementLink:
    """Ссылка на ранний анонс, прикреплённая к выпуску ОИС."""

    source_kind: str
    source_name: str
    source_url: str | None
    published_at: datetime | None
    stage: AnnouncementStage


@dataclass(frozen=True, slots=True)
class UpcomingItem:
    """Карточка объединённой ленты (выпуск ОИС или ранний анонс)."""

    stage: AnnouncementStage
    source_kind: str
    source_name: str
    source_url: str | None
    title: str
    issuer: UpcomingIssuerInfo
    ois_slug: str | None
    ois_name: str | None
    issue_id: int | None
    announcement_id: int | None
    external_id: str | None
    coupon_kind: AnnouncementCouponKind | None
    rate_text: str | None
    expected_rate_pct: Decimal | None
    coupon_rate: Decimal | None
    volume_rub: Decimal | None
    qualified_only: bool | None
    book_start_at: datetime | None
    book_end_at: datetime | None
    maturity_date: date | None
    term_days: int | None
    published_at: datetime | None
    match_confidence: Decimal | None
    days_left: int | None
    hours_left: int | None
    announcement_links: tuple[AnnouncementLink, ...] = ()


@dataclass(frozen=True, slots=True)
class UpcomingCounts:
    """Счётчики по фильтрованной выборке (до пагинации)."""

    total: int
    open_book: int
    scheduled: int
    early_announcement: int


@dataclass(frozen=True, slots=True)
class UpcomingSourceStatus:
    """Свежесть и доступность одного источника радара."""

    source_kind: str
    source_name: str
    status: str
    last_run_at: datetime | None
    records_processed: int
    error_message: str | None


@dataclass(frozen=True, slots=True)
class UpcomingFeed:
    """Готовая страница ленты + счётчики + статус источников."""

    items: list[UpcomingItem]
    counts: UpcomingCounts
    sources_status: list[UpcomingSourceStatus]
    generated_at: datetime


def _issuer_info(
    issuer: Issuer | None, *, has_cached_audit: bool, fallback_name: str | None = None
) -> UpcomingIssuerInfo:
    """Данные эмитента для карточки радара (``None`` — эмитент не сматчен)."""
    if issuer is None:
        return UpcomingIssuerInfo(issuer_name=fallback_name)
    rating = best_active_rating([rating_snapshot(item) for item in issuer.ratings])
    return UpcomingIssuerInfo(
        issuer_id=issuer.id,
        issuer_inn=issuer.inn,
        issuer_name=issuer.short_name or issuer.name,
        credit_rating=rating.rating if rating is not None else issuer.credit_rating,
        risk_level=issuer.risk_level,
        risk_score=reason_score(issuer.risk_reasons),
        moex_bond_gspread_bps=issuer.moex_bond_gspread_bps,
        has_cached_audit=has_cached_audit,
    )


def _book_start(issue: DfaIssue) -> datetime | None:
    """Начало сбора заявок выпуска ОИС: дата размещения по Москве → UTC."""
    if issue.placement_date is None:
        return None
    return moscow_date_to_utc_midnight(issue.placement_date)


def _ois_stage(issue: DfaIssue, *, today: date) -> AnnouncementStage:
    """Стадия выпуска ОИС: открытый сбор, запланированное размещение или прошлое."""
    if issue.status in OIS_OPEN_STATUSES:
        return AnnouncementStage.OPEN_BOOK
    if issue.placement_date is not None and issue.placement_date > today:
        return AnnouncementStage.SCHEDULED
    if issue.status in OIS_SCHEDULED_STATUSES:
        return AnnouncementStage.SCHEDULED
    return AnnouncementStage.EXPIRED


def _slug_by_ois_name(ois_name: str) -> str | None:
    """Слаг площадки по имени ОИС (обратный маппинг `OIS_SLUG_TO_NAME`)."""
    for slug, name in OIS_SLUG_TO_NAME.items():
        if name == ois_name:
            return slug
    return None


async def _audit_issuer_ids(session: AsyncSession, issuer_ids: set[int]) -> set[int]:
    """Эмитенты, у которых есть сохранённый ИИ-аудит (`issuer_audits`)."""
    if not issuer_ids:
        return set()
    rows = await session.scalars(
        select(IssuerAudit.issuer_id).where(IssuerAudit.issuer_id.in_(issuer_ids)).distinct()
    )
    return set(rows)


async def _load_announcement_links(
    session: AsyncSession, issue_ids: set[int]
) -> dict[int, tuple[AnnouncementLink, ...]]:
    """Ранние анонсы, сматченные с выпусками ОИС (прикрепляются к карточке)."""
    if not issue_ids:
        return {}
    rows = await session.scalars(
        select(PlacementAnnouncement)
        .where(PlacementAnnouncement.matched_issue_id.in_(issue_ids))
        .order_by(PlacementAnnouncement.published_at.desc().nulls_last())
    )
    links: dict[int, list[AnnouncementLink]] = {}
    for row in rows:
        if row.matched_issue_id is None:
            continue
        links.setdefault(row.matched_issue_id, []).append(
            AnnouncementLink(
                source_kind=row.source_kind.value,
                source_name=row.source_name,
                source_url=row.source_url,
                published_at=row.published_at,
                stage=row.stage,
            )
        )
    return {key: tuple(value) for key, value in links.items()}


async def _load_ois_items(
    session: AsyncSession, *, now: datetime, today: date
) -> list[UpcomingItem]:
    """Подтверждённые открытые/будущие выпуски ОИС с обогащением из БД."""
    statement = (
        select(DfaIssue, IssueMetrics)
        .outerjoin(IssueMetrics, IssueMetrics.issue_id == DfaIssue.id)
        .outerjoin(Issuer, Issuer.inn == DfaIssue.issuer_inn)
        .where(
            or_(
                DfaIssue.status.in_((*OIS_OPEN_STATUSES, *OIS_SCHEDULED_STATUSES)),
                DfaIssue.placement_date > today,
            ),
            or_(
                DfaIssue.subscription_end_date.is_(None),
                DfaIssue.subscription_end_date >= now,
            ),
            or_(DfaIssue.maturity_date.is_(None), DfaIssue.maturity_date >= today),
        )
        .options(
            joinedload(DfaIssue.issuer).options(
                selectinload(Issuer.ratings),
                raiseload(Issuer.issues),
                raiseload(Issuer.financials),
                raiseload(Issuer.moex_bonds),
            ),
            raiseload(DfaIssue.cashflows),
        )
        .order_by(DfaIssue.placement_date.asc().nulls_last(), DfaIssue.id.asc())
    )
    rows = (await session.execute(statement)).unique().all()
    links = await _load_announcement_links(session, {issue.id for issue, _ in rows})
    audit_ids = await _audit_issuer_ids(
        session, {issue.issuer.id for issue, _ in rows if issue.issuer is not None}
    )

    items: list[UpcomingItem] = []
    for issue, _metrics in rows:
        stage = _ois_stage(issue, today=today)
        if stage is AnnouncementStage.EXPIRED:
            continue
        book_start = _book_start(issue)
        # Остаток времени: у открытого сбора — до дедлайна (если площадка его
        # сообщила), у запланированного — до даты начала. Нет срока — нет и остатка.
        anchor = book_start if stage is AnnouncementStage.SCHEDULED else issue.subscription_end_date
        days_left, hours_left = time_left(anchor, now=now)
        items.append(
            UpcomingItem(
                stage=stage,
                source_kind="ois",
                source_name=issue.ois_name,
                source_url=issue.source_url,
                title=issue.title,
                issuer=_issuer_info(
                    issue.issuer,
                    has_cached_audit=issue.issuer is not None and issue.issuer.id in audit_ids,
                    fallback_name=issue.issuer_name,
                ),
                ois_slug=_slug_by_ois_name(issue.ois_name),
                ois_name=issue.ois_name,
                issue_id=issue.id,
                announcement_id=None,
                external_id=issue.external_id,
                coupon_kind=None,
                rate_text=None,
                expected_rate_pct=None,
                coupon_rate=issue.coupon_rate,
                volume_rub=issue.issue_volume,
                qualified_only=issue.is_qualified_only,
                book_start_at=book_start,
                book_end_at=issue.subscription_end_date,
                maturity_date=issue.maturity_date,
                term_days=None,
                published_at=None,
                match_confidence=None,
                days_left=days_left,
                hours_left=hours_left,
                announcement_links=links.get(issue.id, ()),
            )
        )
    return items


async def _load_announcement_items(session: AsyncSession, *, now: datetime) -> list[UpcomingItem]:
    """Ранние неподтверждённые анонсы (без дублей с выпусками ОИС)."""
    rows = list(
        await session.scalars(
            select(PlacementAnnouncement)
            .where(PlacementAnnouncement.stage.in_(FEED_STAGES))
            .order_by(PlacementAnnouncement.published_at.desc().nulls_last())
        )
    )
    issuer_ids = {row.matched_issuer_id for row in rows if row.matched_issuer_id is not None}
    issuers: dict[int, Issuer] = {}
    if issuer_ids:
        loaded = await session.scalars(
            select(Issuer)
            .where(Issuer.id.in_(issuer_ids))
            .options(
                selectinload(Issuer.ratings),
                raiseload(Issuer.issues),
                raiseload(Issuer.financials),
                raiseload(Issuer.moex_bonds),
            )
        )
        issuers = {issuer.id: issuer for issuer in loaded}
    audit_ids = await _audit_issuer_ids(session, set(issuers))

    items: list[UpcomingItem] = []
    for row in rows:
        if (
            row.stage is AnnouncementStage.OPEN_BOOK
            and row.book_end_at is not None
            and row.book_end_at <= now
        ):
            continue
        anchor = row.book_start_at if row.stage is AnnouncementStage.SCHEDULED else row.book_end_at
        days_left, hours_left = time_left(anchor, now=now)
        issuer = issuers.get(row.matched_issuer_id) if row.matched_issuer_id else None
        items.append(
            UpcomingItem(
                stage=row.stage,
                source_kind=row.source_kind.value,
                source_name=row.source_name,
                source_url=row.source_url,
                title=row.title or row.issuer_name_raw or "Анонс размещения ЦФА",
                issuer=_issuer_info(
                    issuer,
                    has_cached_audit=issuer is not None and issuer.id in audit_ids,
                    fallback_name=row.issuer_name_raw,
                ),
                ois_slug=row.ois_slug,
                ois_name=OIS_SLUG_TO_NAME.get(row.ois_slug) if row.ois_slug else None,
                issue_id=row.matched_issue_id,
                announcement_id=row.id,
                external_id=row.external_id,
                coupon_kind=row.coupon_kind,
                rate_text=row.rate_text,
                expected_rate_pct=row.expected_rate_pct,
                coupon_rate=row.expected_rate_pct,
                volume_rub=row.volume_rub,
                qualified_only=row.qualified_only,
                book_start_at=row.book_start_at,
                book_end_at=row.book_end_at,
                maturity_date=row.maturity_date,
                term_days=row.term_days,
                published_at=row.published_at,
                match_confidence=row.match_confidence,
                days_left=days_left,
                hours_left=hours_left,
            )
        )
    return items


def _matches(item: UpcomingItem, filters: UpcomingFilters) -> bool:
    """Подходит ли карточка под фильтры ленты."""
    if filters.stage != "all" and item.stage.value != filters.stage:
        return False
    if filters.source_kind != "all" and item.source_kind != filters.source_kind:
        return False
    if filters.ois:
        needle = filters.ois.strip().casefold()
        candidates = {(item.ois_slug or "").casefold(), (item.ois_name or "").casefold()}
        if needle not in candidates:
            return False
    if filters.only_non_qual and item.qualified_only is not False:
        return False
    if filters.search:
        needle = filters.search.strip().casefold()
        haystack = " ".join(
            part
            for part in (
                item.title,
                item.issuer.issuer_name,
                item.issuer.issuer_inn,
                item.rate_text,
                item.source_name,
            )
            if part
        ).casefold()
        if needle not in haystack:
            return False
    return True


def _sort_key(item: UpcomingItem) -> tuple[int, float]:
    """Ключ сортировки: открытый сбор → запланированные → ранние анонсы."""
    if item.stage is AnnouncementStage.OPEN_BOOK:
        anchor = item.book_end_at or item.book_start_at
        return (0, anchor.timestamp() if anchor is not None else float("inf"))
    if item.stage is AnnouncementStage.SCHEDULED:
        anchor = item.book_start_at or item.book_end_at
        return (1, anchor.timestamp() if anchor is not None else float("inf"))
    published = item.published_at
    return (2, -published.timestamp() if published is not None else float("inf"))


def _counts(items: list[UpcomingItem]) -> UpcomingCounts:
    """Счётчики стадий по фильтрованной выборке (до пагинации)."""
    return UpcomingCounts(
        total=len(items),
        open_book=sum(1 for item in items if item.stage is AnnouncementStage.OPEN_BOOK),
        scheduled=sum(1 for item in items if item.stage is AnnouncementStage.SCHEDULED),
        early_announcement=sum(
            1 for item in items if item.stage is AnnouncementStage.EARLY_ANNOUNCEMENT
        ),
    )


def _source_label(source_kind: str, locator: str) -> str:
    """Идентификатор источника (`tg:cfa_rf` / `rss:cbr.ru/RssNews`) — как в `sync_runs`."""
    if source_kind == AnnouncementSourceKind.TELEGRAM.value:
        return f"tg:{locator.strip().lstrip('@')}"
    if source_kind == AnnouncementSourceKind.WEB.value:
        return web_source_name(locator)
    parts = urlsplit(locator)
    host = (parts.hostname or locator).casefold()
    host = host[4:] if host.startswith("www.") else host
    segments = parts.path.strip("/")
    segment = segments.rsplit("/", 1)[-1] if segments else ""
    path = segment.rsplit(".", 1)[0] if "." in segment else segment
    base = f"rss:{host}"
    return f"{base}/{path}"[:64] if path else base


async def _sources_status(session: AsyncSession, settings: Settings) -> list[UpcomingSourceStatus]:
    """Свежесть и статус каждого сконфигурированного источника радара."""
    configured = settings.upcoming_sources
    labels = [_source_label(kind, locator) for kind, locator in configured]
    latest: dict[str, SyncRun] = {}
    if labels:
        rows = await session.scalars(
            select(SyncRun).where(SyncRun.source.in_(labels)).order_by(SyncRun.started_at.desc())
        )
        for row in rows:
            latest.setdefault(row.source, row)
    statuses: list[UpcomingSourceStatus] = []
    for source_kind, locator in configured:
        label = _source_label(source_kind, locator)
        run = latest.get(label)
        statuses.append(
            UpcomingSourceStatus(
                source_kind=source_kind,
                source_name=label,
                status=run.status.value if run is not None else "missing",
                last_run_at=run.started_at if run is not None else None,
                records_processed=run.records_processed if run is not None else 0,
                error_message=run.error_message if run is not None else None,
            )
        )
    return statuses


async def fetch_upcoming(
    session: AsyncSession,
    query: UpcomingFilters,
    *,
    settings: Settings | None = None,
    now: datetime | None = None,
    today: date | None = None,
) -> UpcomingFeed:
    """Единая лента скорых размещений: выпуски ОИС + ранние анонсы, без дублей."""
    moment = now or now_utc()
    day = today or moment.astimezone(MOSCOW_TZ).date()
    items = await _load_ois_items(session, now=moment, today=day)
    items.extend(await _load_announcement_items(session, now=moment))
    filtered = [item for item in items if _matches(item, query)]
    filtered.sort(key=_sort_key)
    counts = _counts(filtered)
    page = filtered[query.offset : query.offset + query.limit]
    statuses = await _sources_status(session, settings) if settings is not None else []
    return UpcomingFeed(
        items=page,
        counts=counts,
        sources_status=statuses,
        generated_at=moment,
    )


__all__ = [
    "FEED_STAGES",
    "AnnouncementLink",
    "UpcomingCounts",
    "UpcomingFeed",
    "UpcomingFilters",
    "UpcomingIssuerInfo",
    "UpcomingItem",
    "UpcomingSourceStatus",
    "fetch_upcoming",
]
