"""Публичные Telegram-каналы как источник анонсов ЦФА (веб-превью `t.me/s/`).

Канал читается без авторизации через HTML-страницу `https://t.me/s/<channel>`
(та же техника, что у коннектора А-Токена, но здесь нужен текст постов, а не
ссылки на документы). Один пост = один `RawPost`; дедупликация — по номеру
поста внутри канала.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Final

from bs4 import BeautifulSoup

from core.time import ensure_utc
from domain.types import AnnouncementSourceKind
from ingestion.announcements.models import AnnouncementSourceError, RawPost
from ingestion.http import MarketHttpClient, MarketHttpError

TELEGRAM_WEB_BASE: Final = "https://t.me/s"
TELEGRAM_POST_BASE: Final = "https://t.me"

_POST_ID_RE: Final = re.compile(r"(\d+)\s*$")
#: Сообщение веб-превью.
_MESSAGE_SELECTOR: Final = ".tgme_widget_message"
_TEXT_SELECTOR: Final = ".tgme_widget_message_text"


def source_name(channel: str) -> str:
    """Идентификатор источника в БД и `sync_runs`: ``tg:cfa_rf``."""
    return f"tg:{channel.strip().lstrip('@')}"


def channel_url(channel: str) -> str:
    """Адрес публичного веб-превью канала."""
    return f"{TELEGRAM_WEB_BASE}/{channel.strip().lstrip('@')}"


def post_id_from_data_post(value: object) -> int | None:
    """Номер поста из ``data-post="CFA_RF/2101"`` (``None`` — разметка иная)."""
    if not isinstance(value, str):
        return None
    match = _POST_ID_RE.search(value)
    return int(match.group(1)) if match is not None else None


def parse_channel_page(html: str, channel: str) -> tuple[RawPost, ...]:
    """Разобрать страницу веб-превью в публикации (сначала свежие).

    Посты без текста (только картинка) пропускаются: разбирать нечего.
    """
    soup = BeautifulSoup(html, "lxml")
    name = source_name(channel)
    posts: list[RawPost] = []
    for message in soup.select(_MESSAGE_SELECTOR):
        post_id = post_id_from_data_post(message.get("data-post"))
        if post_id is None:
            continue
        text_node = message.select_one(_TEXT_SELECTOR)
        text = text_node.get_text("\n", strip=True) if text_node is not None else ""
        if not text:
            continue
        time_node = message.select_one("time[datetime]")
        published_at: datetime | None = None
        if time_node is not None:
            raw_date = time_node.get("datetime")
            if isinstance(raw_date, str):
                try:
                    published_at = ensure_utc(
                        datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                    )
                except ValueError:
                    published_at = None
        posts.append(
            RawPost(
                source_kind=AnnouncementSourceKind.TELEGRAM,
                source_name=name,
                external_id=str(post_id),
                source_url=f"{TELEGRAM_POST_BASE}/{channel.strip().lstrip('@')}/{post_id}",
                published_at=published_at,
                text=text,
            )
        )
    posts.sort(key=lambda post: post.external_id, reverse=True)
    return tuple(posts)


async def fetch_channel(
    client: MarketHttpClient,
    channel: str,
    *,
    limit: int,
) -> tuple[RawPost, ...]:
    """Забрать последние ``limit`` постов канала (без антибот-обхода).

    :raises AnnouncementSourceError: источник ответил не 2xx или сеть недоступна.
    """
    url = channel_url(channel)
    try:
        response = await client.get_response(url, raise_for_status=False)
    except MarketHttpError as exc:
        raise AnnouncementSourceError(str(exc)[:300], status="unavailable") from exc
    if response.status_code != 200:
        raise AnnouncementSourceError(
            f"GET {url} -> HTTP {response.status_code}",
            status="http_error",
            code=response.status_code,
        )
    posts = parse_channel_page(response.text, channel)
    return posts[:limit] if limit > 0 else posts


__all__ = [
    "channel_url",
    "fetch_channel",
    "parse_channel_page",
    "post_id_from_data_post",
    "source_name",
]
