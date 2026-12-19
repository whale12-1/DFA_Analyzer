"""Точка входа FastAPI-приложения: сборка приложения, lifespan, роутеры.

Запуск: `uvicorn api.main:app --app-dir src --reload`
(или `./scripts/dev.ps1 backend`).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis

from api.middleware import RequestContextMiddleware
from api.routers import health, issuers, issues, meta, upcoming
from core.config import Settings, get_settings
from core.logging import configure_logging
from core.storage import get_file_storage
from db.session import create_engine, create_session_factory

API_TITLE = "DFA Analyzer API"
API_VERSION = "0.1.0"
API_DESCRIPTION = """
API анализатора и риск-монитора рынка цифровых финансовых активов (ЦФА) РФ.

**Что внутри:**

* скринер выпусков ЦФА: доходность (XIRR) до и после НДФЛ, G-spread к кривой ОФЗ,
  премия к облигации того же эмитента на Мосбирже, серверные сортировка и пагинация;
* карточка эмитента: финансы (ГИР БО), объяснимые факторы риска, все выпуски ЦФА
  и живые облигации Мосбиржи с выбранным бенчмарком;
* рыночная сводка: ключевая ставка ЦБ РФ, кривая ОФЗ и статусы синхронизаций;
* health-check с реальной проверкой PostgreSQL и Redis.

**Контракт:** этот OpenAPI — единый источник правды. Типы для фронтенда
генерируются командой `./scripts/dev.ps1 gen-api` и не редактируются вручную.
""".strip()

OPENAPI_TAGS = [
    {"name": "health", "description": "Liveness/readiness-проверки"},
    {"name": "issues", "description": "Выпуски ЦФА: скринер, метрики и спреды"},
    {
        "name": "upcoming",
        "description": "Радар скорых размещений: открытые книги ОИС и ранние анонсы",
    },
    {"name": "issuers", "description": "Эмитенты: финансы, риски, бенчмарки"},
    {"name": "meta", "description": "Справочники фильтров и рыночная сводка"},
]


def create_app(settings: Settings | None = None) -> FastAPI:
    """Собрать и вернуть экземпляр приложения (фабрика — удобно для тестов)."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    logger = structlog.get_logger(__name__)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        """Открыть ресурсы на старте и аккуратно закрыть на остановке."""
        engine = create_engine(app_settings)
        redis_client: Redis = Redis.from_url(str(app_settings.redis_url), decode_responses=True)
        app.state.settings = app_settings
        app.state.engine = engine
        app.state.session_factory = create_session_factory(engine)
        app.state.redis = redis_client
        app.state.storage = get_file_storage(app_settings)
        logger.info(
            "api_started",
            environment=app_settings.environment,
            storage_backend=app_settings.storage_backend,
            storage_dir=str(app_settings.resolved_storage_dir),
        )
        try:
            yield
        finally:
            await redis_client.aclose()
            await engine.dispose()
            logger.info("api_stopped")

    application = FastAPI(
        title=API_TITLE,
        version=API_VERSION,
        description=API_DESCRIPTION,
        openapi_tags=OPENAPI_TAGS,
        lifespan=lifespan,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        contact={"name": "DFA Analyzer", "url": "https://example.local/dfa-analyzer"},
        license_info={"name": "Proprietary"},
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=app_settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["X-Request-ID"],
    )
    application.add_middleware(RequestContextMiddleware)

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        """Вернуть JSON 500 через CORSMiddleware, чтобы браузер не терял заголовки CORS."""
        logger.exception("unhandled_api_error", path=request.url.path, error=str(exc))
        origin = request.headers.get("origin")
        headers: dict[str, str] = {}
        if origin and (origin in app_settings.cors_origins or "*" in app_settings.cors_origins):
            headers["Access-Control-Allow-Origin"] = origin
            headers["Access-Control-Allow-Credentials"] = "true"
        return JSONResponse(
            status_code=500,
            content={"detail": "Внутренняя ошибка сервера"},
            headers=headers,
        )

    application.include_router(health.router)
    application.include_router(issues.router, prefix=app_settings.api_prefix)
    application.include_router(upcoming.router, prefix=app_settings.api_prefix)
    application.include_router(issuers.router, prefix=app_settings.api_prefix)
    application.include_router(meta.router, prefix=app_settings.api_prefix)

    @application.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        """Корень: подсказка, где смотреть документацию."""
        return {
            "service": API_TITLE,
            "version": API_VERSION,
            "docs": "/docs",
            "openapi": "/openapi.json",
        }

    return application


app = create_app()
