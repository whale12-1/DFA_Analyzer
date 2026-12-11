"""Общая часть коннекторов кредитных рейтингов (АКРА, Эксперт РА).

Что здесь:

* слаги агентств и идентификаторы источников (`raw_documents.source`,
  `sync_runs.source`);
* `RatingRecord` — нормализованный результат разбора одного рейтинга;
* сборка HTTP-настроек: реестры рейтингов требуют **своего** CA-bundle
  (`acra-ratings.ru` отдаёт неполную TLS-цепочку), при этом проверка TLS
  остаётся включённой;
* идемпотентная запись в `issuer_ratings` по ключу `(issuer_inn, agency)`;
* сохранение снимков ответов в контур Raw.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from db.models.rating import IssuerRating
from ingestion.http import HttpSettings
from ingestion.raw import json_payload, store_raw_binary_document, store_raw_document

logger = structlog.get_logger(__name__)

#: Слаги агентств в `issuer_ratings.agency`.
AGENCY_ACRA = "acra"
AGENCY_RAEXPERT = "raexpert"

#: Идентификаторы источников в `raw_documents.source` (и `sync_runs.source`).
SOURCE_RATINGS_ACRA = "ratings_acra"
SOURCE_RATINGS_RAEXPERT = "ratings_raexpert"

#: Человекочитаемые названия агентств (отчёт CLI, логи).
AGENCY_TITLES: dict[str, str] = {
    AGENCY_ACRA: "АКРА",
    AGENCY_RAEXPERT: "Эксперт РА",
}

#: Источник контура Raw и `sync_runs` для агентства.
AGENCY_SOURCES: dict[str, str] = {
    AGENCY_ACRA: SOURCE_RATINGS_ACRA,
    AGENCY_RAEXPERT: SOURCE_RATINGS_RAEXPERT,
}


class RatingParseError(ValueError):
    """Ответ агентства не соответствует ожидаемой структуре."""


@dataclass(frozen=True, slots=True)
class RatingRecord:
    """Нормализованный рейтинг одного агентства (строка `issuer_ratings`)."""

    agency: str
    rating: str
    outlook: str | None = None
    rating_date: date | None = None
    is_withdrawn: bool = False
    source_url: str | None = None
    #: Наименование рейтингуемого лица в источнике (для логов и сверки имён).
    subject: str | None = None


def ratings_http_settings(settings: Any) -> HttpSettings:
    """HTTP-настройки коннекторов рейтингов (TLS-проверка обязательна).

    Дополнительный CA-bundle берётся из `RATINGS_HTTP_CA_BUNDLE`: он объединяется
    со стандартными корнями `certifi` внутри `MarketHttpClient`, поэтому ни один
    публичный корень не теряется.
    """
    base = HttpSettings.from_settings(settings)
    bundle = settings.resolved_ratings_ca_bundle
    if bundle is None:
        logger.warning(
            "ratings_ca_bundle_missing",
            configured=str(settings.ratings_http_ca_bundle),
            hint=(
                "acra-ratings.ru отдаёт неполную TLS-цепочку: положите промежуточный "
                "сертификат GlobalSign в backend/certs/ (см. .clinerules/02-dev-commands.md)"
            ),
        )
        return base
    return replace(base, ca_bundle=str(bundle))


async def store_rating_json_snapshot(
    session: AsyncSession,
    storage: FileStorage,
    *,
    source: str,
    external_id: str,
    source_url: str,
    document: Any,
    fetched_at: datetime,
) -> bool:
    """Сохранить JSON-ответ реестра в контур Raw (идемпотентно по SHA-256)."""
    return await store_raw_document(
        session,
        storage,
        source=source,
        external_id=external_id,
        content_type="application/json",
        payload=json_payload(source_url=source_url, document=document),
        fetched_at=fetched_at,
    )


async def store_rating_html_snapshot(
    session: AsyncSession,
    storage: FileStorage,
    *,
    source: str,
    external_id: str,
    source_url: str,
    html: str,
    fetched_at: datetime,
) -> None:
    """Сохранить HTML-страницу реестра в Raw: тело — в FileStorage, метаданные — в JSONB.

    HTML-карточка компании Эксперт РА весит ~130 КБ; держать такое тело в
    ``raw_payload`` (JSONB) расточительно, поэтому используется тот же приём,
    что и для PDF: сам файл адресуется по SHA-256 в хранилище, в БД остаётся
    конверт с адресом и размером.
    """
    data = html.encode("utf-8")
    await store_raw_binary_document(
        session,
        storage,
        source=source,
        external_id=external_id,
        content_type="text/html",
        data=data,
        payload={
            "source_url": source_url,
            "content_kind": "html",
            "sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
        },
        fetched_at=fetched_at,
        suffix="html",
    )


async def upsert_issuer_rating(
    session: AsyncSession,
    *,
    issuer_inn: str,
    record: RatingRecord,
    fetched_at: datetime,
) -> bool:
    """Идемпотентно записать рейтинг по ключу `(issuer_inn, agency)`.

    :returns: ``True``, если строка создана или обновлена.
    """
    row = await session.scalar(
        select(IssuerRating).where(
            IssuerRating.issuer_inn == issuer_inn,
            IssuerRating.agency == record.agency,
        )
    )
    created = row is None
    if row is None:
        row = IssuerRating(issuer_inn=issuer_inn, agency=record.agency)
        session.add(row)
    row.rating = record.rating
    row.outlook = record.outlook
    row.rating_date = record.rating_date
    row.is_withdrawn = record.is_withdrawn
    row.source_url = record.source_url
    row.fetched_at = fetched_at
    await session.flush()
    logger.info(
        "issuer_rating_stored",
        inn=issuer_inn,
        agency=record.agency,
        rating=record.rating,
        outlook=record.outlook,
        withdrawn=record.is_withdrawn,
        created=created,
    )
    return True


__all__ = [
    "AGENCY_ACRA",
    "AGENCY_RAEXPERT",
    "AGENCY_SOURCES",
    "AGENCY_TITLES",
    "SOURCE_RATINGS_ACRA",
    "SOURCE_RATINGS_RAEXPERT",
    "RatingParseError",
    "RatingRecord",
    "ratings_http_settings",
    "store_rating_html_snapshot",
    "store_rating_json_snapshot",
    "upsert_issuer_rating",
]
