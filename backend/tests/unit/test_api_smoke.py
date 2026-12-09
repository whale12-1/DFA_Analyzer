"""Smoke-тесты приложения: liveness без зависимостей и контракт OpenAPI.

Тесты работают через `httpx.ASGITransport` (без `starlette.testclient`): в
текущей версии Starlette он требует форк `httpx2` и выдаёт deprecation-warning
при официальном `httpx`, а проект использует именно официальный `httpx`.
Lifespan не поднимается — endpoint'ы smoke-тестов не требуют БД и Redis.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from api.main import create_app
from core.config import Settings


@pytest.fixture
async def api_client() -> AsyncIterator[httpx.AsyncClient]:
    """HTTP-клиент поверх ASGI-приложения (без реального сокета).

    Lifespan не выполняется, поэтому настройки кладутся в `app.state` вручную:
    endpoint'ам smoke-тестов больше ничего не нужно.
    """
    settings = Settings(environment="ci", storage_dir="storage")
    app = create_app(settings)
    app.state.settings = settings
    # FastAPI входит в yield-зависимость сессии даже при ошибке валидации
    # query-параметров: фабрика без bind достаточна (запросов к БД нет).
    app.state.session_factory = async_sessionmaker(expire_on_commit=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def test_liveness_does_not_require_dependencies(api_client: httpx.AsyncClient) -> None:
    response = await api_client.get("/health/live")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["environment"] == "ci"


def test_openapi_contains_business_endpoints() -> None:
    app = create_app(Settings(environment="ci"))
    schema = app.openapi()
    paths = schema["paths"]
    assert "/api/v1/issues" in paths
    assert "/api/v1/issues/{issue_id}/document" in paths
    assert "/api/v1/issuers/{inn}" in paths
    assert "/api/v1/meta/filters" in paths
    assert "/api/v1/meta/market" in paths
    assert "/health/ready" in paths


def test_openapi_issues_sorting_parameters() -> None:
    app = create_app(Settings(environment="ci"))
    schema = app.openapi()
    parameters = schema["paths"]["/api/v1/issues"]["get"]["parameters"]
    names = {parameter["name"] for parameter in parameters}

    assert {"sort_by", "sort_dir", "limit", "offset"} <= names
    assert {"data_scope", "extraction_status"} <= names


def test_openapi_issue_document_returns_pdf() -> None:
    app = create_app(Settings(environment="ci"))
    schema = app.openapi()
    responses = schema["paths"]["/api/v1/issues/{issue_id}/document"]["get"]["responses"]

    assert "200" in responses
    assert "application/pdf" in responses["200"]["content"]


async def test_issues_endpoint_validates_query_params(api_client: httpx.AsyncClient) -> None:
    response = await api_client.get("/api/v1/issues", params={"limit": 0})

    assert response.status_code == 422


async def test_issuer_endpoint_rejects_invalid_inn(api_client: httpx.AsyncClient) -> None:
    response = await api_client.get("/api/v1/issuers/123")

    assert response.status_code == 422
