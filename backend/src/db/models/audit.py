"""`issuer_audits` — кэш ИИ-аудита свежих отчётов эмитента (этап 5.2).

Аудит строится по вырезке целевых разделов финансового отчёта (аудиторское
заключение, *going concern*, кредиты и ковенанты, связанные стороны,
поручительства, события после отчётной даты) и генерируется локальной LLM
Ollama. Генерация стоит секунды, поэтому результат материализуется.

Ключ кэша — ``(issuer_id, source_doc_hash, prompt_version)``:
``source_doc_hash`` — SHA-256 исходного документа отчёта (PDF/текст), то есть
повторный прогон по тому же файлу читает результат из БД без вызова модели, а
новый отчёт (другой файл) даёт новую строку. Кэшируются только успешные ответы
Ollama; детерминированный fallback отдаётся клиенту с ``fallback_reason`` и не
пишется, чтобы сбой модели не «залипал».
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base


class IssuerAudit(Base):
    """Сгенерированный (LLM или fallback) ИИ-аудит отчёта эмитента."""

    __tablename__ = "issuer_audits"
    __table_args__ = (
        UniqueConstraint(
            "issuer_id",
            "source_doc_hash",
            "prompt_version",
            name="uq_issuer_audits_issuer_id_source_doc_hash_prompt_version",
        ),
        Index("ix_issuer_audits_issuer_id", "issuer_id"),
        Index("ix_issuer_audits_issuer_id_created_at", "issuer_id", "created_at"),
        {"comment": "Кэш ИИ-аудита финансовых отчётов эмитентов (Ollama / fallback)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    issuer_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("issuers.id", ondelete="CASCADE", name="fk_issuer_audits_issuer_id"),
        nullable=False,
        doc="Эмитент",
    )
    source_kind: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        doc="Тип источника: local_pdf / local_text / girbo_excerpt / disclosure_pdf",
    )
    source_name: Mapped[str] = mapped_column(
        String(512), nullable=False, doc="Имя файла или адрес исходного отчёта"
    )
    period_key: Mapped[str] = mapped_column(
        String(32), nullable=False, doc="Период отчётности, например 2025 или 2025-Q3"
    )
    source_doc_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        doc="SHA-256 исходного документа отчёта (часть ключа кэша)",
    )
    prompt_version: Mapped[str] = mapped_column(
        String(16), nullable=False, doc="Версия промпта и схемы аудита (сейчас v1)"
    )
    source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        doc="Источник аудита: ollama — локальная LLM, fallback — детерминированные правила",
    )
    model_name: Mapped[str] = mapped_column(
        String(128), nullable=False, doc="Имя модели Ollama или детерминированного генератора"
    )
    risk_level: Mapped[str] = mapped_column(
        String(16), nullable=False, doc="Уровень риска аудита: low / medium / high / unknown"
    )
    audit_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        doc="JSONB: report (риски и цитаты), fragments (разделы/страницы), sections",
    )
    fragments_count: Mapped[int] = mapped_column(
        Integer, nullable=False, doc="Сколько фрагментов отчёта передано модели"
    )
    generation_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, doc="Время генерации аудита, миллисекунды"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        doc="Момент генерации аудита (UTC)",
    )
