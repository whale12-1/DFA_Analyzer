"""Публичные источники анонсов размещений ЦФА (этап 6.1).

Модуль собирает ранние анонсы из Telegram-каналов (`t.me/s/<channel>`) и
RSS/Atom-лент, детерминированно разбирает их в `domain.upcoming` и пишет в
`placement_announcements`. Без LLM, без антибот-обходов, идемпотентно.
"""

from __future__ import annotations

from ingestion.announcements.collect import (
    SourceReport,
    SyncUpcomingReport,
    sync_upcoming,
)
from ingestion.announcements.models import AnnouncementSourceError, RawPost

__all__ = [
    "AnnouncementSourceError",
    "RawPost",
    "SourceReport",
    "SyncUpcomingReport",
    "sync_upcoming",
]
