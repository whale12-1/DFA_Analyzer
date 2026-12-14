"""Юнит-тесты источников радара: Telegram HTML и RSS/Atom (без сети).

Проверяются разбор реальной разметки веб-превью `t.me/s/<channel>`, RSS 2.0 и
Atom, а также честная обработка ошибок источника: 403, 404, таймаут и
не-RSS ответ превращаются в :class:`AnnouncementSourceError` со статусом,
а не в исключение транспорта.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest

from ingestion.announcements.models import AnnouncementSourceError
from ingestion.announcements.rss import fetch_feed, parse_feed, source_name
from ingestion.announcements.telegram import fetch_channel, parse_channel_page
from ingestion.http import MarketHttpClient, MarketHttpError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


@dataclass(frozen=True)
class _FakeResponse:
    """Минимальный ответ источника для `MarketHttpClient.get_response`."""

    status_code: int
    text: str
    headers: Mapping[str, str]


class _FakeClient:
    """Заглушка HTTP-клиента: отдаёт заданный ответ или выбрасывает ошибку."""

    def __init__(self, response: _FakeResponse | Exception) -> None:
        self._response = response
        self.urls: list[str] = []

    async def get_response(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        raise_for_status: bool = True,
    ) -> _FakeResponse:
        """Вернуть предустановленный ответ (или выбросить транспортную ошибку)."""
        _ = (params, headers, raise_for_status)
        self.urls.append(url)
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _client(response: _FakeResponse | Exception) -> MarketHttpClient:
    return cast(MarketHttpClient, _FakeClient(response))


def test_parse_telegram_page_keeps_text_posts_newest_first() -> None:
    posts = parse_channel_page(_fixture("telegram_cfa_rf_page.html"), "cfa_rf")

    assert [post.external_id for post in posts] == ["2097", "2092"]
    assert all(post.source_name == "tg:cfa_rf" for post in posts)
    assert posts[0].source_url == "https://t.me/cfa_rf/2097"
    assert posts[1].published_at == datetime(2026, 12, 5, 15, 54, tzinfo=UTC)
    assert "22,5 % годовых" in posts[1].text


async def test_fetch_channel_respects_limit() -> None:
    client = _client(_FakeResponse(200, _fixture("telegram_cfa_rf_page.html"), {}))

    posts = await fetch_channel(client, "cfa_rf", limit=1)

    assert len(posts) == 1
    assert posts[0].external_id == "2097"


async def test_fetch_channel_reports_http_403() -> None:
    client = _client(_FakeResponse(403, "Forbidden", {}))

    with pytest.raises(AnnouncementSourceError) as error:
        await fetch_channel(client, "cfa_rf", limit=10)

    assert error.value.status == "http_error"
    assert error.value.code == 403


async def test_fetch_channel_reports_transport_error() -> None:
    client = _client(MarketHttpError("timeout after 25s"))

    with pytest.raises(AnnouncementSourceError) as error:
        await fetch_channel(client, "cfa_rf", limit=10)

    assert error.value.status == "unavailable"


def test_parse_rss_items_and_dates() -> None:
    posts = parse_feed(_fixture("rss_cbr_news.xml"), feed_url="https://www.cbr.ru/rss/RssNews")

    assert [post.external_id for post in posts] == [
        "https://www.cbr.ru/press/event/?id=1",
        "https://www.cbr.ru/press/event/?id=2",
    ]
    assert posts[0].source_name == "rss:cbr.ru/RssNews"
    assert posts[0].published_at == datetime(2026, 12, 13, 7, 0, tzinfo=UTC)
    # HTML из description вырезан, текст сохранён.
    assert "<p>" not in posts[0].text
    assert "ЦФА" in posts[0].text


def test_parse_atom_feed() -> None:
    posts = parse_feed(_fixture("rss_atom_interfax.xml"), feed_url="https://www.interfax.ru/rss")

    assert len(posts) == 1
    assert posts[0].external_id == "urn:interfax:2026:12:14:001"
    assert posts[0].source_url == "https://www.interfax.ru/business/1001"
    assert posts[0].published_at == datetime(2026, 12, 14, 5, 30, tzinfo=UTC)
    assert "КС + 3%" in posts[0].text


def test_rss_source_names_distinguish_feeds_on_one_host() -> None:
    first = source_name("https://www.cbr.ru/rss/RssNews")
    second = source_name("https://www.cbr.ru/rss/eventrss")

    assert first == "rss:cbr.ru/RssNews"
    assert second == "rss:cbr.ru/eventrss"
    assert first != second


async def test_fetch_feed_reports_non_rss_body() -> None:
    client = _client(_FakeResponse(200, "<!DOCTYPE html><html></html>", {}))

    with pytest.raises(AnnouncementSourceError) as error:
        await fetch_feed(client, "https://tokeon.ru/rss", limit=10)

    assert error.value.status == "parse_error"


async def test_fetch_feed_reports_http_404() -> None:
    client = _client(_FakeResponse(404, "Not Found", {}))

    with pytest.raises(AnnouncementSourceError) as error:
        await fetch_feed(client, "https://www.rbc.ru/rss/news", limit=10)

    assert error.value.status == "http_error"
    assert error.value.code == 404
