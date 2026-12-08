"""`raw_documents` — слой сырых данных (Raw).

Строго отделён от нормализованных аналитических таблиц: здесь хранится то, что
реально отдал источник (JSON-ответ API, HTML/PDF-выгрузка), вместе с sha256 и
путём в файловом хранилище. Повторный запуск скрапера с тем же содержимым
не создаёт дубликат (unique по source + external_id + sha256).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base, TimestampMixin


class RawDocument(TimestampMixin, Base):
    """Неизменяемый снимок ответа источника."""

    __tablename__ = "raw_documents"
    __table_args__ = (
        UniqueConstraint(
            "source", "external_id", "sha256", name="uq_raw_documents_source_external_sha"
        ),
        Index("ix_raw_documents_fetched_at", "fetched_at"),
        Index("ix_raw_documents_source_external_id", "source", "external_id"),
        {"comment": "Сырые документы источников (ОИС, ЕГРЮЛ, Мосбиржа, ГИР БО)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(
        String(64), nullable=False, doc="Идентификатор источника, например ois_atomize"
    )
    external_id: Mapped[str] = mapped_column(
        String(256), nullable=False, doc="Идентификатор документа в источнике"
    )
    sha256: Mapped[str] = mapped_column(
        String(64), nullable=False, doc="SHA-256 сырого тела документа"
    )
    storage_path: Mapped[str] = mapped_column(
        String(512), nullable=False, doc="Путь/URI объекта в FileStorage"
    )
    content_type: Mapped[str] = mapped_column(
        String(128), nullable=False, server_default="application/json"
    )
    raw_payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, doc="Денормализованный снимок ответа источника"
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Момент получения данных (UTC)"
    )
