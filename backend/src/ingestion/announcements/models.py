"""Модели источников радара скорых размещений (этап 6.1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from domain.types import AnnouncementSourceKind

if TYPE_CHECKING:
    from domain.upcoming import ParsedAnnouncement


@dataclass(frozen=True, slots=True)
class RawPost:
    """Публикация источника до разбора (пост канала или новость ленты).

    ``parsed`` — уже структурированный разбор для источников, которые отдают
    готовые поля (Cbonds JSON): конвейер не разбирает синтетический текст заново.
    """

    source_kind: AnnouncementSourceKind
    #: Идентификатор источника: ``tg:cfa_rf``, ``rss:www.cbr.ru``.
    source_name: str
    #: ID публикации в источнике (номер поста или guid новости).
    external_id: str
    source_url: str | None
    published_at: datetime | None
    text: str
    parsed: ParsedAnnouncement | None = None


class AnnouncementSourceError(RuntimeError):
    """Источник недоступен: HTTP-ошибка, таймаут или неожиданный формат.

    Сообщение пригодно для журнала ``sync_runs`` и блока ``sources_status``:
    ``status`` — машинный код (``http_error`` / ``parse_error`` /
    ``unavailable``), ``code`` — HTTP-статус, если он известен.
    """

    def __init__(self, message: str, *, status: str, code: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


__all__ = ["AnnouncementSourceError", "RawPost"]
