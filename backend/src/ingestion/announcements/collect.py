"""Сбор анонсов радара: публичные источники → разбор → БД (этап 6.1).

Один прогон (`scripts.sync_upcoming` или `POST /api/v1/upcoming/sync`):

1. читает публичные Telegram-каналы (`t.me/s/…`) и RSS/Atom-ленты из настроек;
2. детерминированно разбирает каждый пост (`domain.upcoming`): шум отсеивается,
   ставка/объём/сроки/площадка/эмитент извлекаются регулярками, LLM не участвует;
3. матчит анонс с эмитентом и официальным выпуском ОИС; подтверждённый анонс
   помечается ``confirmed_by_ois`` и в объединённой выдаче не дублируется;
4. идемпотентно пишет `placement_announcements` по ключу
   ``(source_name, external_id)`` и журналирует каждый источник в `sync_runs`.

Сбой одного источника (403, таймаут, не-RSS ответ) не роняет прогон: он
фиксируется статусом ``failed`` и виден в блоке `sources_status` API.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings
from core.time import now_utc
from db.models.announcement import PlacementAnnouncement
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from domain.types import AnnouncementSourceKind, AnnouncementStage, SyncStatus
from domain.upcoming import (
    IssueCandidate,
    IssuerCandidate,
    ParsedAnnouncement,
    match_issue,
    match_issuer,
    normalize_text,
    parse_announcement,
    web_source_name,
)
from ingestion.announcements.cbonds import fetch_cbonds
from ingestion.announcements.models import AnnouncementSourceError, RawPost
from ingestion.announcements.rss import fetch_feed
from ingestion.announcements.rss import source_name as rss_source_name
from ingestion.announcements.telegram import fetch_channel
from ingestion.announcements.telegram import source_name as telegram_source_name
from ingestion.http import MarketHttpClient
from ingestion.runs import record_sync_run

logger = structlog.get_logger(__name__)

#: Глубина истории выпусков ОИС для матчинга анонсов, дней.
ISSUE_MATCH_WINDOW_DAYS = 180


@dataclass(frozen=True, slots=True)
class SourceReport:
    """Итог одного источника радара."""

    source_kind: AnnouncementSourceKind
    source_name: str
    locator: str
    available: bool
    status: str
    error: str | None
    posts_checked: int
    announcements: int
    new_saved: int
    updated: int
    matched_issuers: int
    matched_issues: int

    def as_lines(self) -> list[str]:
        """Строки отчёта для консоли CLI."""
        if not self.available:
            return [f"{self.source_name}: НЕДОСТУПЕН ({self.status}) — {self.error or '—'}"]
        return [
            (
                f"{self.source_name}: доступен, постов проверено {self.posts_checked}, "
                f"анонсов извлечено {self.announcements}, новых {self.new_saved}, "
                f"обновлено {self.updated}"
            ),
            (f"  сматчено: эмитентов {self.matched_issuers}, выпусков ОИС {self.matched_issues}"),
        ]


@dataclass(frozen=True, slots=True)
class SyncUpcomingReport:
    """Итог прогона радара по всем источникам."""

    sources: tuple[SourceReport, ...]
    dry_run: bool

    @property
    def ok(self) -> bool:
        """Хотя бы один источник доступен (остальные могли ответить 403)."""
        return any(source.available for source in self.sources)

    @property
    def posts_checked(self) -> int:
        """Сколько публикаций просмотрено всего."""
        return sum(source.posts_checked for source in self.sources)

    @property
    def announcements(self) -> int:
        """Сколько анонсов извлечено из текстов."""
        return sum(source.announcements for source in self.sources)

    @property
    def new_saved(self) -> int:
        """Сколько новых анонсов сохранено в БД."""
        return sum(source.new_saved for source in self.sources)

    @property
    def updated(self) -> int:
        """Сколько существующих анонсов обновлено."""
        return sum(source.updated for source in self.sources)

    @property
    def matched_issuers(self) -> int:
        """Сколько анонсов сматчено с эмитентами."""
        return sum(source.matched_issuers for source in self.sources)

    @property
    def matched_issues(self) -> int:
        """Сколько анонсов сматчено с официальными выпусками ОИС."""
        return sum(source.matched_issues for source in self.sources)

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines: list[str] = []
        for source in self.sources:
            lines.extend(source.as_lines())
        prefix = "сухой прогон: " if self.dry_run else ""
        lines.append(
            f"{prefix}итого: постов {self.posts_checked}, анонсов {self.announcements}, "
            f"новых {self.new_saved}, обновлено {self.updated}, "
            f"сматчено с эмитентами {self.matched_issuers}, "
            f"с выпусками ОИС {self.matched_issues}"
        )
        return lines


def _label(source_kind: str, locator: str) -> str:
    """Идентификатор источника: ``tg:cfa_rf`` / ``rss:cbr.ru/RssNews`` / ``web:cbonds``."""
    if source_kind == AnnouncementSourceKind.TELEGRAM.value:
        return telegram_source_name(locator)
    if source_kind == AnnouncementSourceKind.WEB.value:
        return web_source_name(locator)
    return rss_source_name(locator)


def _source_aliases(source_kind: str, locator: str) -> set[str]:
    """Допустимые короткие имена источника для фильтра ``--source``."""
    label = _label(source_kind, locator)
    aliases = {
        source_kind.casefold(),
        locator.casefold(),
        label.casefold(),
        label.split(":", 1)[-1].casefold(),
    }
    return {alias for alias in aliases if alias}


def _content_hash(text: str) -> str:
    """SHA-256 нормализованного текста публикации (версия анонса)."""
    return hashlib.sha256(normalize_text(text).casefold().encode("utf-8")).hexdigest()


def _select_sources(settings: Settings, requested: Sequence[str]) -> list[tuple[str, str]]:
    """Отобрать источники из настроек (пустой ``requested`` — все).

    :raises ValueError: запрошен неизвестный источник.
    """
    configured = settings.upcoming_sources
    if not requested:
        return configured
    wanted = {item.strip().casefold() for item in requested if item.strip()}
    selected = [source for source in configured if _source_aliases(*source) & wanted]
    if not selected:
        available = ", ".join(_label(*source) for source in configured) or "—"
        msg = f"неизвестные источники: {', '.join(sorted(wanted))}; доступны: {available}"
        raise ValueError(msg)
    return selected


async def _load_candidates(
    session: AsyncSession, *, now: datetime
) -> tuple[list[IssuerCandidate], list[IssueCandidate]]:
    """Загрузить эмитентов и выпуски ОИС для матчинга (демо-данные не берём)."""
    issuer_rows = await session.execute(
        select(Issuer.id, Issuer.inn, Issuer.name, Issuer.short_name).where(
            Issuer.is_demo.is_(False)
        )
    )
    issuers = [
        IssuerCandidate(id=row.id, inn=row.inn, name=row.name, short_name=row.short_name)
        for row in issuer_rows
    ]
    cutoff = (now - timedelta(days=ISSUE_MATCH_WINDOW_DAYS)).date()
    issue_rows = await session.execute(
        select(
            DfaIssue.id,
            DfaIssue.issuer_inn,
            DfaIssue.issuer_name,
            DfaIssue.ois_name,
            DfaIssue.external_id,
            DfaIssue.placement_date,
            DfaIssue.coupon_rate,
            DfaIssue.maturity_date,
        ).where(
            (DfaIssue.placement_date.is_(None)) | (DfaIssue.placement_date >= cutoff),
            DfaIssue.is_demo.is_(False),
        )
    )
    issues = [
        IssueCandidate(
            id=row.id,
            issuer_inn=row.issuer_inn,
            issuer_name=row.issuer_name,
            ois_name=row.ois_name,
            external_id=row.external_id,
            placement_date=row.placement_date,
            coupon_rate=row.coupon_rate,
            maturity_date=row.maturity_date,
        )
        for row in issue_rows
    ]
    return issuers, issues


async def _fetch_posts(
    client: MarketHttpClient,
    source_kind: str,
    locator: str,
    *,
    limit: int,
    now: datetime,
) -> tuple[RawPost, ...]:
    """Забрать публикации одного источника (Telegram, RSS или web/Cbonds)."""
    if source_kind == AnnouncementSourceKind.TELEGRAM.value:
        return await fetch_channel(client, locator, limit=limit)
    if source_kind == AnnouncementSourceKind.WEB.value:
        return await fetch_cbonds(client, locator, limit=limit, now=now)
    return await fetch_feed(client, locator, limit=limit)


def _announcement_fields(
    post: RawPost,
    parsed: ParsedAnnouncement,
    *,
    stage: AnnouncementStage,
    issuer_id: int | None,
    issue_id: int | None,
    confidence: Decimal | None,
    now: datetime,
) -> dict[str, object]:
    """Поля строки `placement_announcements` из публикации и её разбора."""
    return {
        "source_kind": post.source_kind,
        "source_name": post.source_name,
        "external_id": post.external_id,
        "source_url": post.source_url,
        "published_at": post.published_at,
        "fetched_at": now,
        "title": parsed.title[:512],
        "raw_text": post.text,
        "content_hash": _content_hash(post.text),
        "issuer_name_raw": parsed.issuer_name_raw,
        "ois_slug": parsed.ois_slug,
        "rate_text": parsed.rate_text,
        "coupon_kind": parsed.coupon_kind,
        "expected_rate_pct": parsed.expected_rate_pct,
        "volume_rub": parsed.volume_rub,
        "book_start_at": parsed.book_start_at,
        "book_end_at": parsed.book_end_at,
        "maturity_date": parsed.maturity_date,
        "term_days": parsed.term_days,
        "qualified_only": parsed.qualified_only,
        "matched_issuer_id": issuer_id,
        "matched_issue_id": issue_id,
        "match_confidence": confidence,
        "stage": stage,
    }


async def _exists(session: AsyncSession, *, source_name: str, external_id: str) -> bool:
    """Есть ли уже такой анонс (для режима `--dry-run`)."""
    found = await session.scalar(
        select(PlacementAnnouncement.id).where(
            PlacementAnnouncement.source_name == source_name,
            PlacementAnnouncement.external_id == external_id,
        )
    )
    return found is not None


async def _upsert(session: AsyncSession, fields: dict[str, object]) -> bool:
    """Идемпотентно записать анонс: ``True`` — создан, ``False`` — обновлён."""
    existing = await session.scalar(
        select(PlacementAnnouncement).where(
            PlacementAnnouncement.source_name == fields["source_name"],
            PlacementAnnouncement.external_id == fields["external_id"],
        )
    )
    if existing is None:
        session.add(PlacementAnnouncement(**fields))
        await session.flush()
        return True
    for key, value in fields.items():
        setattr(existing, key, value)
    return False


@dataclass(slots=True)
class _Counters:
    """Счётчики обработки одного источника (мутабельные, до сборки отчёта)."""

    posts_checked: int = 0
    announcements: int = 0
    new_saved: int = 0
    updated: int = 0
    matched_issuers: int = 0
    matched_issues: int = 0


async def _process_posts(
    session: AsyncSession,
    *,
    posts: tuple[RawPost, ...],
    issuers: list[IssuerCandidate],
    issues: list[IssueCandidate],
    moment: datetime,
    cutoff: datetime,
    dry_run: bool,
) -> _Counters:
    """Разобрать публикации источника, сматчить и сохранить анонсы."""
    counters = _Counters()
    for post in posts:
        if post.published_at is not None and post.published_at < cutoff:
            continue
        counters.posts_checked += 1
        parsed = post.parsed or parse_announcement(
            post.text, published_at=post.published_at, now=moment
        )
        if parsed is None:
            continue
        counters.announcements += 1
        issuer_match = match_issuer(parsed, text=post.text, candidates=issuers)
        issue_match = match_issue(
            parsed,
            issuer=issuer_match.issuer if issuer_match is not None else None,
            candidates=issues,
        )
        if issuer_match is not None:
            counters.matched_issuers += 1
        if issue_match is not None:
            counters.matched_issues += 1
        stage = AnnouncementStage.CONFIRMED_BY_OIS if issue_match is not None else parsed.stage
        confidence = (
            issue_match.confidence
            if issue_match is not None
            else (issuer_match.confidence if issuer_match is not None else None)
        )
        fields = _announcement_fields(
            post,
            parsed,
            stage=stage,
            issuer_id=issuer_match.issuer.id if issuer_match is not None else None,
            issue_id=issue_match.issue.id if issue_match is not None else None,
            confidence=confidence,
            now=moment,
        )
        if dry_run:
            if await _exists(
                session,
                source_name=post.source_name,
                external_id=post.external_id,
            ):
                counters.updated += 1
            else:
                counters.new_saved += 1
            continue
        created = await _upsert(session, fields)
        counters.new_saved += int(created)
        counters.updated += int(not created)
    return counters


async def sync_upcoming(
    session: AsyncSession,
    settings: Settings,
    *,
    sources: Sequence[str] = (),
    limit_posts: int | None = None,
    dry_run: bool = False,
    now: datetime | None = None,
    client: MarketHttpClient | None = None,
) -> SyncUpcomingReport:
    """Собрать анонсы из публичных источников и идемпотентно сохранить их.

    :param sources: фильтр источников (`tg:cfa_rf`, `rss:cbr.ru` или просто
        `cfa_rf`); пустой список — все из настроек.
    :param limit_posts: предел публикаций на источник (``None`` — из настроек).
    :param dry_run: разобрать и сматчить, но ничего не записывать (включая
        `sync_runs`).
    :raises ValueError: сбор отключён настройками или запрошен неизвестный источник.
    """
    if not settings.upcoming_radar_fetch_enabled:
        msg = "сбор анонсов отключён (UPCOMING_RADAR_ENABLED=false или ENVIRONMENT=ci)"
        raise ValueError(msg)
    moment = now or now_utc()
    limit = settings.upcoming_limit_posts if limit_posts is None else max(0, limit_posts)
    selection = _select_sources(settings, sources)
    issuers, issues = await _load_candidates(session, now=moment)
    cutoff = moment - timedelta(days=settings.upcoming_max_age_days)

    http_client = client or MarketHttpClient.from_settings(settings)
    reports: list[SourceReport] = []
    try:
        for index, (source_kind, locator) in enumerate(selection):
            if index:
                await asyncio.sleep(max(0.0, settings.upcoming_request_pause_seconds))
            label = _label(source_kind, locator)
            started_at = now_utc()
            try:
                posts = await _fetch_posts(
                    http_client,
                    source_kind,
                    locator,
                    limit=limit,
                    now=moment,
                )
            except AnnouncementSourceError as exc:
                logger.warning(
                    "upcoming_source_failed",
                    source=label,
                    status=exc.status,
                    code=exc.code,
                    detail=str(exc)[:300],
                )
                reports.append(
                    SourceReport(
                        source_kind=AnnouncementSourceKind(source_kind),
                        source_name=label,
                        locator=locator,
                        available=False,
                        status=exc.status,
                        error=str(exc)[:500],
                        posts_checked=0,
                        announcements=0,
                        new_saved=0,
                        updated=0,
                        matched_issuers=0,
                        matched_issues=0,
                    )
                )
                if not dry_run:
                    await record_sync_run(
                        session,
                        source=label,
                        started_at=started_at,
                        finished_at=now_utc(),
                        status=SyncStatus.FAILED,
                        records_processed=0,
                        error_message=str(exc)[:2000],
                    )
                continue

            counters = await _process_posts(
                session,
                posts=posts,
                issuers=issuers,
                issues=issues,
                moment=moment,
                cutoff=cutoff,
                dry_run=dry_run,
            )
            reports.append(
                SourceReport(
                    source_kind=AnnouncementSourceKind(source_kind),
                    source_name=label,
                    locator=locator,
                    available=True,
                    status="ok",
                    error=None,
                    posts_checked=counters.posts_checked,
                    announcements=counters.announcements,
                    new_saved=counters.new_saved,
                    updated=counters.updated,
                    matched_issuers=counters.matched_issuers,
                    matched_issues=counters.matched_issues,
                )
            )
            if not dry_run:
                await session.flush()
                await record_sync_run(
                    session,
                    source=label,
                    started_at=started_at,
                    finished_at=now_utc(),
                    status=SyncStatus.SUCCESS,
                    records_processed=counters.announcements,
                )
            logger.info(
                "upcoming_source_collected",
                source=label,
                posts=counters.posts_checked,
                announcements=counters.announcements,
                new=counters.new_saved,
                matched_issuers=counters.matched_issuers,
                matched_issues=counters.matched_issues,
                dry_run=dry_run,
            )
    finally:
        if client is None:
            await http_client.aclose()

    return SyncUpcomingReport(sources=tuple(reports), dry_run=dry_run)


__all__ = [
    "ISSUE_MATCH_WINDOW_DAYS",
    "SourceReport",
    "SyncUpcomingReport",
    "sync_upcoming",
]
