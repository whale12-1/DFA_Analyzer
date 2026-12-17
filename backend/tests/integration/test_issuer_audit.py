"""Интеграционные тесты ИИ-аудита отчётов эмитента (нужен PostgreSQL).

Проверяются: кэш по `(issuer_id, source_doc_hash, prompt_version)` без повторного
вызова модели, инвалидация (`is_stale`) при новом документе, fallback без записи
в БД, API чтения/запуска аудита и идемпотентная запись исходного отчёта.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from api.deps import get_session
from api.main import create_app
from core.config import Settings
from core.storage import LocalFileStorage
from db.models.audit import IssuerAudit
from db.models.issuer import Issuer
from db.models.raw import RawDocument
from services.analyst import OllamaClient
from services.audit import (
    FALLBACK_AUDIT_MODEL_NAME,
    build_girbo_excerpt,
    extract_report_fragments,
    generate_issuer_audit,
    ingest_issuer_report,
    read_issuer_audit,
)
from tests.integration.conftest import DbFactory

SETTINGS = Settings(
    environment="ci",
    ollama_base_url="http://ollama.test",
    ollama_model="audit-test:1b",
    ollama_timeout_sec=5.0,
)

REPORT_TEXT = (
    "Аудиторское заключение. По нашему мнению, отчётность отражает достоверно во всех "
    "существенных аспектах. Мнение аудитора немодифицированное.\n\n"
    "Кредиты и займы. По кредитному договору № 12 действует ковенант: отношение долга "
    "к EBITDA не более 3.0. Проценты к уплате составили 12 млн руб.\n\n"
    "Связанные стороны. Сделки со связанными сторонами: займы от аффилированных лиц "
    "на 50 млн руб.\n\n"
    "Поручительства. Общество выдало поручительство по кредиту дочерней компании "
    "на 100 млн руб.; судебных исков нет.\n\n"
    "События после отчётной даты. После отчётной даты заключён кредитный договор "
    "на 200 млн руб.\n\n"
    "Непрерывность деятельности. Имеется существенная неопределённость в отношении "
    "непрерывности деятельности общества."
)

AUDIT_PAYLOAD: dict[str, Any] = {
    "risk_level": "medium",
    "summary": "В отчёте есть ковенант по кредиту и неопределённость непрерывности.",
    "red_flags": [
        {
            "text": "Ковенант по кредитному договору",
            "quote": "действует ковенант",
            "source_section": "debt",
            "page": 2,
        }
    ],
    "related_party_notes": ["Сделки со связанными сторонами раскрыты"],
    "contingent_liabilities_notes": ["Поручительство дочерней компании"],
    "audit_opinion_notes": ["Мнение немодифицированное"],
}


class _FakeAuditClient(OllamaClient):
    """Заглушка `OllamaClient`: считает вызовы и отдаёт валидный JSON аудита."""

    calls: int = 0
    payload: dict[str, Any] = AUDIT_PAYLOAD

    def __init__(self, settings: Settings, *, transport: Any = None) -> None:
        self._settings = settings
        self._transport = transport

    async def chat(self, messages: Any) -> tuple[str, str]:
        """Вернуть JSON аудита и фиксированное имя модели."""
        _ = messages
        type(self).calls += 1
        return json.dumps(type(self).payload, ensure_ascii=False), "fake-audit:1b"


class _NoCallClient(OllamaClient):
    """Клиент, который падает при любом обращении: кэш не должен звать модель."""

    def __init__(self, settings: Settings, *, transport: Any = None) -> None:
        self._settings = settings
        self._transport = transport

    async def chat(self, messages: Any) -> tuple[str, str]:
        """Любой вызов — ошибка теста."""
        raise AssertionError(f"Ollama не должна вызываться: {messages!r}")


async def _seed_issuer(session: AsyncSession, factory: DbFactory) -> Issuer:
    """Эмитент с годовой отчётностью ГИР БО (для выписки и источников)."""
    issuer = await factory.issuer(session)
    await factory.financial(
        session,
        issuer,
        year=2025,
        revenue=Decimal("310000000.00"),
        total_debt=Decimal("0.00"),
        interest_expense=Decimal("1200000.00"),
        receivables=Decimal("15000000.00"),
    )
    return issuer


async def _ingest_text(
    session: AsyncSession,
    storage: LocalFileStorage,
    issuer: Issuer,
    *,
    text: str = REPORT_TEXT,
    kind: str = "local_text",
    period: str = "2025",
) -> Any:
    """Сохранить текстовый отчёт эмитента как источник аудита."""
    return await ingest_issuer_report(
        session,
        storage,
        issuer,
        content=text.encode("utf-8"),
        file_name=f"report-{period}.txt",
        kind=kind,
        period_key=period,
        media_type="text/plain",
    )


async def _audit_rows(session: AsyncSession) -> list[IssuerAudit]:
    """Все сохранённые аудиты (свежие значения из БД, а не из identity map)."""
    statement = select(IssuerAudit).execution_options(populate_existing=True)
    return list((await session.scalars(statement)).all())


@asynccontextmanager
async def _api_client(
    db_session: AsyncSession, storage: LocalFileStorage
) -> AsyncIterator[httpx.AsyncClient]:
    """HTTP-клиент поверх ASGI-приложения с подменёнными сессией и хранилищем."""
    app = create_app(SETTINGS)
    app.state.settings = SETTINGS
    app.state.storage = storage

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _session_override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def test_ingest_report_is_idempotent(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Повторная запись того же файла не создаёт дубль Raw и переиспользует SHA-256."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)

    first = await _ingest_text(db_session, storage, issuer)
    second = await _ingest_text(db_session, storage, issuer)

    assert first.doc_hash == second.doc_hash
    assert first.raw_document_id == second.raw_document_id
    rows = list(
        (
            await db_session.scalars(
                select(RawDocument).where(RawDocument.source == "issuer_report")
            )
        ).all()
    )
    assert len(rows) == 1
    assert await storage.exists(first.storage_path)


async def test_generate_audit_caches_by_doc_hash(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Первый прогон — Ollama и запись; повторный — кэш без вызова модели."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)
    document = await _ingest_text(db_session, storage, issuer)
    _FakeAuditClient.calls = 0

    first = await generate_issuer_audit(
        db_session, SETTINGS, storage, issuer.id, client=_FakeAuditClient(SETTINGS)
    )

    assert first is not None and first.report is not None
    report = first.report
    assert report.source == "ollama"
    assert report.model_name == "fake-audit:1b"
    assert report.cached is False
    assert report.source_doc_hash == document.doc_hash
    assert report.source_kind == "local_text"
    assert report.period_key == "2025"
    assert report.content.risk_level == "medium"
    assert report.content.red_flags[0].quote_verified is True
    assert {fragment.kind for fragment in report.fragments} >= {"audit_opinion", "debt"}
    assert _FakeAuditClient.calls == 1
    assert len(await _audit_rows(db_session)) == 1

    second = await generate_issuer_audit(
        db_session, SETTINGS, storage, issuer.id, client=_NoCallClient(SETTINGS)
    )

    assert second is not None and second.report is not None
    assert second.report.cached is True
    assert second.report.generation_ms == report.generation_ms
    assert second.report.created_at == report.created_at
    assert _FakeAuditClient.calls == 1
    assert len(await _audit_rows(db_session)) == 1

    cached = await read_issuer_audit(db_session, issuer.id)

    assert cached is not None
    assert cached.report is not None
    assert cached.report.cached is True
    assert cached.is_stale is False
    assert cached.source_doc_hash == document.doc_hash
    assert cached.report.content.summary == AUDIT_PAYLOAD["summary"]


async def test_new_document_marks_audit_stale_and_creates_new_key(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Новый отчёт обнуляет актуальность (`is_stale`) и даёт новый ключ кэша."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)
    first_document = await _ingest_text(db_session, storage, issuer)
    _FakeAuditClient.calls = 0
    first = await generate_issuer_audit(
        db_session, SETTINGS, storage, issuer.id, client=_FakeAuditClient(SETTINGS)
    )
    assert first is not None and first.report is not None

    updated_text = REPORT_TEXT.replace(
        "Проценты к уплате составили 12 млн руб.",
        "Проценты к уплате составили 12 млн руб. Ковенант проверяется ежеквартально.",
    )
    second_document = await _ingest_text(db_session, storage, issuer, text=updated_text)

    assert second_document.doc_hash != first_document.doc_hash
    stale = await read_issuer_audit(db_session, issuer.id)
    assert stale is not None and stale.report is not None
    assert stale.is_stale is True
    assert stale.source_doc_hash == second_document.doc_hash
    assert stale.report.source_doc_hash == first_document.doc_hash

    fresh = await generate_issuer_audit(
        db_session, SETTINGS, storage, issuer.id, client=_FakeAuditClient(SETTINGS)
    )

    assert fresh is not None and fresh.report is not None
    assert fresh.report.cached is False
    assert fresh.report.source_doc_hash == second_document.doc_hash
    assert fresh.is_stale is False
    rows = await _audit_rows(db_session)
    assert len(rows) == 2
    assert {row.source_doc_hash for row in rows} == {
        first_document.doc_hash,
        second_document.doc_hash,
    }


async def test_force_regenerates_and_overwrites_saved_audit(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """`force=true` перезаписывает сохранённый аудит (upsert), не создавая дубль."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)
    await _ingest_text(db_session, storage, issuer)
    _FakeAuditClient.calls = 0
    _FakeAuditClient.payload = AUDIT_PAYLOAD
    first = await generate_issuer_audit(
        db_session, SETTINGS, storage, issuer.id, client=_FakeAuditClient(SETTINGS)
    )
    assert first is not None and first.report is not None
    row_before = (await _audit_rows(db_session))[0]
    row_id = row_before.id
    created_before = row_before.created_at

    _FakeAuditClient.payload = {
        **AUDIT_PAYLOAD,
        "risk_level": "high",
        "summary": "Перегенерировано после явного запроса force=true.",
    }
    try:
        second = await generate_issuer_audit(
            db_session,
            SETTINGS,
            storage,
            issuer.id,
            force=True,
            client=_FakeAuditClient(SETTINGS),
        )
    finally:
        _FakeAuditClient.payload = AUDIT_PAYLOAD

    assert second is not None and second.report is not None
    assert second.report.cached is False
    assert second.report.content.risk_level == "high"
    rows = await _audit_rows(db_session)
    assert len(rows) == 1
    row_after = rows[0]
    assert row_after.id == row_id
    assert row_after.risk_level == "high"
    assert row_after.audit_json["report"]["summary"] != AUDIT_PAYLOAD["summary"]
    assert row_after.created_at > created_before
    assert _FakeAuditClient.calls == 2


