"""Smoke-тесты приложения: liveness без зависимостей и контракт OpenAPI.

Тесты работают через `httpx.ASGITransport` (без `starlette.testclient`): в
текущей версии Starlette он требует форк `httpx2` и выдаёт deprecation-warning
при официальном `httpx`, а проект использует именно официальный `httpx`.
Lifespan не поднимается — endpoint'ы smoke-тестов не требуют БД и Redis.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from api.main import create_app
from core.config import Settings
from core.storage import LocalFileStorage


@pytest.fixture
async def api_client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    """HTTP-клиент поверх ASGI-приложения (без реального сокета).

    Lifespan не выполняется, поэтому настройки и хранилище кладутся в
    `app.state` вручную: endpoint'ам smoke-тестов больше ничего не нужно.
    """
    settings = Settings(environment="ci", storage_dir="storage")
    app = create_app(settings)
    app.state.settings = settings
    # FastAPI входит в yield-зависимость сессии даже при ошибке валидации
    # query-параметров: фабрика без bind достаточна (запросов к БД нет).
    app.state.session_factory = async_sessionmaker(expire_on_commit=False)
    app.state.storage = LocalFileStorage(tmp_path)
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


def test_openapi_has_audit_upload_endpoint() -> None:
    """Контракт загрузки PDF-отчёта: multipart/form-data с полем `file`."""
    app = create_app(Settings(environment="ci"))
    schema = app.openapi()
    upload = schema["paths"]["/api/v1/issuers/{issuer_id}/audit/upload"]["post"]

    assert "multipart/form-data" in upload["requestBody"]["content"]
    assert upload["requestBody"]["required"] is True
    query_names = {parameter["name"] for parameter in upload.get("parameters", [])}
    assert "period_key" in query_names


async def test_audit_upload_rejects_non_pdf(api_client: httpx.AsyncClient) -> None:
    """Не-PDF файл — 415 с машинным кодом и понятным текстом (до обращения к БД)."""
    response = await api_client.post(
        "/api/v1/issuers/1/audit/upload",
        files={"file": ("report.docx", b"PK\x03\x04docx", "application/msword")},
    )

    assert response.status_code == 415
    detail = response.json()["detail"]
    assert detail["code"] == "unsupported_media_type"
    assert "PDF" in detail["message"]


async def test_audit_upload_rejects_empty_file(api_client: httpx.AsyncClient) -> None:
    """Пустой PDF — 400: отчёт не сохраняется и модель не вызывается."""
    response = await api_client.post(
        "/api/v1/issuers/1/audit/upload",
        files={"file": ("report.pdf", b"", "application/pdf")},
    )

    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "empty_report"


async def test_audit_upload_rejects_broken_pdf_signature(api_client: httpx.AsyncClient) -> None:
    """Файл с расширением .pdf без сигнатуры `%PDF-` — 422, а не падение."""
    response = await api_client.post(
        "/api/v1/issuers/1/audit/upload",
        files={"file": ("report.pdf", b"not a pdf at all", "application/pdf")},
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_pdf"
