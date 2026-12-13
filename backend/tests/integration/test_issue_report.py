"""Интеграционные тесты аналитических отчётов (`services.analyst` + API).

Проверяются: сборка фактов из БД + симуляции, чтение кэша без вызова модели,
явная генерация через «Ollama» с мок-транспортом, upsert при `force=true` и
поведение fallback-отчётов: ошибка модели возвращает детерминированный отчёт
с `fallback_reason`, но **не пишет** его в `issue_reports`.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_session
from api.main import create_app
from core.config import Settings
from core.time import moscow_today
from db.models.issue import DfaIssue
from db.models.metrics import IssueMetrics
from db.models.report import IssueReport
from domain.analyst import PROMPT_VERSION, VERDICTS, compute_facts_hash
from domain.types import ExtractionStatus, RiskLevel
from services.analyst import (
    FALLBACK_MODEL_NAME,
    OllamaClient,
    build_issue_facts,
    generate_issue_report,
    read_issue_report,
)
from tests.integration.conftest import DbFactory

SETTINGS = Settings(
    environment="ci",
    ollama_base_url="http://ollama.test",
    ollama_model="test-model:1b",
    ollama_timeout_sec=5.0,
)


def _llm_payload(**overrides: Any) -> dict[str, Any]:
    """Валидный JSON-ответ «Ollama» (с возможностью переопределить поля)."""
    payload: dict[str, Any] = {
        "verdict": "neutral",
        "verdict_label": "Риск соразмерен доходности",
        "summary": "Обещанная доходность 18.50% годовых. Симуляция Монте-Карло учтена.",
        "pros": ["Действующий рейтинг A(RU)"],
        "red_flags": [],
        "checklist": ["Сверить график выплат с PDF.", "Оценить ликвидность выпуска."],
    }
    payload.update(overrides)
    return payload


def _ollama_client(*payloads: dict[str, Any]) -> OllamaClient:
    """Клиент Ollama с мок-транспортом: ответы выдаются по очереди."""
    queue = list(payloads)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        assert queue, "Ollama вызвана больше раз, чем ожидалось"
        content = json.dumps(queue.pop(0), ensure_ascii=False)
        return httpx.Response(200, json={"message": {"content": content}})

    return OllamaClient(SETTINGS, transport=httpx.MockTransport(handler))


async def _seed(session: AsyncSession, factory: DbFactory) -> DfaIssue:
    """Выпуск с рейтингом, БФО, метриками и ключевой ставкой (симуляция доступна)."""
    issuer = await factory.issuer(session, risk_level=RiskLevel.LOW)
    await factory.rating(session, issuer, rating="A(RU)", outlook="Стабильный")
    await factory.financial(session, issuer, year=2025)
    issue = await factory.issue(
        session,
        issuer,
        maturity_date=moscow_today() + timedelta(days=365),
    )
    issue.extraction_status = ExtractionStatus.COMPLETE
    await factory.metrics(
        session,
        issue,
        gross_xirr=Decimal("18.500000"),
        net_xirr_13=Decimal("16.095000"),
    )
    await factory.key_rate(session, rate=Decimal("14.000000"))
    await session.flush()
    return issue


async def _rows(session: AsyncSession) -> list[IssueReport]:
    """Все сохранённые отчёты (свежие значения из БД, а не из identity map)."""
    statement = select(IssueReport).execution_options(populate_existing=True)
    return list((await session.scalars(statement)).all())


@asynccontextmanager
async def _api_client(db_session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """HTTP-клиент поверх ASGI-приложения с подменённой сессией БД."""
    app = create_app(SETTINGS)
    app.state.settings = SETTINGS

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _session_override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


class _FakeOllamaClient:
    """Заглушка `OllamaClient` для API-теста: считает вызовы и отдаёт валидный JSON."""

    calls: int = 0

    def __init__(self, settings: Settings, *, transport: Any = None) -> None:
        self._settings = settings
        self._transport = transport

    async def chat(self, messages: Any) -> tuple[str, str]:
        """Вернуть валидный JSON отчёта и фиксированное имя модели."""
        _ = messages
        type(self).calls += 1
        return json.dumps(_llm_payload(), ensure_ascii=False), "fake-model:1b"


async def test_read_report_is_missing_before_generation(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """`GET`-сценарий: отчёта нет — `report=None`, актуальный хэш, ничего не пишется."""
    issue = await _seed(db_session, factory)

    view = await read_issue_report(db_session, issue.id)

    assert view is not None
    assert view.report is None
    assert view.is_stale is False
    assert view.prompt_version == PROMPT_VERSION
    facts = await build_issue_facts(db_session, issue.id)
    assert facts is not None
    assert view.input_hash == compute_facts_hash(facts)
    assert await _rows(db_session) == []


async def test_generate_then_read_serves_report_from_cache(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """`POST` → `ready` без кэша, затем `GET` → тот же отчёт с `cached=True`."""
    issue = await _seed(db_session, factory)
    payload = _llm_payload()

    generated = await generate_issue_report(
        db_session, SETTINGS, issue.id, client=_ollama_client(payload)
    )

    assert generated is not None
    assert generated.report is not None
    report = generated.report
    assert report.source == "ollama"
    assert report.model_name == "test-model:1b"
    assert report.content.verdict == "neutral"
    assert report.content.summary == payload["summary"]
    assert report.cached is False
    assert report.is_stale is False
    assert report.fallback_reason is None
    assert generated.is_stale is False

    cached = await read_issue_report(db_session, issue.id)

    assert cached is not None
    assert cached.report is not None
    assert cached.report.cached is True
    assert cached.report.source == "ollama"
    assert cached.is_stale is False
    assert cached.input_hash == generated.input_hash
    assert cached.report.content.summary == payload["summary"]
    rows = await _rows(db_session)
    assert len(rows) == 1
    assert rows[0].source == "ollama"


async def test_generate_second_call_uses_cache_without_ollama(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Повторный `POST` по неизменным фактам не вызывает модель."""
    issue = await _seed(db_session, factory)
    first = await generate_issue_report(
        db_session, SETTINGS, issue.id, client=_ollama_client(_llm_payload())
    )
    assert first is not None and first.report is not None

    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Ollama не должна вызываться: {request.url}")

    second = await generate_issue_report(
        db_session,
        SETTINGS,
        issue.id,
        client=OllamaClient(SETTINGS, transport=httpx.MockTransport(handler)),
    )

    assert second is not None and second.report is not None
    assert second.report.cached is True
    assert second.report.source == "ollama"
    assert second.is_stale is False
    assert second.report.created_at == first.report.created_at
    assert len(await _rows(db_session)) == 1


