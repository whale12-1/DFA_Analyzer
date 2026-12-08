"""Зависимости FastAPI: доступ к ресурсам приложения через `request.app.state`."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Annotated, cast

from fastapi import Depends, Request
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings
from core.storage import FileStorage

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker


def get_app_settings(request: Request) -> Settings:
    """Настройки приложения (созданы один раз в `create_app`/lifespan)."""
    return cast(Settings, request.app.state.settings)


def get_engine(request: Request) -> AsyncEngine:
    """Async-движок SQLAlchemy."""
    return cast("AsyncEngine", request.app.state.engine)


def get_session_factory(request: Request) -> async_sessionmaker[AsyncSession]:
    """Фабрика сессий."""
    return cast("async_sessionmaker[AsyncSession]", request.app.state.session_factory)


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """Сессия БД на время запроса (без автоматического commit — только чтение)."""
    factory = get_session_factory(request)
    async with factory() as session:
        yield session


def get_redis(request: Request) -> Redis:
    """Клиент Redis (используется health-check и кэшем)."""
    return cast(Redis, request.app.state.redis)


def get_storage(request: Request) -> FileStorage:
    """Файловое хранилище сырых документов."""
    return cast(FileStorage, request.app.state.storage)


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
RedisDep = Annotated[Redis, Depends(get_redis)]
StorageDep = Annotated[FileStorage, Depends(get_storage)]
