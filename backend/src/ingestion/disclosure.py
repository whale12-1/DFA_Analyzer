"""Толерантный коннектор раскрытия эмитентов на `e-disclosure.ru` (этап 5.2).

`e-disclosure.ru` — крупнейший агрегатор сущфактов и отчётности РСБУ/МСФО, но
публичная часть закрыта JavaScript-челленджем и капчей: обычный HTTP-клиент
получает страницу-оболочку (~450 КБ) с `<noscript>`-редиректом на `/exhk…` и
`id_captcha_frame_div`, а не HTML с результатами поиска. Коннектор не пытается
обходить защиту: он **честно фиксирует** недоступность и причину (TLS, HTTP,
JS-челлендж, отсутствие ссылок), а при открытом ответе разбирает ссылки
`company.aspx?id=…`.

Снимок проверки пишется в контур Raw (`raw_documents`, source
``edisclosure_search``) как JSON, чтобы UI/CLI показали, что именно вернул
источник и когда это проверялось. Загрузка отчётов с `e-disclosure` не
блокирует конвейер: параллельно используется ГИР БО и локальные PDF/тексты
отчётов (`issuer_report` в `services.audit`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from html import unescape
from typing import Any

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import now_utc
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.raw import json_payload, store_raw_document

logger = structlog.get_logger(__name__)

#: Базовый адрес и страницы публичного раскрытия.
EDISCLOSURE_BASE_URL = "https://www.e-disclosure.ru"
EDISCLOSURE_SEARCH_URL = f"{EDISCLOSURE_BASE_URL}/poisk-po-kompaniyam"
EDISCLOSURE_COMPANY_URL = f"{EDISCLOSURE_BASE_URL}/portal/company.aspx"
#: Идентификатор источника проверки в `raw_documents.source`.
SOURCE_EDISCLOSURE_SEARCH = "edisclosure_search"

#: Сколько компаний возвращать в снимке (защита от гигантских страниц).
MAX_COMPANIES = 20
_COMPANY_LINK = re.compile(
    r'<a[^>]+href="(?P<href>[^"]*company\.aspx\?id=(?P<id>\d+)[^"]*)"[^>]*>(?P<name>.*?)</a>',
    re.DOTALL | re.IGNORECASE,
)
_HTML_TAGS = re.compile(r"<[^>]+>")
_WHITESPACE = re.compile(r"\s+")
_TITLE = re.compile(r"<title[^>]*>(?P<title>.*?)</title>", re.DOTALL | re.IGNORECASE)

#: Признаки JS-челленджа/капчи в ответе сайта.
_BLOCK_MARKERS: tuple[tuple[str, str], ...] = (
    ("id_captcha_frame_div", "captcha_or_js_challenge"),
    ("/exhk", "javascript_challenge"),
    ("enable javascript", "javascript_required"),
    ("включите javascript", "javascript_required"),
    ("доступ ограничен", "access_denied"),
    ("access denied", "access_denied"),
    ("forbidden", "forbidden"),
)


@dataclass(frozen=True, slots=True)
class DisclosureCompany:
    """Компания из выдачи поиска `e-disclosure` (карточка раскрытия)."""

    company_id: int
    name: str
    url: str


@dataclass(frozen=True, slots=True)
class DisclosureProbe:
    """Результат проверки доступности раскрытия (без обхода защиты)."""

    query: str
    available: bool
    http_status: int | None
    reason: str | None
    companies: tuple[DisclosureCompany, ...]
    page_bytes: int
    page_title: str | None
    source_url: str
    checked_at: datetime

    def as_payload(self) -> dict[str, Any]:
        """JSON-снимок проверки для контура Raw и ответа API."""
        return {
            "query": self.query,
            "available": self.available,
            "http_status": self.http_status,
            "reason": self.reason,
            "companies_found": len(self.companies),
            "companies": [
                {"company_id": item.company_id, "name": item.name, "url": item.url}
                for item in self.companies
            ],
            "page_bytes": self.page_bytes,
            "page_title": self.page_title,
            "source_url": self.source_url,
            "checked_at": self.checked_at.isoformat(),
        }

    def as_lines(self) -> list[str]:
        """Человекочитаемая строка для консоли CLI."""
        if self.available:
            return [
                f"e-disclosure: доступен, найдено компаний {len(self.companies)} "
                f"(HTTP {self.http_status}, {self.page_bytes} байт)"
            ]
        return [
            f"e-disclosure: недоступен для прямого HTTP ({self.reason or 'unknown'}, "
            f"HTTP {self.http_status}, {self.page_bytes} байт)"
        ]


def build_search_url(*, query: str, page: int = 0, size: int = 50) -> str:
    """Адрес поиска компаний по ИНН/ОГРН/названию (параметры — query/page/size)."""
    return f"{EDISCLOSURE_SEARCH_URL}?query={query}&page={page}&size={size}"


def page_title(html: str) -> str | None:
    """`<title>` страницы (для диагностики снимка)."""
    match = _TITLE.search(html)
    if match is None:
        return None
    title = _WHITESPACE.sub(" ", _HTML_TAGS.sub(" ", match.group("title"))).strip()
    return title[:200] or None


def detect_block_reason(html: str) -> str | None:
    """Причина недоступности по маркерам ответа (JS-челлендж, капча, отказ)."""
    lowered = html.casefold()
    for marker, reason in _BLOCK_MARKERS:
        if marker in lowered:
            return reason
    return None


def parse_search_page(
    html: str, *, base_url: str = EDISCLOSURE_BASE_URL
) -> tuple[DisclosureCompany, ...]:
    """Разобрать ссылки `company.aspx?id=…` из HTML поиска (уникальные по id)."""
    companies: dict[int, DisclosureCompany] = {}
    for match in _COMPANY_LINK.finditer(html):
        company_id = int(match.group("id"))
        if company_id in companies:
            continue
        name = _WHITESPACE.sub(" ", _HTML_TAGS.sub(" ", unescape(match.group("name")))).strip()
        if not name:
            continue
        href = match.group("href")
        url = href if href.startswith("http") else f"{base_url}{href}"
        companies[company_id] = DisclosureCompany(company_id=company_id, name=name[:300], url=url)
        if len(companies) >= MAX_COMPANIES:
            break
    return tuple(companies.values())


async def probe_company(
    client: MarketHttpClient,
    *,
    query: str,
    ogrn: str | None = None,
) -> DisclosureProbe:
    """Проверить доступность раскрытия по ИНН/ОГРН и собрать компании из выдачи.

    Источник может ответить JS-челленджем/капчей — это не ошибка прогона, а
    честно зафиксированный факт: ``available=False`` и ``reason``.
    """
    checked_at = now_utc()
    url = build_search_url(query=query)
    try:
        response = await client.get_response(url, raise_for_status=False)
    except MarketHttpError as exc:
        logger.warning("edisclosure_probe_failed", query=query, error=type(exc).__name__)
        return DisclosureProbe(
            query=query,
            available=False,
            http_status=None,
            reason=f"http_error: {type(exc).__name__}",
            companies=(),
            page_bytes=0,
            page_title=None,
            source_url=url,
            checked_at=checked_at,
        )
    html = response.text
    companies = parse_search_page(html, base_url=EDISCLOSURE_BASE_URL)
    reason = detect_block_reason(html)
    if response.is_error:
        reason = reason or f"http_status_{response.status_code}"
    elif not companies and reason is None:
        reason = "no_company_links"
    if ogrn is not None and companies:
        logger.debug("edisclosure_probe_ogrn_query", query=query, ogrn=ogrn)
    available = bool(companies) and reason is None
    probe = DisclosureProbe(
        query=query,
        available=available,
        http_status=response.status_code,
        reason=reason,
        companies=companies,
        page_bytes=len(response.content),
        page_title=page_title(html),
        source_url=url,
        checked_at=checked_at,
    )
    logger.info(
        "edisclosure_probe",
        query=query,
        available=probe.available,
        reason=probe.reason,
        companies=len(probe.companies),
        bytes=probe.page_bytes,
    )
    return probe


async def store_probe(
    session: AsyncSession,
    storage: FileStorage,
    probe: DisclosureProbe,
) -> None:
    """Сохранить JSON-снимок проверки в контур Raw (идемпотентно по SHA-256)."""
    await store_raw_document(
        session,
        storage,
        source=SOURCE_EDISCLOSURE_SEARCH,
        external_id=f"search:{probe.query}",
        content_type="application/json",
        payload=json_payload(source_url=probe.source_url, document=probe.as_payload()),
        fetched_at=probe.checked_at,
    )


def probe_from_payload(payload: object) -> DisclosureProbe | None:
    """Восстановить проверку из JSONB `raw_documents.raw_payload` (``None`` — мусор)."""
    if not isinstance(payload, Mapping):
        return None
    document = payload.get("document")
    if not isinstance(document, Mapping):
        return None
    available = document.get("available")
    checked_at = document.get("checked_at")
    query = document.get("query")
    if (
        not isinstance(available, bool)
        or not isinstance(checked_at, str)
        or not isinstance(query, str)
    ):
        return None
    raw_companies = document.get("companies")
    companies: list[DisclosureCompany] = []
    if isinstance(raw_companies, list):
        for item in raw_companies:
            if not isinstance(item, Mapping):
                continue
            company_id = item.get("company_id")
            name = item.get("name")
            url = item.get("url")
            if isinstance(company_id, int) and isinstance(name, str) and isinstance(url, str):
                companies.append(DisclosureCompany(company_id=company_id, name=name, url=url))
    try:
        parsed_at = datetime.fromisoformat(checked_at)
    except ValueError:
        return None
    status = document.get("http_status")
    reason = document.get("reason")
    title = document.get("page_title")
    page_bytes = document.get("page_bytes")
    source_url = document.get("source_url")
    return DisclosureProbe(
        query=query,
        available=available,
        http_status=status if isinstance(status, int) else None,
        reason=reason if isinstance(reason, str) else None,
        companies=tuple(companies),
        page_bytes=page_bytes if isinstance(page_bytes, int) else 0,
        page_title=title if isinstance(title, str) else None,
        source_url=source_url if isinstance(source_url, str) else EDISCLOSURE_SEARCH_URL,
        checked_at=parsed_at,
    )


__all__ = [
    "EDISCLOSURE_BASE_URL",
    "EDISCLOSURE_COMPANY_URL",
    "EDISCLOSURE_SEARCH_URL",
    "MAX_COMPANIES",
    "SOURCE_EDISCLOSURE_SEARCH",
    "DisclosureCompany",
    "DisclosureProbe",
    "build_search_url",
    "detect_block_reason",
    "page_title",
    "parse_search_page",
    "probe_company",
    "probe_from_payload",
    "store_probe",
]
