"""Краткая справка о компании из открытого источника (Wikipedia REST API).

Модуль нужен только как **fallback**: если в загруженных PDF/карточках/аудите
истории компании недостаточно, досье пробует получить публичную сводку. Работа
идёт через общий :class:`ingestion.http.MarketHttpClient` — таймауты, повторы,
User-Agent и проверка TLS уже настроены там.

Правила:

* два запроса максимум: поиск страницы по названию и короткий summary;
* никаких выводов из отсутствия данных: если страница не найдена — статус
  ``missing``, если источник недоступен — ``unavailable`` с причиной;
* текст сохраняется дословно, а источник — URL страницы (в БД кэшируется
  сервисом досье, сам коннектор в БД не пишет).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Final, Literal
from urllib.parse import quote

import httpx

from core.config import Settings
from ingestion.http import HttpSettings, MarketHttpClient, MarketHttpError

__all__ = ["CompanyProfileError", "PublicCompanyProfile", "WikipediaCompanyProfileClient"]

WIKIPEDIA_SEARCH_URL: Final = "https://ru.wikipedia.org/w/rest.php/v1/search/page"
WIKIPEDIA_SUMMARY_URL: Final = "https://ru.wikipedia.org/api/rest_v1/page/summary/{title}"
#: Публичная справка не должна задерживать анализ: короткий таймаут.
DEFAULT_PROFILE_TIMEOUT_SECONDS: Final = 8.0
#: Минимальная длина осмысленной сводки.
MIN_SUMMARY_CHARS: Final = 80
#: Организационно-правовые формы и общие слова, не различающие компании.
_LEGAL_FORM_TOKENS: Final[frozenset[str]] = frozenset(
    {
        "пао",
        "ао",
        "ооо",
        "зао",
        "оао",
        "публичное",
        "акционерное",
        "общество",
        "корпорация",
        "компания",
        "группа",
        "холдинг",
    }
)
_TOKEN_RE: Final = re.compile(r"[a-zа-я0-9]+")
_COMPACT_RE: Final = re.compile(r"[^a-zа-я0-9]+")


def _name_tokens(value: str) -> tuple[str, ...]:
    """Значимые слова названия: без правовой формы, кавычек и коротких слов."""
    lowered = value.replace("ё", "е").replace("Ё", "Е").casefold()
    tokens = [
        token
        for token in _TOKEN_RE.findall(lowered)
        if len(token) >= 3 and token not in _LEGAL_FORM_TOKENS
    ]
    return tuple(dict.fromkeys(tokens))


def _is_relevant(query: str, *, title: str | None, text: str | None) -> bool:
    """Найденная страница действительно относится к запрошенной компании.

    Поиск Wikipedia может вернуть постороннюю статью по аббревиатуре (например,
    «СТГ» → «Ан-12»). Поэтому принимаем результат, только если значимое слово
    названия встречается в заголовке или тексте статьи.
    """
    tokens = _name_tokens(query)
    if not tokens:
        return False
    haystack = _COMPACT_RE.sub(
        "", f"{title or ''} {text or ''}".replace("ё", "е").replace("Ё", "Е").casefold()
    )
    if not haystack:
        return False
    return any(_COMPACT_RE.sub("", token) in haystack for token in tokens)


PublicCompanyProfileStatus = Literal["ok", "missing", "unavailable"]


class CompanyProfileError(RuntimeError):
    """Публичный источник справки вернул некорректные данные."""


@dataclass(frozen=True, slots=True)
class PublicCompanyProfile:
    """Результат запроса публичной справки (без записи в БД)."""

    status: PublicCompanyProfileStatus
    title: str | None = None
    summary: str | None = None
    source_url: str | None = None
    reason: str | None = None
    language: str = "ru"

    @property
    def has_content(self) -> bool:
        """Справка пригодна для досье."""
        return self.status == "ok" and bool(self.summary)


def _clean(value: object) -> str | None:
    """Строка без лишних пробелов (``None`` для не-строк и пустых значений)."""
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def _search_title(payload: object) -> tuple[str, str | None] | None:
    """Первый результат поиска: ``(title, description)`` или ``None``."""
    if not isinstance(payload, dict):
        return None
    pages = payload.get("pages")
    if not isinstance(pages, list):
        return None
    for item in pages:
        if not isinstance(item, dict):
            continue
        title = _clean(item.get("title"))
        if title is None:
            continue
        return title, _clean(item.get("description"))
    return None


def _summary_payload(payload: object) -> tuple[str | None, str | None, str | None]:
    """Извлечь ``(extract, title, source_url)`` из ответа summary."""
    if not isinstance(payload, dict):
        return None, None, None
    if payload.get("type") == "disambiguation":
        return None, None, None
    extract = _clean(payload.get("extract")) or _clean(payload.get("description"))
    title = _clean(payload.get("title"))
    urls = payload.get("content_urls")
    source_url: str | None = None
    if isinstance(urls, dict):
        desktop = urls.get("desktop")
        if isinstance(desktop, dict):
            source_url = _clean(desktop.get("page"))
    return extract, title, source_url


class WikipediaCompanyProfileClient:
    """Поиск короткой публичной справки о компании в русской Wikipedia."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = DEFAULT_PROFILE_TIMEOUT_SECONDS,
    ) -> None:
        http_settings = replace(
            HttpSettings.from_settings(settings),
            timeout_seconds=timeout_seconds,
        )
        self._http_settings = http_settings
        self._transport = transport

    def _client(self) -> MarketHttpClient:
        """HTTP-клиент с коротким таймаутом и подменяемым транспортом."""
        return MarketHttpClient(self._http_settings, transport=self._transport)

    async def lookup(
        self, queries: Sequence[str], *, inn: str | None = None
    ) -> PublicCompanyProfile:
        """Найти справку по очереди названий (``inn`` — для логов/трассировки)."""
        clean_queries = [item.strip() for item in queries if item and item.strip()]
        if not clean_queries:
            return PublicCompanyProfile(status="missing", reason="название компании не задано")
        client = self._client()
        try:
            for query in clean_queries:
                found = await self._lookup_one(client, query)
                if found is not None:
                    return found
        except MarketHttpError as exc:
            return PublicCompanyProfile(
                status="unavailable",
                reason=f"публичный источник недоступен: {exc}",
            )
        except ValueError as exc:
            return PublicCompanyProfile(
                status="unavailable",
                reason=f"публичный источник вернул некорректный ответ: {exc}",
            )
        finally:
            await client.aclose()
        suffix = f" (ИНН {inn})" if inn else ""
        return PublicCompanyProfile(
            status="missing",
            reason=f"страница компании не найдена{suffix}",
        )

    async def _lookup_one(
        self, client: MarketHttpClient, query: str
    ) -> PublicCompanyProfile | None:
        """Один запрос поиска + summary; ``None`` — перейти к следующему названию."""
        raw_search = await client.get_text(
            WIKIPEDIA_SEARCH_URL,
            params={"q": query, "limit": "1"},
        )
        search = _search_title(json.loads(raw_search))
        if search is None:
            return None
        title, description = search
        raw_summary = await client.get_text(
            WIKIPEDIA_SUMMARY_URL.format(title=quote(title, safe="")),
        )
        extract, resolved_title, source_url = _summary_payload(json.loads(raw_summary))
        summary = extract or description
        if summary is None or len(summary) < MIN_SUMMARY_CHARS:
            return None
        if not _is_relevant(
            query,
            title=resolved_title or title,
            text=f"{description or ''} {summary}",
        ):
            return None
        return PublicCompanyProfile(
            status="ok",
            title=resolved_title or title,
            summary=summary,
            source_url=source_url or f"https://ru.wikipedia.org/wiki/{quote(title, safe='')}",
        )
