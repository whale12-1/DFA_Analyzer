"""RSS/Atom-ленты как источник новостей о размещениях ЦФА (этап 6.1).

Лёгкий адаптер на стандартной библиотеке (`xml.etree.ElementTree`): поддерживает
RSS 2.0 и Atom, вытаскивает заголовок, адрес, дату публикации и текстовый
сниппет. Сеть — через общий `MarketHttpClient` (таймауты, ретраи, TLS).

Ленты ОИС в природе отсутствуют (`tokeon.ru/rss`, `cfahub.ru/rss` отдают HTML
SPA), поэтому по умолчанию опрашиваются ленты регулятора и финансовых СМИ:
ЦБ РФ и Интерфакс. Ответ 403/404 честно фиксируется как ошибка источника
(:class:`AnnouncementSourceError`), а не «пустая лента».
"""

from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from datetime import datetime
from email.utils import parsedate_to_datetime
from html import unescape
from typing import Final
from urllib.parse import urljoin, urlsplit

from core.time import ensure_utc
from domain.types import AnnouncementSourceKind
from ingestion.announcements.models import AnnouncementSourceError, RawPost
from ingestion.http import MarketHttpClient, MarketHttpError

#: Префикс идентификатора источника RSS (`rss:www.cbr.ru`).
SOURCE_PREFIX: Final = "rss"

_TAG_RE: Final = re.compile(r"<[^>]+>")
_SPACES_RE: Final = re.compile(r"[\s\u00a0]+")


def feed_host(url: str) -> str:
    """Хост ленты без ``www.`` — короткий идентификатор источника."""
    host = (urlsplit(url).hostname or url).casefold()
    return host[4:] if host.startswith("www.") else host


def _feed_path(url: str) -> str:
    """Последний значимый сегмент пути ленты (``RssNews``, ``rss.asp`` → ``rss``)."""
    path = urlsplit(url).path.strip("/")
    if not path:
        return ""
    segment = path.rsplit("/", 1)[-1]
    return segment.rsplit(".", 1)[0] if "." in segment else segment


def source_name(feed_url: str) -> str:
    """Идентификатор источника в БД и `sync_runs`: ``rss:cbr.ru/RssNews``.

    Путь нужен, потому что на одном хосте может быть несколько лент
    (``cbr.ru/rss/RssNews`` и ``cbr.ru/rss/eventrss``): без него ключ
    дедупликации ``(source_name, external_id)`` склеил бы разные источники.
    """
    path = _feed_path(feed_url)
    base = f"{SOURCE_PREFIX}:{feed_host(feed_url)}"
    return f"{base}/{path}"[:64] if path else base


def _local(tag: str) -> str:
    """Локальное имя тега без пространства имён."""
    return tag.rsplit("}", 1)[-1]


def _child_text(node: ET.Element, names: tuple[str, ...]) -> str | None:
    """Текст первого дочернего элемента с одним из имён (без namespace)."""
    for child in node:
        if _local(child.tag) in names and child.text:
            cleaned = child.text.strip()
            if cleaned:
                return cleaned
    return None


def _strip_html(value: str | None) -> str:
    """Убрать HTML-теги и лишние пробелы из описания новости."""
    if not value:
        return ""
    return _SPACES_RE.sub(" ", unescape(_TAG_RE.sub(" ", value))).strip()


def _parse_date(value: str | None) -> datetime | None:
    """Дата публикации: RFC-822 (RSS) или ISO-8601 (Atom)."""
    if not value:
        return None
    cleaned = value.strip()
    try:
        return ensure_utc(parsedate_to_datetime(cleaned))
    except (TypeError, ValueError):
        pass
    try:
        parsed = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return ensure_utc(parsed)


def _atom_link(node: ET.Element) -> str | None:
    """Адрес записи Atom: ``<link rel="alternate" href="…">``."""
    for child in node:
        if _local(child.tag) != "link":
            continue
        href = child.get("href")
        if href:
            return href.strip()
    return None


def _external_id(*candidates: str | None) -> str:
    """Стабильный ID публикации: guid/id/адрес, иначе SHA-256 заголовка и даты."""
    for candidate in candidates:
        if candidate and candidate.strip():
            return candidate.strip()[:200]
    joined = "|".join(value or "" for value in candidates)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:32]


def parse_feed(xml_text: str, *, feed_url: str) -> tuple[RawPost, ...]:
    """Разобрать RSS 2.0 или Atom в публикации (сначала свежие).

    :raises AnnouncementSourceError: XML не разобран (не RSS/Atom) или пуст.
    """
    try:
        root = ET.fromstring(xml_text)  # noqa: S314 - публичные ленты, DTD не нужен
    except ET.ParseError as exc:
        raise AnnouncementSourceError(
            f"лента {feed_url} не является RSS/Atom: {exc}", status="parse_error"
        ) from exc

    name = source_name(feed_url)
    is_atom = _local(root.tag) == "feed"
    if is_atom:
        entries = [child for child in root if _local(child.tag) == "entry"]
    else:
        channel = next((child for child in root if _local(child.tag) == "channel"), root)
        entries = [child for child in channel if _local(child.tag) == "item"]
    if not entries:
        raise AnnouncementSourceError(f"в ленте {feed_url} нет записей", status="parse_error")

    posts: list[RawPost] = []
    for entry in entries:
        title = _child_text(entry, ("title",)) or ""
        if is_atom:
            link = _atom_link(entry)
            guid = _child_text(entry, ("id",))
            published = _parse_date(_child_text(entry, ("published", "updated")))
            summary = _strip_html(_child_text(entry, ("summary", "content")))
        else:
            link = _child_text(entry, ("link",))
            guid = _child_text(entry, ("guid",))
            published = _parse_date(_child_text(entry, ("pubDate",)))
            summary = _strip_html(_child_text(entry, ("description",)))
        resolved_link = urljoin(feed_url, link) if link else None
        text = "\n".join(part for part in (title.strip(), summary) if part)
        if not text:
            continue
        posts.append(
            RawPost(
                source_kind=AnnouncementSourceKind.RSS,
                source_name=name,
                external_id=_external_id(guid, resolved_link, title),
                source_url=resolved_link,
                published_at=published,
                text=text,
            )
        )
    posts.sort(
        key=lambda post: (post.published_at is not None, post.published_at or datetime.min),
        reverse=True,
    )
    return tuple(posts)


async def fetch_feed(
    client: MarketHttpClient,
    url: str,
    *,
    limit: int,
) -> tuple[RawPost, ...]:
    """Забрать и разобрать ленту (не более ``limit`` публикаций).

    :raises AnnouncementSourceError: HTTP-ошибка, таймаут или не-RSS ответ.
    """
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
    posts = parse_feed(response.text, feed_url=url)
    return posts[:limit] if limit > 0 else posts


__all__ = ["feed_host", "fetch_feed", "parse_feed", "source_name"]