async def test_broken_llm_answer_returns_fallback_without_caching(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Невалидный JSON: `fallback` + причина, в `issuer_audits` ничего не пишется."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)
    await _ingest_text(db_session, storage, issuer)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": "это не JSON"}})

    client = OllamaClient(SETTINGS, transport=httpx.MockTransport(handler))
    view = await generate_issuer_audit(db_session, SETTINGS, storage, issuer.id, client=client)

    assert view is not None and view.report is not None
    report = view.report
    assert report.source == "fallback"
    assert report.model_name == FALLBACK_AUDIT_MODEL_NAME
    assert report.cached is False
    assert report.fallback_reason is not None and "JSON" in report.fallback_reason
    assert await _audit_rows(db_session) == []

    missing = await read_issuer_audit(db_session, issuer.id)
    assert missing is not None and missing.report is None


async def test_unreachable_ollama_returns_fallback_with_reason(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Недоступная Ollama: детерминированный аудит по правилам, без записи в БД."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)
    await _ingest_text(db_session, storage, issuer)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Ollama недоступна")

    client = OllamaClient(SETTINGS, transport=httpx.MockTransport(handler))
    view = await generate_issuer_audit(db_session, SETTINGS, storage, issuer.id, client=client)

    assert view is not None and view.report is not None
    assert view.report.source == "fallback"
    assert view.report.content.risk_level in {"medium", "unknown"}
    assert view.report.fallback_reason is not None
    assert "Ollama" in view.report.fallback_reason
    assert await _audit_rows(db_session) == []


async def test_use_llm_false_returns_fallback_without_persisting(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """`use_llm=false`: аудит по правилам без сети, кэш не пополняется."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)
    await _ingest_text(db_session, storage, issuer)

    view = await generate_issuer_audit(db_session, SETTINGS, storage, issuer.id, use_llm=False)

    assert view is not None and view.report is not None
    assert view.report.source == "fallback"
    assert view.report.model_name == FALLBACK_AUDIT_MODEL_NAME
    assert view.report.fallback_reason is not None
    assert "use_llm" in view.report.fallback_reason
    assert await _audit_rows(db_session) == []

    _FakeAuditClient.calls = 0
    generated = await generate_issuer_audit(
        db_session, SETTINGS, storage, issuer.id, client=_FakeAuditClient(SETTINGS)
    )
    assert generated is not None and generated.report is not None
    assert generated.report.source == "ollama"
    assert len(await _audit_rows(db_session)) == 1


async def test_girbo_excerpt_is_a_valid_audit_source(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Выписка ГИР БО содержит кредитные строки и разбирается на фрагменты."""
    issuer = await _seed_issuer(db_session, factory)
    loaded = await db_session.scalar(
        select(Issuer)
        .where(Issuer.id == issuer.id)
        .options(selectinload(Issuer.financials))
        .execution_options(populate_existing=True)
    )
    assert loaded is not None
    excerpt = build_girbo_excerpt(loaded)

    assert excerpt is not None
    data, period = excerpt
    assert period == "2025"
    assert "Кредиты и займы" in data.decode("utf-8")
    fragments = extract_report_fragments(data, media_type="text/plain")
    assert fragments
    assert "debt" in {fragment.kind for fragment in fragments}


async def test_api_audit_missing_then_fallback_without_cache(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """`GET` читает кэш, `POST/generate` с `use_llm=false` не наполняет кэш, 422/404."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)
    document = await _ingest_text(db_session, storage, issuer)
    other = await factory.issuer(db_session, inn="7702000002", name="ООО «Без отчёта»")

    async with _api_client(db_session, storage) as client:
        missing = await client.get(f"/api/v1/issuers/{issuer.id}/audit")
        generated = await client.post(
            f"/api/v1/issuers/{issuer.id}/audit/generate", params={"use_llm": False}
        )
        still_missing = await client.get(f"/api/v1/issuers/{issuer.id}/audit")
        unknown = await client.get("/api/v1/issuers/999999/audit")
        no_report = await client.post(
            f"/api/v1/issuers/{other.id}/audit/generate", params={"use_llm": False}
        )

    assert missing.status_code == 200
    missing_payload = missing.json()
    assert missing_payload["status"] == "missing"
    assert missing_payload["report"] is None
    assert missing_payload["source_doc_hash"] == document.doc_hash
    assert len(missing_payload["sources"]) == 1
    assert missing_payload["sources"][0]["period_key"] == "2025"

    assert generated.status_code == 200
    payload = generated.json()
    assert payload["status"] == "ready"
    assert payload["cached"] is False
    assert payload["report"]["source"] == "fallback"
    assert payload["report"]["model_name"] == FALLBACK_AUDIT_MODEL_NAME
    assert payload["fallback_reason"]
    assert payload["report"]["fragments"]
    assert payload["sources"][0]["doc_hash"] == document.doc_hash

    assert still_missing.status_code == 200
    assert still_missing.json()["status"] == "missing"
    assert unknown.status_code == 404
    assert no_report.status_code == 422
    assert no_report.json()["detail"]["code"] == "report_not_found"
    assert await _audit_rows(db_session) == []


async def test_api_generate_serves_cache_and_force_regenerates(
    db_session: AsyncSession,
    factory: DbFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """API: `POST/generate` → Ollama, повтор → кэш, `force=true` → перегенерация."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)
    await _ingest_text(db_session, storage, issuer)
    _FakeAuditClient.calls = 0
    _FakeAuditClient.payload = AUDIT_PAYLOAD
    monkeypatch.setattr("services.audit.OllamaClient", _FakeAuditClient)

    async with _api_client(db_session, storage) as client:
        generated = await client.post(f"/api/v1/issuers/{issuer.id}/audit/generate")
        cached = await client.post(f"/api/v1/issuers/{issuer.id}/audit/generate")
        cached_get = await client.get(f"/api/v1/issuers/{issuer.id}/audit")
        forced = await client.post(
            f"/api/v1/issuers/{issuer.id}/audit/generate", params={"force": True}
        )

    assert generated.status_code == 200
    first_payload = generated.json()
    assert first_payload["status"] == "ready"
    assert first_payload["cached"] is False
    assert first_payload["is_stale"] is False
    assert first_payload["fallback_reason"] is None
    assert first_payload["report"]["source"] == "ollama"
    assert first_payload["report"]["model_name"] == "fake-audit:1b"
    assert first_payload["report"]["risk_level"] == "medium"
    assert first_payload["report"]["red_flags"][0]["quote_verified"] is True
    assert any(item["section"] == "debt" for item in first_payload["report"]["fragments"])

    assert cached.status_code == 200
    assert cached.json()["cached"] is True
    assert cached.json()["report"]["generation_ms"] == first_payload["report"]["generation_ms"]

    assert cached_get.status_code == 200
    assert cached_get.json()["status"] == "ready"
    assert cached_get.json()["cached"] is True
    assert cached_get.json()["is_stale"] is False
    assert cached_get.json()["source_doc_hash"] == first_payload["source_doc_hash"]

    assert forced.status_code == 200
    assert forced.json()["cached"] is False
    assert _FakeAuditClient.calls == 2
    assert len(await _audit_rows(db_session)) == 1


async def test_api_generate_autobuilds_girbo_excerpt_without_llm(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """API сам строит `girbo_excerpt` из `issuer_financials` (без CLI), fallback не кэшируется."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)

    async with _api_client(db_session, storage) as client:
        response = await client.post(
            f"/api/v1/issuers/{issuer.id}/audit/generate", params={"use_llm": False}
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ready"
    assert payload["cached"] is False
    assert payload["report"]["source"] == "fallback"
    assert payload["report"]["fragments"]
    kinds = {source["kind"] for source in payload["sources"]}
    assert "girbo_excerpt" in kinds

    # Выписка сохранена в контуре Raw и закоммичена, хотя fallback не кэшируется.
    rows = list(
        (
            await db_session.scalars(
                select(RawDocument)
                .where(RawDocument.source == "issuer_report")
                .execution_options(populate_existing=True)
            )
        ).all()
    )
    assert len(rows) == 1
    assert rows[0].raw_payload["report_kind"] == "girbo_excerpt"
    assert await _audit_rows(db_session) == []


async def test_api_generate_autobuilds_girbo_excerpt_with_llm(
    db_session: AsyncSession,
    factory: DbFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Без CLI: POST/generate строит выписку ГИР БО и кэширует Ollama-аудит."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)
    _FakeAuditClient.calls = 0
    _FakeAuditClient.payload = AUDIT_PAYLOAD
    monkeypatch.setattr("services.audit.OllamaClient", _FakeAuditClient)

    async with _api_client(db_session, storage) as client:
        response = await client.post(f"/api/v1/issuers/{issuer.id}/audit/generate")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ready"
    assert payload["cached"] is False
    assert payload["report"]["source"] == "ollama"
    assert payload["report"]["model_name"] == "fake-audit:1b"
    assert "girbo_excerpt" in {source["kind"] for source in payload["sources"]}
    assert _FakeAuditClient.calls == 1
    rows = await _audit_rows(db_session)
    assert len(rows) == 1
    assert rows[0].source_kind == "girbo_excerpt"

    # Повторный POST читает кэш и не вызывает модель.
    async with _api_client(db_session, storage) as client:
        cached = await client.post(f"/api/v1/issuers/{issuer.id}/audit/generate")

    assert cached.status_code == 200
    assert cached.json()["cached"] is True
    assert _FakeAuditClient.calls == 1


async def test_api_generate_without_data_returns_friendly_422(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Нет ни отчёта, ни строк ГИР БО → 422 с понятным текстом без CLI-команд."""
    storage = LocalFileStorage(tmp_path)
    issuer = await factory.issuer(db_session, inn="7702000003", name="ООО «Банк без БФО»")

    async with _api_client(db_session, storage) as client:
        response = await client.post(f"/api/v1/issuers/{issuer.id}/audit/generate")

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "report_not_found"
    assert "ГИР БО" in detail["message"]
    assert "scripts.audit_issuers" not in detail["message"]
    assert "--from-girbo-excerpt" not in detail["message"]


PDF_UPLOAD_BYTES = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< >>\n%%EOF\n"


async def test_api_upload_pdf_marks_audit_stale_and_is_idempotent(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """`POST /audit/upload` сохраняет PDF в Raw, не вызывает модель и помечает аудит устаревшим."""
    storage = LocalFileStorage(tmp_path)
    issuer = await _seed_issuer(db_session, factory)
    await _ingest_text(db_session, storage, issuer)
    _FakeAuditClient.calls = 0
    cached = await generate_issuer_audit(
        db_session, SETTINGS, storage, issuer.id, client=_FakeAuditClient(SETTINGS)
    )
    assert cached is not None and cached.report is not None
    assert _FakeAuditClient.calls == 1

    async with _api_client(db_session, storage) as client:
        uploaded = await client.post(
            f"/api/v1/issuers/{issuer.id}/audit/upload",
            files={"file": ("rsbu-2024.pdf", PDF_UPLOAD_BYTES, "application/pdf")},
        )
        repeated = await client.post(
            f"/api/v1/issuers/{issuer.id}/audit/upload",
            files={"file": ("rsbu-2024.pdf", PDF_UPLOAD_BYTES, "application/pdf")},
            params={"period_key": "2024"},
        )

    assert uploaded.status_code == 200
    payload = uploaded.json()
    assert payload["status"] == "ready"
    assert payload["is_stale"] is True
    assert payload["report"]["source"] == "ollama"
    assert _FakeAuditClient.calls == 1
    latest = payload["sources"][0]
    assert latest["kind"] == "local_pdf"
    assert latest["name"] == "rsbu-2024.pdf"
    assert latest["period_key"] == "2024"
    assert latest["media_type"] == "application/pdf"
    assert len(payload["sources"]) == 2

    # Повторная загрузка того же файла не создаёт дубль Raw (SHA-256 тот же).
    assert repeated.status_code == 200
    assert len(repeated.json()["sources"]) == 2
    rows = list(
        (
            await db_session.scalars(
                select(RawDocument).where(
                    RawDocument.source == "issuer_report",
                    RawDocument.external_id == f"inn:{issuer.inn}:local_pdf",
                )
            )
        ).all()
    )
    assert len(rows) == 1
    assert rows[0].content_type == "application/pdf"
    assert rows[0].raw_payload["file_name"] == "rsbu-2024.pdf"


async def test_api_upload_unknown_issuer_returns_404(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    """Несуществующий эмитент — 404 после валидации файла."""
    storage = LocalFileStorage(tmp_path)

    async with _api_client(db_session, storage) as client:
        response = await client.post(
            "/api/v1/issuers/999999/audit/upload",
            files={"file": ("report.pdf", PDF_UPLOAD_BYTES, "application/pdf")},
        )

    assert response.status_code == 404
