"""Smoke-тесты приложения: liveness без зависимостей и контракт OpenAPI."""

from __future__ import annotations

from fastapi.testclient import TestClient

from api.main import create_app
from core.config import Settings


def _client() -> TestClient:
    settings = Settings(environment="ci", storage_dir="storage")
    return TestClient(create_app(settings))


def test_liveness_does_not_require_dependencies() -> None:
    with _client() as client:
        response = client.get("/health/live")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ok"
        assert payload["environment"] == "ci"


def test_openapi_contains_business_endpoints() -> None:
    app = create_app(Settings(environment="ci"))
    schema = app.openapi()
    paths = schema["paths"]
    assert "/api/v1/issues" in paths
    assert "/api/v1/issuers/{inn}" in paths
    assert "/api/v1/meta/filters" in paths
    assert "/health/ready" in paths


def test_issues_endpoint_validates_query_params() -> None:
    with _client() as client:
        response = client.get("/api/v1/issues", params={"limit": 0})
        assert response.status_code == 422


def test_issuer_endpoint_rejects_invalid_inn() -> None:
    with _client() as client:
        response = client.get("/api/v1/issuers/123")
        assert response.status_code == 422
