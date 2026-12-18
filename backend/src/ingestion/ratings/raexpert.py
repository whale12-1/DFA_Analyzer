"""Коннектор реестра рейтингов «Эксперт РА» (`raexpert.ru`).

Источник — публичная база компаний и карточки с историей рейтинговых действий.
Поиск по ИНН агентство не поддерживает, поэтому порядок такой:

1. ``GET /database/companies/`` — форма поиска компании; в разметке лежит
   ``CSRFToken`` (нужен и для POST, и для сессии);
2. ``POST /database/companies/`` (``search_company=<название>``) — список
   одноимённых компаний со ссылками ``/database/companies/<slug>``;
3. ``GET /database/companies/<slug>`` — карточка: реквизиты (**ИНН**) и таблица
   ``object-rating-table`` с историей присвоения рейтинга (национальная шкала,
   прогноз, дата).

Сопоставление с нашими эмитентами — **строго по ИНН из карточки**: название
используется только как способ добраться до карточки (см. `domain.names`).
Рейтинг из карточки, у которой ИНН не совпал, не сохраняется.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from datetime import date
from typing import Final
from urllib.parse import urlencode, urljoin

import structlog
from bs4 import BeautifulSoup

from domain.names import company_names_match
from domain.ratings import (
    is_rating_code,
    is_withdrawn_marker,
    normalize_outlook,
    normalize_rating_code,
)
from ingestion.html import normalize_whitespace
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.ratings.base import AGENCY_RAEXPERT, RatingParseError, RatingRecord

logger = structlog.get_logger(__name__)

RAEX_BASE_URL: Final = "https://raexpert.ru"
#: База компаний: страница поиска и POST-поиска (нужен CSRF-токен).
RAEX_COMPANIES_URL: Final = f"{RAEX_BASE_URL}/database/companies/"

_CSRF_RE: Final = re.compile(r'name="CSRFToken" value="([^"]+)"')
_INN_RE: Final = re.compile(r"ИНН\s*(\d{10}|\d{12})")
_COMPANY_HREF_RE: Final = re.compile(r"^(?:https?://raexpert\.ru)?/database/companies/[^/?#]+/?$")
_DATE_RE: Final = re.compile(r"\b(\d{2})\.(\d{2})\.(\d{4})\b")
_TABLE_CLASS: Final = "object-rating-table"
_ESG_CLASS_MARKER: Final = "-rating-esg"
#: Разделители внутри ячейки «Объект» и строки истории рейтинга.
_SPLIT_RE: Final = re.compile(r"[,;]")


@dataclass(frozen=True, slots=True)
class RaexCompany:
    """Компания из результата поиска «Эксперт РА»."""

    title: str
    url: str


@dataclass(frozen=True, slots=True)
class RaexRating:
    """Рейтинговое действие из истории присвоения."""

    rating: str
    outlook: str | None
    rating_date: date | None
    is_withdrawn: bool


@dataclass(frozen=True, slots=True)
class RaexCard:
    """Карточка компании: реквизиты и история рейтингов по национальной шкале."""

    url: str
    inn: str | None
    ratings: tuple[RaexRating, ...]

    @property
    def latest(self) -> RaexRating | None:
        """Актуальный рейтинг (с учётом отзыва — см. `select_rating`)."""
        return select_rating(self)


def companies_url() -> str:
    """Адрес базы компаний (источник CSRF-токена)."""
    return RAEX_COMPANIES_URL


def extract_csrf_token(html: str) -> str | None:
    """Достать ``CSRFToken`` из формы поиска компаний (``None`` — не найден)."""
    match = _CSRF_RE.search(html)
    return match.group(1) if match else None


def parse_company_candidates(html: str) -> tuple[RaexCompany, ...]:
    """Разобрать результаты поиска компаний (ссылки ``/database/companies/<slug>``)."""
    soup = BeautifulSoup(html, "lxml")
    found: dict[str, RaexCompany] = {}
    for anchor in soup.find_all("a", href=True):
        href = anchor.get("href")
        if not isinstance(href, str) or not _COMPANY_HREF_RE.match(href):
            continue
        url = urljoin(RAEX_BASE_URL, href)
        title = normalize_whitespace(anchor.get_text(" "))
        if not title or url in found:
            continue
        found[url] = RaexCompany(title=title, url=url)
    return tuple(found.values())


def candidate_matches(company: RaexCompany, *names: str | None) -> bool:
    """Компания из поиска может быть нашим эмитентом (сверка наименований).

    Отсекает заведомо чужие карточки (``ООО «СОВКОМБАНК ЛИЗИНГ»`` при поиске
    «Совкомбанк») до лишних запросов; окончательное решение принимается по ИНН.
    """
    return any(name and company_names_match(company.title, name) for name in names)


def _parse_date(value: str) -> date | None:
    """Дата ``dd.mm.yyyy`` → `date` (``None`` — формат не распознан)."""
    match = _DATE_RE.search(value)
    if match is None:
        return None
    day, month, year = (int(part) for part in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _first_code(value: str) -> str | None:
    """Первый код рейтинга в тексте ячейки (``ruAA ruAA, Стабильный`` → ``ruAA``)."""
    for chunk in _SPLIT_RE.split(value):
        for token in chunk.split():
            candidate = normalize_rating_code(token)
            if candidate and is_rating_code(candidate):
                return candidate
    return None


def _rating_table(soup: BeautifulSoup) -> object | None:
    """Найти таблицу истории рейтинга по национальной шкале (не ESG)."""
    for table in soup.find_all("table"):
        classes = [str(name) for name in (table.get("class") or [])]
        if _TABLE_CLASS not in classes:
            continue
        if any(_ESG_CLASS_MARKER in name for name in classes):
            continue
        return table
    return None


def parse_company_card(html: str, *, url: str = "") -> RaexCard:
    """Разобрать карточку компании «Эксперт РА».

    Компания может быть в базе агентства **без** рейтинга: тогда таблицы
    рейтингов на странице нет, но реквизиты (ИНН) есть — это «нет рейтинга»,
    а не ошибка. Ошибкой считается страница, которая вообще не похожа на
    карточку компании (нет ни таблицы, ни ИНН): значит, вёрстка источника
    изменилась, и молча возвращать «нет рейтинга» нельзя.

    :raises RatingParseError: страница не является карточкой компании.
    """
    soup = BeautifulSoup(html, "lxml")
    inn_match = _INN_RE.search(soup.get_text(" "))
    table = _rating_table(soup)
    if table is None:
        if inn_match is None:
            msg = f"Эксперт РА: {url or '(без адреса)'} не похожа на карточку компании"
            raise RatingParseError(msg)
        return RaexCard(url=url, inn=inn_match.group(1), ratings=())

    ratings: list[RaexRating] = []
    rows = table.find_all("tr")  # type: ignore[attr-defined]
    for row in rows:
        cells = [normalize_whitespace(cell.get_text(" ")) for cell in row.find_all(["td", "th"])]
        if not cells:
            continue
        raw = cells[0]
        code = _first_code(raw)
        withdrawn = is_withdrawn_marker(raw)
        outlook_cell = cells[1] if len(cells) > 1 else ""
        outlook = None if outlook_cell in {"", "—", "-"} else normalize_outlook(outlook_cell)
        rating_date = _parse_date(cells[-1]) or _parse_date(raw)
        if code is None and not withdrawn:
            continue
        ratings.append(
            RaexRating(
                rating=code or "",
                outlook=None if withdrawn else outlook,
                rating_date=rating_date,
                is_withdrawn=withdrawn,
            )
        )
    return RaexCard(
        url=url,
        inn=inn_match.group(1) if inn_match else None,
        ratings=tuple(ratings),
    )


def select_rating(card: RaexCard) -> RaexRating | None:
    """Выбрать актуальный рейтинг из истории (строки идут от новых к старым).

    Отзыв рейтинга — отдельное действие: код рейтинга при отзыве не публикуется,
    поэтому берётся последний присвоенный код, а признак отзыва и дата действия —
    из самой свежей строки.
    """
    if not card.ratings:
        return None
    newest = card.ratings[0]
    if not newest.is_withdrawn and newest.rating:
        return newest
    previous = next((row for row in card.ratings if row.rating), None)
    if previous is None:
        return None
    return RaexRating(
        rating=previous.rating,
        outlook=None,
        rating_date=newest.rating_date or previous.rating_date,
        is_withdrawn=True,
    )


def to_record(card: RaexCard, *, subject: str | None = None) -> RatingRecord | None:
    """Собрать нормализованный рейтинг из карточки (``None`` — рейтинга нет)."""
    rating = card.latest
    if rating is None or not rating.rating:
        return None
    return RatingRecord(
        agency=AGENCY_RAEXPERT,
        rating=rating.rating,
        outlook=rating.outlook,
        rating_date=rating.rating_date,
        is_withdrawn=rating.is_withdrawn,
        source_url=card.url,
        subject=subject,
    )


async def fetch_csrf_token(
    client: MarketHttpClient,
    *,
    attempts: int = 3,
    retry_delay_seconds: float = 2.0,
) -> tuple[str | None, str]:
    """Загрузить страницу поиска компаний и вернуть ``(CSRF-токен, HTML)``.

    Стартовая страница `/database/companies/` периодически даёт короткие
    транзиентные обрывы соединения (~15–20 с): внешний backoff защищает от
    пустого прогона всего агентства.
    """
    total = max(1, attempts)
    last_exc: MarketHttpError | None = None
    for attempt in range(1, total + 1):
        try:
            html = await client.get_text(RAEX_COMPANIES_URL)
            return extract_csrf_token(html), html
        except MarketHttpError as exc:
            last_exc = exc
            if attempt >= total:
                break
            wait = retry_delay_seconds * attempt
            logger.warning(
                "raexpert_start_page_retry",
                attempt=attempt,
                attempts=total,
                wait_seconds=wait,
                detail=str(exc)[:200],
            )
            await asyncio.sleep(wait)
    assert last_exc is not None
    raise last_exc


async def search_companies(
    client: MarketHttpClient,
    *,
    query: str,
    token: str | None,
) -> tuple[tuple[RaexCompany, ...], str]:
    """Найти компании по названию (POST формы поиска).

    :returns: ``(кандидаты, HTML страницы результатов)`` — HTML нужен контуру Raw.
    """
    body = urlencode({"CSRFToken": token or "", "search_company": query, "button": ""})
    html = await client.post_text(
        RAEX_COMPANIES_URL,
        content=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": RAEX_COMPANIES_URL,
        },
    )
    return parse_company_candidates(html), html


async def fetch_company_card(client: MarketHttpClient, *, url: str) -> tuple[RaexCard, str]:
    """Загрузить карточку компании (``url`` — абсолютный адрес из результатов поиска)."""
    html = await client.get_text(url)
    return parse_company_card(html, url=url), html


__all__ = [
    "RAEX_BASE_URL",
    "RAEX_COMPANIES_URL",
    "RaexCard",
    "RaexCompany",
    "RaexRating",
    "candidate_matches",
    "companies_url",
    "extract_csrf_token",
    "fetch_company_card",
    "fetch_csrf_token",
    "parse_company_candidates",
    "parse_company_card",
    "search_companies",
    "select_rating",
    "to_record",
]
