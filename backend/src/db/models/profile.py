"""`issuer_profiles` — кэш краткой справки/истории компании (досье эмитента).

Публичный источник (Wikipedia REST API) и локальные отчёты эмитента читаются
редко, но нужны каждому анализу. Поэтому результат кэшируется в БД по ключу
``(issuer_inn, source)``: повторный запрос не ходит в сеть, а неудачная попытка
тоже сохраняется со статусом ``unavailable`` и причиной — чтобы не «долбить»
источник при каждом открытии карточки.

``source`` — ``wikipedia`` / ``issuer_report``; ``status`` — ``ok`` /
``missing`` / ``unavailable``. ``content_hash`` — SHA-256 сохранённого текста:
по нему видно, менялась ли справка.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base, BigIntPrimaryKeyMixin, TimestampMixin


class IssuerProfileRecord(TimestampMixin, BigIntPrimaryKeyMixin, Base):
    """Сохранённая краткая справка о компании в разрезе источника."""

    __tablename__ = "issuer_profiles"
    __table_args__ = (
        UniqueConstraint("issuer_inn", "source", name="uq_issuer_profiles_issuer_inn_source"),
        Index("ix_issuer_profiles_issuer_inn", "issuer_inn"),
        {"comment": "Кэш краткой справки/истории компании (досье эмитента)"},
    )

    issuer_inn: Mapped[str] = mapped_column(
        String(12),
        ForeignKey("issuers.inn", ondelete="CASCADE", name="fk_issuer_profiles_issuer_inn"),
        nullable=False,
        doc="ИНН эмитента (естественный ключ связи)",
    )
    source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        doc=(
            "Источник справки: wikipedia — публичная энциклопедия, "
            "issuer_report — загруженный отчёт"
        ),
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        doc=(
            "Статус: ok — справка есть, missing — данных не найдено, "
            "unavailable — источник недоступен"
        ),
    )
    title: Mapped[str | None] = mapped_column(
        String(512), nullable=True, doc="Заголовок страницы/документа"
    )
    summary: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Краткая сводка о компании (дословный текст источника)"
    )
    facts: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default="[]",
        doc="История/тезисы о компании: [{text, source}]",
    )
    source_url: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Ссылка на страницу источника"
    )
    content_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, doc="SHA-256 сохранённого текста (контроль изменений)"
    )
    reason: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Причина статуса missing/unavailable"
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Момент получения справки (UTC)"
    )
