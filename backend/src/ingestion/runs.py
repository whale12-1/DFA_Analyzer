"""Журнал запусков синхронизации (`sync_runs`) и обвязка шага пайплайна.

Каждый шаг (`cbr`, `moex`, `metrics`) выполняется в **своей** транзакции:
ошибка одного источника не откатывает уже сохранённые данные другого, а сама
ошибка фиксируется строкой со статусом ``failed`` — её видно в
``GET /api/v1/meta/market``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.time import now_utc
from db.models.sync import SyncRun
from db.session import session_scope
from domain.types import MarketSource, SyncStatus

logger = structlog.get_logger(__name__)

SyncAction = Callable[[AsyncSession], Awaitable[int]]


@dataclass(frozen=True, slots=True)
class SyncStepResult:
    """Результат одного шага синхронизации."""

    source: str
    status: SyncStatus
    records_processed: int
    error_message: str | None = None

    @property
    def ok(self) -> bool:
        """Шаг завершился успешно."""
        return self.status is SyncStatus.SUCCESS


async def record_sync_run(
    session: AsyncSession,
    *,
    source: str,
    started_at: datetime,
    finished_at: datetime,
    status: SyncStatus,
    records_processed: int,
    error_message: str | None = None,
) -> None:
    """Записать строку журнала синхронизации."""
    session.add(
        SyncRun(
            source=source,
            started_at=started_at,
            finished_at=finished_at,
            status=status,
            records_processed=records_processed,
            error_message=error_message,
        )
    )


async def run_sync_step(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    source: MarketSource,
    action: SyncAction,
) -> SyncStepResult:
    """Выполнить шаг синхронизации и зафиксировать его итог в ``sync_runs``.

    Данные шага коммитятся только при успехе; при исключении транзакция
    откатывается, а факт ошибки пишется отдельной транзакцией.
    """
    started_at = now_utc()
    try:
        async with session_scope(session_factory) as session:
            records = await action(session)
            await record_sync_run(
                session,
                source=source.value,
                started_at=started_at,
                finished_at=now_utc(),
                status=SyncStatus.SUCCESS,
                records_processed=records,
            )
    except Exception as exc:
        logger.exception("sync_step_failed", source=source.value, error=type(exc).__name__)
        message = f"{type(exc).__name__}: {exc}"[:2000]
        async with session_scope(session_factory) as session:
            await record_sync_run(
                session,
                source=source.value,
                started_at=started_at,
                finished_at=now_utc(),
                status=SyncStatus.FAILED,
                records_processed=0,
                error_message=message,
            )
        return SyncStepResult(
            source=source.value,
            status=SyncStatus.FAILED,
            records_processed=0,
            error_message=message,
        )

    logger.info("sync_step_succeeded", source=source.value, records=records)
    return SyncStepResult(source=source.value, status=SyncStatus.SUCCESS, records_processed=records)