async def test_force_regenerates_and_overwrites_saved_report(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """`force=true` перезаписывает `report_json`, модель и `created_at` (upsert)."""
    issue = await _seed(db_session, factory)
    first = await generate_issue_report(
        db_session, SETTINGS, issue.id, client=_ollama_client(_llm_payload())
    )
    assert first is not None and first.report is not None
    row_before = (await _rows(db_session))[0]
    row_id = row_before.id
    created_before = row_before.created_at
    summary_before = row_before.report_json["summary"]

    updated_payload = _llm_payload(
        verdict="attractive",
        verdict_label="Доходность оправдывает риск",
        summary="Отчёт перегенерирован после явного запроса force=true.",
    )
    second = await generate_issue_report(
        db_session,
        SETTINGS,
        issue.id,
        force=True,
        client=_ollama_client(updated_payload),
    )

    assert second is not None and second.report is not None
    assert second.report.cached is False
    assert second.report.content.verdict == "attractive"
    rows = await _rows(db_session)
    assert len(rows) == 1
    row_after = rows[0]
    assert row_after.id == row_id
    assert row_after.source == "ollama"
    assert row_after.model_name == "test-model:1b"
    assert row_after.generation_ms == second.report.generation_ms
    assert row_after.report_json["summary"] != summary_before
    assert row_after.report_json["summary"] == updated_payload["summary"]
    assert row_after.report_json["verdict"] == "attractive"
    assert row_after.created_at > created_before


async def test_broken_llm_answer_returns_fallback_without_caching(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Невалидный JSON: `fallback` + причина, в `issue_reports` ничего не пишется."""
    issue = await _seed(db_session, factory)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": "это не JSON"}})

    client = OllamaClient(SETTINGS, transport=httpx.MockTransport(handler))
    view = await generate_issue_report(db_session, SETTINGS, issue.id, client=client)

    assert view is not None
    assert view.report is not None
    report = view.report
    assert report.source == "fallback"
    assert report.model_name == FALLBACK_MODEL_NAME
    assert report.content.verdict in VERDICTS
    assert report.cached is False
    assert report.fallback_reason is not None
    assert "JSON" in report.fallback_reason
    assert await _rows(db_session) == []

    missing = await read_issue_report(db_session, issue.id)
    assert missing is not None
    assert missing.report is None


async def test_unreachable_ollama_returns_fallback_with_reason(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Недоступная Ollama: отчёт строится по правилам и не кэшируется."""
    issue = await _seed(db_session, factory)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Ollama недоступна")

    client = OllamaClient(SETTINGS, transport=httpx.MockTransport(handler))
    view = await generate_issue_report(db_session, SETTINGS, issue.id, client=client)

    assert view is not None
    assert view.report is not None
    assert view.report.source == "fallback"
    assert view.report.cached is False
    assert view.report.fallback_reason is not None
    assert "Ollama" in view.report.fallback_reason
    assert await _rows(db_session) == []


async def test_use_llm_false_returns_fallback_without_persisting(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """`use_llm=false`: детерминированный отчёт без сети, кэш не пополняется."""
    issue = await _seed(db_session, factory)

    view = await generate_issue_report(db_session, SETTINGS, issue.id, use_llm=False)

    assert view is not None
    assert view.report is not None
    assert view.report.source == "fallback"
    assert view.report.model_name == FALLBACK_MODEL_NAME
    assert view.report.cached is False
    assert view.report.fallback_reason is not None
    assert "use_llm" in view.report.fallback_reason

    facts = await build_issue_facts(db_session, issue.id)
    assert facts is not None
    assert facts.simulation is not None
    assert facts.rating is not None
    assert facts.financials is not None
    assert compute_facts_hash(facts) == view.input_hash
    assert await _rows(db_session) == []


async def test_changed_facts_mark_report_stale_and_generate_new_key(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Изменение метрик: `GET` видит `is_stale=true`, `POST` пишет новый ключ."""
    issue = await _seed(db_session, factory)
    first = await generate_issue_report(
        db_session, SETTINGS, issue.id, client=_ollama_client(_llm_payload())
    )
    assert first is not None and first.report is not None

    metrics = await db_session.get(IssueMetrics, issue.id)
    assert metrics is not None
    metrics.gross_xirr = Decimal("21.000000")
    await db_session.flush()

    stale = await read_issue_report(db_session, issue.id)

    assert stale is not None
    assert stale.report is not None
    assert stale.report.cached is True
    assert stale.is_stale is True
    assert stale.input_hash != stale.report.input_hash
    assert stale.input_hash != first.input_hash

    fresh = await generate_issue_report(
        db_session,
        SETTINGS,
        issue.id,
        client=_ollama_client(_llm_payload(summary="Отчёт по обновлённым фактам.")),
    )

    assert fresh is not None and fresh.report is not None
    assert fresh.report.cached is False
    assert fresh.is_stale is False
    rows = await _rows(db_session)
    assert len(rows) == 2
    assert {row.input_hash for row in rows} == {first.input_hash, fresh.input_hash}


async def test_fallback_rows_are_not_served_from_cache(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Старые `fallback`-записи не считаются кэшем: отчёт генерируется заново."""
    issue = await _seed(db_session, factory)
    facts = await build_issue_facts(db_session, issue.id)
    assert facts is not None
    input_hash = compute_facts_hash(facts)
    db_session.add(
        IssueReport(
            issue_id=issue.id,
            input_hash=input_hash,
            prompt_version=PROMPT_VERSION,
            source="fallback",
            model_name=FALLBACK_MODEL_NAME,
            report_json={
                "verdict": "cautious",
                "verdict_label": "Требуется дополнительная проверка",
                "summary": "Старый детерминированный отчёт.",
                "pros": ["Параметры выпуска сохранены"],
                "red_flags": [],
                "checklist": ["Сверить график выплат.", "Оценить ликвидность."],
            },
            generation_ms=0,
        )
    )
    await db_session.flush()

    missing = await read_issue_report(db_session, issue.id)

    assert missing is not None
    assert missing.report is None

    generated = await generate_issue_report(
        db_session, SETTINGS, issue.id, client=_ollama_client(_llm_payload())
    )

    assert generated is not None and generated.report is not None
    assert generated.report.source == "ollama"
    rows = await _rows(db_session)
    assert len(rows) == 1
    assert rows[0].source == "ollama"
    assert rows[0].input_hash == input_hash


async def test_report_flags_missing_rating_and_financials(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Без рейтинга, БФО и метрик отчёт прямо называет отсутствие данных."""
    issuer = await factory.issuer(db_session, risk_level=RiskLevel.MEDIUM)
    issue = await factory.issue(
        db_session,
        issuer,
        maturity_date=moscow_today() + timedelta(days=365),
    )
    issue.extraction_status = ExtractionStatus.COMPLETE
    await db_session.flush()

    facts = await build_issue_facts(db_session, issue.id)
    assert facts is not None
    assert facts.rating is None
    assert facts.financials is None
    assert facts.simulation is None
    assert facts.simulation_unavailable_reason is not None

    view = await generate_issue_report(db_session, SETTINGS, issue.id, use_llm=False)
    assert view is not None
    assert view.report is not None
    flags = " ".join(view.report.content.red_flags)
    assert "рейтинг" in flags
    assert "ГИР БО" in flags
    assert "Монте-Карло" in flags
    assert view.report.content.verdict in {"cautious", "high_risk"}


async def test_unknown_issue_returns_none(db_session: AsyncSession, factory: DbFactory) -> None:
    """Несуществующий выпуск — `None` для чтения и генерации (роутер даёт 404)."""
    assert await read_issue_report(db_session, 999_999) is None
    assert await generate_issue_report(db_session, SETTINGS, 999_999, use_llm=False) is None
    assert await _rows(db_session) == []


async def test_api_report_endpoints_missing_then_fallback_without_cache(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """`GET /report` читает кэш, `POST /report/generate` пишет только Ollama-отчёты."""
    issue = await _seed(db_session, factory)

    async with _api_client(db_session) as client:
        missing = await client.get(f"/api/v1/issues/{issue.id}/report")
        generated = await client.post(
            f"/api/v1/issues/{issue.id}/report/generate", params={"use_llm": False}
        )
        still_missing = await client.get(f"/api/v1/issues/{issue.id}/report")
        not_found = await client.get("/api/v1/issues/999999/report")
        not_found_generate = await client.post(
            "/api/v1/issues/999999/report/generate", params={"use_llm": False}
        )

    assert missing.status_code == 200
    missing_payload = missing.json()
    assert missing_payload["status"] == "missing"
    assert missing_payload["report"] is None
    assert missing_payload["cached"] is False
    assert missing_payload["is_stale"] is False
    assert len(missing_payload["input_hash"]) == 64

    assert generated.status_code == 200
    payload = generated.json()
    assert payload["status"] == "ready"
    assert payload["cached"] is False
    assert payload["is_stale"] is False
    assert payload["fallback_reason"]
    assert payload["report"]["source"] == "fallback"
    assert payload["report"]["model_name"] == FALLBACK_MODEL_NAME
    assert payload["report"]["verdict"] in VERDICTS
    assert payload["input_hash"] == missing_payload["input_hash"]

    assert still_missing.status_code == 200
    assert still_missing.json()["status"] == "missing"
    assert still_missing.json()["report"] is None
    assert not_found.status_code == 404
    assert not_found_generate.status_code == 404
    assert await _rows(db_session) == []


async def test_api_generate_then_cached_and_force(
    db_session: AsyncSession, factory: DbFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """API: `POST /generate` → `ready`, повтор → кэш, `force=true` → новая запись."""
    issue = await _seed(db_session, factory)
    _FakeOllamaClient.calls = 0
    monkeypatch.setattr("services.analyst.OllamaClient", _FakeOllamaClient)

    async with _api_client(db_session) as client:
        generated = await client.post(f"/api/v1/issues/{issue.id}/report/generate")
        cached = await client.post(f"/api/v1/issues/{issue.id}/report/generate")
        cached_get = await client.get(f"/api/v1/issues/{issue.id}/report")
        forced = await client.post(
            f"/api/v1/issues/{issue.id}/report/generate", params={"force": True}
        )

    assert generated.status_code == 200
    first_payload = generated.json()
    assert first_payload["status"] == "ready"
    assert first_payload["cached"] is False
    assert first_payload["is_stale"] is False
    assert first_payload["fallback_reason"] is None
    assert first_payload["report"]["source"] == "ollama"
    assert first_payload["report"]["model_name"] == "fake-model:1b"

    assert cached.status_code == 200
    assert cached.json()["cached"] is True
    assert cached.json()["report"]["generation_ms"] == first_payload["report"]["generation_ms"]

    assert cached_get.status_code == 200
    assert cached_get.json()["status"] == "ready"
    assert cached_get.json()["cached"] is True
    assert cached_get.json()["is_stale"] is False
    assert cached_get.json()["input_hash"] == first_payload["input_hash"]

    assert forced.status_code == 200
    assert forced.json()["cached"] is False
    assert _FakeOllamaClient.calls == 2
    assert len(await _rows(db_session)) == 1
