"""Health-check: liveness и readiness с реальной проверкой зависимостей."""

from __future__ import annotations

import time

import structlog
from fastapi import APIRouter, Response, status
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from api.deps import RedisDep, SessionDep, SettingsDep
from api.schemas.common import utc_now
from api.schemas.health import ComponentHealth, HealthLiveResponse, HealthReadyResponse

SERVICE_NAME = "dfa-analyzer-backend"
SERVICE_VERSION = "0.1.0"

router = APIRouter(prefix="/health", tags=["health"])
logger = structlog.get_logger(__name__)


@router.get(
    "/live",
    response_model=HealthLiveResponse,
    summary="Liveness-проверка",
    description="Возвращает 200, если процесс API запущен. Не обращается к зависимостям.",
)
async def health_live(settings: SettingsDep) -> HealthLiveResponse:
    """Процесс жив."""
    return HealthLiveResponse(
        service=SERVICE_NAME,
        version=SERVICE_VERSION,
        environment=settings.environment,
        checked_at=utc_now(),
    )


async def _check_database(session: SessionDep) -> ComponentHealth:
    started = time.perf_counter()
    try:
        await session.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.warning("readiness_database_failed", error=str(exc))
        return ComponentHealth(status="error", detail=type(exc).__name__)
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    return ComponentHealth(status="ok", latency_ms=latency_ms)


async def _check_redis(redis: Redis) -> ComponentHealth:
    started = time.perf_counter()
    try:
        await redis.ping()
    except (RedisError, OSError) as exc:
        logger.warning("readiness_redis_failed", error=str(exc))
        return ComponentHealth(status="error", detail=type(exc).__name__)
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    return ComponentHealth(status="ok", latency_ms=latency_ms)


@router.get(
    "/ready",
    response_model=HealthReadyResponse,
    summary="Readiness-проверка",
    description=(
        "Проверяет реальное подключение к PostgreSQL (SELECT 1) и Redis (PING). "
        "При недоступности любой зависимости возвращает 503."
    ),
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"description": "Зависимость недоступна"}},
)
async def health_ready(
    response: Response,
    session: SessionDep,
    redis: RedisDep,
    settings: SettingsDep,
) -> HealthReadyResponse:
    """Готовность принимать трафик."""
    components = {
        "database": await _check_database(session),
        "redis": await _check_redis(redis),
    }
    is_ready = all(component.status == "ok" for component in components.values())
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return HealthReadyResponse(
        status="ok" if is_ready else "degraded",
        components=components,
        checked_at=utc_now(),
    )
