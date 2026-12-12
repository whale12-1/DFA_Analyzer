"""`issue_reports` — кэш аналитических отчётов по выпускам ЦФА (этап 3В-3).

Отчёт по выпуску генерируется локальной LLM (Ollama) и стоит секунды, поэтому
он материализуется в БД, а не считается в каждом запросе. Ключ кэша —
``(issue_id, input_hash, prompt_version)``: ``input_hash`` — SHA-256
канонического JSON фактов выпуска (:func:`domain.analyst.compute_facts_hash`),
поэтому любое изменение исходных данных (рейтинг, БФО, симуляция, оговорки)
даёт новый отчёт, а неизменные факты читаются из кэша без вызова модели.

**Кэшируются только успешные ответы Ollama** (``source = "ollama"``).
Детерминированный отчёт по правилам (:func:`domain.analyst.build_fallback_report`)
используется, когда Ollama недоступна, отключена или вернула невалидный JSON, —
он отдаётся клиенту с ``fallback_reason``, но в таблицу **не пишется**: сбой
модели не должен «залипать» в кэше, следующий явный запрос генерации снова
попробует LLM. Запись выполняется upsert-ом, поэтому повторная генерация
(``force=true``) перезаписывает ``report_json``, ``model_name``,
``generation_ms`` и ``created_at``.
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


class IssueReport(Base):
    """Сгенерированный (LLM или fallback) отчёт по одному выпуску ЦФА."""

    __tablename__ = "issue_reports"
    __table_args__ = (
        UniqueConstraint(
            "issue_id",
            "input_hash",
            "prompt_version",
            name="uq_issue_reports_issue_id_input_hash_prompt_version",
        ),
        Index("ix_issue_reports_issue_id", "issue_id"),
        # Композитный индекс для «последний отчёт выпуска»: PostgreSQL читает
        # B-tree в обратном направлении, поэтому сортировка `created_at DESC`
        # использует индекс без отдельного DESC-выражения.
        Index("ix_issue_reports_issue_id_created_at", "issue_id", "created_at"),
        {"comment": "Кэш аналитических отчётов по выпускам ЦФА (Ollama / fallback)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    issue_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("dfa_issues.id", ondelete="CASCADE", name="fk_issue_reports_issue_id"),
        nullable=False,
        doc="Выпуск ЦФА",
    )
    input_hash: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        doc="SHA-256 канонического JSON фактов выпуска (ключ кэша)",
    )
    prompt_version: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        doc="Версия промпта и схемы отчёта (сейчас v1)",
    )
    source: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        doc="Источник отчёта: ollama — локальная LLM, fallback — детерминированные правила",
    )
    model_name: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        doc="Имя модели Ollama или детерминированного генератора",
    )
    report_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        doc="Структурированный отчёт: verdict, verdict_label, summary, pros, red_flags, checklist",
    )
    generation_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, doc="Время генерации отчёта, миллисекунды"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        doc="Момент генерации отчёта (UTC)",
    )
