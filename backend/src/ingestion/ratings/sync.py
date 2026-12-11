"""Оркестрация синхронизации кредитных рейтингов эмитентов (этап 3Б-1).

Сценарий `sync-ratings`:

* берутся **живые** эмитенты (`issuers.is_demo = false`) с валидным ИНН;
* для каждого ИНН рейтинг ищется в реестрах АКРА и Эксперт РА;
* найденный рейтинг идемпотентно пишется в `issuer_ratings`
  (ключ `(issuer_inn, agency)`), снимки ответов — в контур Raw;
* ошибка по одному эмитенту не валит прогон: она попадает в отчёт, остальные
  эмитенты обрабатываются дальше;
* ошибка уровня агентства (нет доступа, сменилась вёрстка стартовой страницы)
  выбрасывается наружу — её фиксирует `sync_runs` со статусом `failed`.

Сопоставление: АКРА — строго по ИНН (поиск источника принимает ИНН);
Эксперт РА — поиск по названию, но рейтинг принимается только если ИНН в
карточке компании совпал с ИНН эмитента.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import now_utc
from db.models.issuer import Issuer
from domain.inn import InvalidInnError, validate_inn
from domain.names import company_names_match
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.ratings import acra, raexpert
from ingestion.ratings.base import (
    AGENCY_ACRA,
    AGENCY_RAEXPERT,
    AGENCY_SOURCES,
    AGENCY_TITLES,
    RatingParseError,
    RatingRecord,
    store_rating_html_snapshot,
    upsert_issuer_rating,
)

logger = structlog.get_logger(__name__)

#: Агентства, синхронизируемые по умолчанию (в этом порядке).
DEFAULT_SOURCES: tuple[str, ...] = (AGENCY_ACRA, AGENCY_RAEXPERT)
#: Сколько карточек-кандидатов Эксперт РА просматривать на одного эмитента.
DEFAULT_MAX_CANDIDATES: int = 3


@dataclass(frozen=True, slots=True)
class StoredRating:
    """Рейтинг, записанный в `issuer_ratings` (строка отчёта прогона)."""

    inn: str
    name: str
    record: RatingRecord

    def as_line(self) -> str:
        """Человекочитаемая строка: ИНН, эмитент, код, прогноз, дата."""
        agency = AGENCY_TITLES.get(self.record.agency, self.record.agency)
        outlook = self.record.outlook or "—"
        rating_date = self.record.rating_date.isoformat() if self.record.rating_date else "—"
        withdrawn = " (отозван)" if self.record.is_withdrawn else ""
        return (
            f"{self.inn} {self.name}: {agency} {self.record.rating}{withdrawn}, "
            f"прогноз {outlook}, дата {rating_date}"
        )


@dataclass(frozen=True, slots=True)
class RatingSyncReport:
    """Итог синхронизации по одному агентству."""

    agency: str
    issuers_checked: int = 0
    ratings_stored: int = 0
    issuers_without_rating: int = 0
    stored: tuple[StoredRating, ...] = ()
    failures: tuple[str, ...] = ()

    @property
    def title(self) -> str:
        """Название агентства для отчёта."""
        return AGENCY_TITLES.get(self.agency, self.agency)

    @property
    def source(self) -> str:
        """Идентификатор источника в `sync_runs` (`ratings_acra`, …)."""
        return AGENCY_SOURCES[self.agency]

    @property
    def records_processed(self) -> int:
        """Сколько строк записано в `issuer_ratings` (для `sync_runs`)."""
        return self.ratings_stored

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines = [
            (
                f"{self.title}: эмитентов проверено {self.issuers_checked}, "
                f"рейтингов записано {self.ratings_stored}, "
                f"без рейтинга {self.issuers_without_rating}"
            )
        ]
        lines.extend(f"  {item.as_line()}" for item in self.stored)
        if self.failures:
            lines.append(f"  ошибок по эмитентам: {len(self.failures)}")
            lines.extend(f"  ! {failure}" for failure in self.failures)
        return lines


def parse_sources(value: str | Iterable[str] | None) -> tuple[str, ...]:
    """Разобрать список агентств из CLI/`dev.ps1` (``"acra,raexpert"``).

    :raises ValueError: агентство не поддерживается.
    """
    if value is None:
        return DEFAULT_SOURCES
    items = [value] if isinstance(value, str) else list(value)
    slugs: list[str] = []
    for item in items:
        for chunk in str(item).replace(";", ",").split(","):
            slug = chunk.strip().casefold()
            if not slug:
                continue
            if slug not in AGENCY_SOURCES:
                supported = ", ".join(sorted(AGENCY_SOURCES))
                msg = f"Неизвестное агентство {slug!r}: поддерживаются {supported}"
                raise ValueError(msg)
            if slug not in slugs:
                slugs.append(slug)
    return tuple(slugs) or DEFAULT_SOURCES


async def load_live_issuers(session: AsyncSession, *, limit: int = 0) -> list[Issuer]:
    """Живые эмитенты с валидным ИНН (``limit`` — сколько максимум, ``0`` — все)."""
    statement = select(Issuer).where(Issuer.is_demo.is_(False)).order_by(Issuer.inn)
    if limit > 0:
        statement = statement.limit(limit)
    issuers: list[Issuer] = []
    for issuer in await session.scalars(statement):
        try:
            validate_inn(issuer.inn)
        except InvalidInnError as exc:
            logger.warning("ratings_issuer_invalid_inn", inn=issuer.inn, detail=str(exc))
            continue
        issuers.append(issuer)
    return issuers


def _issuer_name(issuer: Issuer) -> str:
    """Короткое имя эмитента для отчёта."""
    return issuer.short_name or issuer.name


def _format_failure(inn: str, error: Exception) -> str:
    """Строка ошибки по эмитенту для отчёта (обрезается, чтобы не раздувать лог)."""
    return f"ИНН {inn}: {type(error).__name__}: {error}"[:300]


async def _store_rating(
    session: AsyncSession,
    *,
    issuer: Issuer,
    record: RatingRecord,
    stored: list[StoredRating],
) -> None:
    """Записать рейтинг в `issuer_ratings` и добавить его в отчёт прогона."""
    await upsert_issuer_rating(
        session,
        issuer_inn=issuer.inn,
        record=record,
        fetched_at=now_utc(),
    )
    stored.append(StoredRating(inn=issuer.inn, name=_issuer_name(issuer), record=record))


async def sync_acra(
    session: AsyncSession,
    storage: FileStorage,
    *,
    client: MarketHttpClient,
    limit: int = 0,
    request_pause_seconds: float = 1.0,
) -> RatingSyncReport:
    """Синхронизировать рейтинги АКРА по живым эмитентам (поиск строго по ИНН).

    :param limit: сколько эмитентов обработать максимум (``0`` — все).
    :param request_pause_seconds: вежливая пауза между запросами к источнику.
    :raises MarketHttpError: агентство недоступно (ошибка уровня источника).
    :raises RatingParseError: страница реестра не отдала CSRF-токен.
    """
    issuers = await load_live_issuers(session, limit=limit)
    token, _page_html = await acra.fetch_api_token(client)

    stored: list[StoredRating] = []
    failures: list[str] = []
    not_found = 0
    for issuer in issuers:
        await asyncio.sleep(max(0.0, request_pause_seconds))
        try:
            subjects, document, _text = await acra.lookup_rating(
                client, inn=issuer.inn, token=token
            )
            await acra.store_snapshot(session, storage, inn=issuer.inn, document=document)
        except (MarketHttpError, RatingParseError, ValueError) as exc:
            logger.warning(
                "ratings_acra_lookup_failed",
                inn=issuer.inn,
                error=type(exc).__name__,
                detail=str(exc),
            )
            failures.append(_format_failure(issuer.inn, exc))
            continue

        subject = acra.select_subject(subjects)
        record = acra.to_record(subject) if subject is not None else None
        if subject is None or record is None:
            logger.info("ratings_acra_not_found", inn=issuer.inn, subjects=len(subjects))
            not_found += 1
            continue
        if not company_names_match(subject.title, _issuer_name(issuer)):
            # Поиск идёт по ИНН, поэтому рейтинг всё равно принимается, но
            # расхождение наименований стоит увидеть в логе.
            logger.warning(
                "ratings_acra_name_mismatch",
                inn=issuer.inn,
                issuer=_issuer_name(issuer),
                source_subject=subject.title,
            )
        await _store_rating(session, issuer=issuer, record=record, stored=stored)

    report = RatingSyncReport(
        agency=AGENCY_ACRA,
        issuers_checked=len(issuers),
        ratings_stored=len(stored),
        issuers_without_rating=not_found,
        stored=tuple(stored),
        failures=tuple(failures),
    )
    logger.info(
        "ratings_acra_sync_finished",
        issuers_checked=report.issuers_checked,
        stored=report.ratings_stored,
        without_rating=report.issuers_without_rating,
        failures=len(report.failures),
    )
    return report


def _company_slug(url: str) -> str:
    """Идентификатор компании из адреса карточки (`…/database/companies/<slug>`)."""
    return url.rstrip("/").rsplit("/", 1)[-1] or url


async def _find_raex_card(
    session: AsyncSession,
    storage: FileStorage,
    *,
    client: MarketHttpClient,
    issuer: Issuer,
    token: str | None,
    request_pause_seconds: float,
) -> raexpert.RaexCard | None:
    """Найти карточку Эксперт РА с ИНН нашего эмитента (``None`` — не нашлась).

    Название используется только для поиска кандидатов; принимается карточка,
    у которой ИНН совпал с ИНН эмитента.
    """
    queries = list(dict.fromkeys(name for name in (_issuer_name(issuer), issuer.name) if name))
    candidates: list[raexpert.RaexCompany] = []
    for query in queries:
        await asyncio.sleep(max(0.0, request_pause_seconds))
        found, search_html = await raexpert.search_companies(client, query=query, token=token)
        # В HTML формы поиска приходит новый CSRF-токен на каждую сессию, поэтому
        # снимок страницы поиска отличается между прогонами (дедупликация Raw —
        # по SHA-256 содержимого, а не по external_id).
        await store_rating_html_snapshot(
            session,
            storage,
            source=AGENCY_SOURCES[AGENCY_RAEXPERT],
            external_id=f"search:{query}",
            source_url=raexpert.companies_url(),
            html=search_html,
            fetched_at=now_utc(),
        )
        candidates = [
            company
            for company in found
            if raexpert.candidate_matches(company, issuer.short_name, issuer.name)
        ]
        if candidates:
            break

    for company in candidates[:DEFAULT_MAX_CANDIDATES]:
        await asyncio.sleep(max(0.0, request_pause_seconds))
        card, card_html = await raexpert.fetch_company_card(client, url=company.url)
        await store_rating_html_snapshot(
            session,
            storage,
            source=AGENCY_SOURCES[AGENCY_RAEXPERT],
            external_id=f"company:{_company_slug(company.url)}",
            source_url=company.url,
            html=card_html,
            fetched_at=now_utc(),
        )
        if card.inn == issuer.inn:
            logger.info("ratings_raexpert_card_matched", inn=issuer.inn, url=company.url)
            return card
        logger.info(
            "ratings_raexpert_inn_mismatch",
            inn=issuer.inn,
            url=company.url,
            card_inn=card.inn,
            title=company.title,
        )
    return None


async def sync_raexpert(
    session: AsyncSession,
    storage: FileStorage,
    *,
    client: MarketHttpClient,
    limit: int = 0,
    request_pause_seconds: float = 1.0,
) -> RatingSyncReport:
    """Синхронизировать рейтинги Эксперт РА (поиск по названию, принятие — по ИНН).

    :raises MarketHttpError: агентство недоступно (ошибка уровня источника).
    """
    issuers = await load_live_issuers(session, limit=limit)
    token, _page_html = await raexpert.fetch_csrf_token(client)

    stored: list[StoredRating] = []
    failures: list[str] = []
    not_found = 0
    for issuer in issuers:
        try:
            card = await _find_raex_card(
                session,
                storage,
                client=client,
                issuer=issuer,
                token=token,
                request_pause_seconds=request_pause_seconds,
            )
            record = raexpert.to_record(card) if card is not None else None
        except (MarketHttpError, RatingParseError, ValueError) as exc:
            logger.warning(
                "ratings_raexpert_lookup_failed",
                inn=issuer.inn,
                error=type(exc).__name__,
                detail=str(exc),
            )
            failures.append(_format_failure(issuer.inn, exc))
            continue

        if record is None:
            logger.info("ratings_raexpert_not_found", inn=issuer.inn)
            not_found += 1
            continue
        await _store_rating(session, issuer=issuer, record=record, stored=stored)

    report = RatingSyncReport(
        agency=AGENCY_RAEXPERT,
        issuers_checked=len(issuers),
        ratings_stored=len(stored),
        issuers_without_rating=not_found,
        stored=tuple(stored),
        failures=tuple(failures),
    )
    logger.info(
        "ratings_raexpert_sync_finished",
        issuers_checked=report.issuers_checked,
        stored=report.ratings_stored,
        without_rating=report.issuers_without_rating,
        failures=len(report.failures),
    )
    return report


async def sync_ratings(
    session: AsyncSession,
    storage: FileStorage,
    *,
    client: MarketHttpClient,
    sources: Iterable[str] | None = None,
    limit: int = 0,
    request_pause_seconds: float = 1.0,
) -> tuple[RatingSyncReport, ...]:
    """Синхронизировать рейтинги по нескольким агентствам.

    Изоляция по агентству обеспечивается вызывающим кодом (`scripts.sync_ratings`
    запускает каждое агентство отдельным шагом `sync_runs`); здесь ошибка
    агентства прерывает только его собственный обход.

    :param sources: слаги агентств (``acra``, ``raexpert``); ``None`` — оба.
    """
    reports: list[RatingSyncReport] = []
    for agency in parse_sources(sources):
        if agency == AGENCY_ACRA:
            report = await sync_acra(
                session,
                storage,
                client=client,
                limit=limit,
                request_pause_seconds=request_pause_seconds,
            )
        elif agency == AGENCY_RAEXPERT:
            report = await sync_raexpert(
                session,
                storage,
                client=client,
                limit=limit,
                request_pause_seconds=request_pause_seconds,
            )
        else:  # pragma: no cover - parse_sources не пропускает неизвестные слаги
            continue
        reports.append(report)
    return tuple(reports)


__all__ = [
    "DEFAULT_MAX_CANDIDATES",
    "DEFAULT_SOURCES",
    "RatingSyncReport",
    "StoredRating",
    "load_live_issuers",
    "parse_sources",
    "sync_acra",
    "sync_raexpert",
    "sync_ratings",
]
