"""`sync_runs` — журнал запусков синхронизации с внешними источниками.

Каждый шаг пайплайна (`cbr`, `moex`, `metrics`) пишет строку: когда начался,
когда закончился, сколько записей обработано и текст ошибки при неудаче.
API `/api/v1/meta/market` отдаёт последний статус по каждому источнику.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base, enum_column
from domain.types import SyncStatus


class SyncRun(Base):
    """Один запуск синхронизации источника рыночных данных."""

    __tablename__ = "sync_runs"
    __table_args__ = (
        Index("ix_sync_runs_source_started_at", "source", "started_at"),
        {"comment": "Журнал запусков синхронизации (ЦБ РФ, MOEX, пересчёт метрик)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(
        String(64), nullable=False, doc="Источник: cbr / moex / metrics"
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Начало запуска (UTC)"
    )
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, doc="Окончание запуска (UTC)"
    )
    status: Mapped[SyncStatus] = mapped_column(
        enum_column(SyncStatus, "sync_status", length=16),
        nullable=False,
        server_default=SyncStatus.RUNNING.value,
        doc="Статус запуска: running / success / failed",
    )
    records_processed: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", doc="Сколько записей обработано"
    )
    error_message: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Текст ошибки при неуспешном запуске"
    )
