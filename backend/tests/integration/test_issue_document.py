"""Интеграционные тесты выдачи PDF «Решение о выпуске».

Проверяются сервис (`services.documents`) и HTTP-эндпоинт
`GET /api/v1/issues/{id}/document` через `httpx.ASGITransport`:
200 с `application/pdf` для сохранённого документа и 404 без него.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_session, get_storage
from api.main import create_app
from core.config import Settings
from core.storage import LocalFileStorage, make_binary_storage_key
from core.time import now_utc
from db.models import RawDocument
from services.documents import fetch_issue_document
from tests.integration.conftest import DbFactory

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


async def _store_document(
    session: AsyncSession, storage: LocalFileStorage, *, external_id: str
) -> RawDocument:
    """Положить минимальный PDF в хранилище и зарегистрировать его в Raw."""
    data = (FIXTURES / "minimal.pdf").read_bytes()
    key = make_binary_storage_key(source="ois_cfahub", payload=data, suffix="pdf")
    await storage.save(key, data)
    document = RawDocument(
        source="ois_cfahub",
        external_id=external_id,
        sha256=hashlib.sha256(data).hexdigest(),
        storage_path=key,
        content_type="application/pdf",
        raw_payload={"file_name": "IssueDecision_TEST_1.pdf", "content_type": "pdf"},
        fetched_at=now_utc(),
    )
    session.add(document)
    await session.flush()
    return document


async def test_fetch_issue_document_returns_content(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    document = await _store_document(db_session, storage, external_id="DOC-1")
    issuer = await factory.issuer(db_session)
    issue = await factory.issue(db_session, issuer, external_id="DOC-1")
    issue.document_raw_id = document.id
    await db_session.flush()

    found = await fetch_issue_document(db_session, storage, issue_id=issue.id)
    missing = await fetch_issue_document(db_session, storage, issue_id=issue.id + 999)

    assert found is not None
    assert found.media_type == "application/pdf"
    assert found.file_name == "IssueDecision_TEST_1.pdf"
    assert found.content == (FIXTURES / "minimal.pdf").read_bytes()
    assert missing is None


async def test_api_document_endpoint_returns_pdf_and_404(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    document = await _store_document(db_session, storage, external_id="DOC-2")
    issuer = await factory.issuer(db_session)
    issue = await factory.issue(db_session, issuer, external_id="DOC-2")
    issue.document_raw_id = document.id
    await db_session.flush()

    app = create_app(Settings(environment="ci", storage_dir=str(tmp_path)))

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_storage] = lambda: storage

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get(f"/api/v1/issues/{issue.id}/document")
        not_found = await client.get("/api/v1/issues/999999/document")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/pdf")
    assert "inline" in response.headers["content-disposition"]
    assert "IssueDecision_TEST_1.pdf" in response.headers["content-disposition"]
    assert response.content == (FIXTURES / "minimal.pdf").read_bytes()
    assert not_found.status_code == 404


async def test_issue_document_without_document_returns_404(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    issuer = await factory.issuer(db_session)
    issue = await factory.issue(db_session, issuer, external_id="NO-DOC")
    await db_session.flush()

    app = create_app(Settings(environment="ci", storage_dir=str(tmp_path)))

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_storage] = lambda: storage

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get(f"/api/v1/issues/{issue.id}/document")

    assert response.status_code == 404
