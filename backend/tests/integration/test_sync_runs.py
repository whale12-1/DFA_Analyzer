"""Интеграционные тесты журнала синхронизаций (`sync_runs`)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from db.models import SyncRun
from domain.types import MarketSource, SyncStatus
from ingestion.http import MarketHttpError
from ingestion.runs import run_sync_step


async def test_step_success_is_recorded(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def action(session: AsyncSession) -> int:
        _ = session
        return 7

    result = await run_sync_step(session_factory, source=MarketSource.CBR, action=action)

    async with session_factory() as session:
        rows = list(await session.scalars(select(SyncRun)))
    assert result.ok is True
    assert result.records_processed == 7
    assert len(rows) == 1
    assert rows[0].source == "cbr"
    assert rows[0].status is SyncStatus.SUCCESS
    assert rows[0].records_processed == 7
    assert rows[0].error_message is None
    assert rows[0].finished_at is not None


async def test_step_failure_is_recorded_without_raising(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    async def action(session: AsyncSession) -> int:
        _ = session
        msg = "iss.moex.com недоступен"
        raise MarketHttpError(msg)

    result = await run_sync_step(session_factory, source=MarketSource.MOEX, action=action)

    async with session_factory() as session:
        rows = list(await session.scalars(select(SyncRun)))
    assert result.ok is False
    assert result.status is SyncStatus.FAILED
    assert result.error_message is not None
    assert "недоступен" in result.error_message
    assert len(rows) == 1
    assert rows[0].status is SyncStatus.FAILED
    assert rows[0].records_processed == 0
