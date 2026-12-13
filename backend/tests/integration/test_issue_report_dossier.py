"""Интеграционные тесты ИИ-анализа на полном досье эмитента.

Проверяется, что `build_issue_facts` передаёт модели справку/историю компании,
все рейтинги, финансовые годы, выпуски, облигации MOEX, аудит и наблюдаемые
факты; что успешный ответ Ollama кэшируется по новой версии промпта; а старый
отчёт (другая версия/факты) помечается `is_stale`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings
from core.time import moscow_today
from db.models.audit import IssuerAudit
from db.models.report import IssueReport
from domain.analyst import PROMPT_VERSION, build_ollama_messages, compute_facts_hash
from domain.types import RiskLevel
from ingestion.company_profile import PublicCompanyProfile
from services.analyst import (
    OllamaClient,
    build_issue_facts,
    generate_issue_report,
    read_issue_report,
)
from tests.integration.conftest import DbFactory

LOCAL_SETTINGS = Settings(
    environment="local",
    ollama_base_url="http://ollama.test",
    ollama_model="test-model:1b",
    ollama_timeout_sec=5.0,
    company_profile_fetch_enabled=True,
    company_profile_timeout_seconds=1.0,
)

PROFILE_SUMMARY = (
    "ПАО «Досье Тест» — крупный эмитент ЦФА, основанный в 1999 году. "
    "Компания осуществляет лизинговую деятельность и развивает цифровые сервисы."
)


class _FakeProfileClient:
    """Публичная справка с подсчётом вызовов."""

    def __init__(self) -> None:
        self.calls = 0

    async def lookup(
        self, queries: Sequence[str], *, inn: str | None = None
    ) -> PublicCompanyProfile:
        """Вернуть фиксированную справку."""
        _ = queries, inn
        self.calls += 1
        return PublicCompanyProfile(status="ok", summary=PROFILE_SUMMARY)


class _RaisingProfileClient:
    """Клиент, который не должен вызываться при наличии кэша."""

    async def lookup(
        self, queries: Sequence[str], *, inn: str | None = None
    ) -> PublicCompanyProfile:
        """Любой вызов — ошибка теста."""
        raise AssertionError(f"Профиль должен быть в кэше: {queries} / {inn}")


def _llm_payload(**overrides: Any) -> dict[str, Any]:
    """Валидный JSON-ответ «Ollama»."""
    payload: dict[str, Any] = {
        "verdict": "neutral",
        "verdict_label": "Риск соразмерен доходности",
        "summary": "Досье учтено: рейтинг, финансы, облигации MOEX и аудит.",
        "pros": ["Действующий рейтинг AAA(RU)"],
        "red_flags": [],
        "checklist": ["Сверить график выплат с PDF.", "Проверить ликвидность облигаций."],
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

    return OllamaClient(LOCAL_SETTINGS, transport=httpx.MockTransport(handler))


async def _seed(session: AsyncSession, factory: DbFactory) -> Any:
    """Эмитент с рейтингом, БФО, двумя выпусками, облигацией и аудитом."""
    issuer = await factory.issuer(
        session,
        inn="7709999101",
        name="ПАО «Досье Тест»",
        short_name="Досье Тест",
        credit_rating=None,
        risk_level=RiskLevel.LOW,
    )
    await factory.rating(session, issuer, rating="AAA(RU)", outlook="Стабильный")
    await factory.financial(
        session,
        issuer,
        year=2025,
        revenue=Decimal("50000000000.00"),
        net_profit=Decimal("5000000000.00"),
        total_debt=Decimal("10000000000.00"),
        short_term_debt=Decimal("1000000000.00"),
        equity=Decimal("50000000000.00"),
        cash=Decimal("5000000000.00"),
        interest_expense=Decimal("1000000000.00"),
        profit_before_tax=Decimal("6000000000.00"),
    )
    issue = await factory.issue(
        session,
        issuer,
        external_id="DOSSIER-AI-01",
        maturity_date=moscow_today() + timedelta(days=365),
        is_demo=False,
    )
    await factory.issue(
        session,
        issuer,
        external_id="DOSSIER-AI-02",
        maturity_date=moscow_today() + timedelta(days=730),
        is_demo=False,
    )
    await factory.metrics(
        session,
        issue,
        gross_xirr=Decimal("18.500000"),
        net_xirr_13=Decimal("16.095000"),
    )
    await factory.bond(session, issuer, secid="DOSSEAIR01", ytm=Decimal("17.200000"))
    await factory.ofz_curve(session)
    await factory.key_rate(session, rate=Decimal("14.000000"))
    session.add(
        IssuerAudit(
            issuer_id=issuer.id,
            source_kind="girbo_excerpt",
            source_name="girbo.txt",
            period_key="2025",
            source_doc_hash="b" * 64,
            prompt_version="v1",
            source="ollama",
            model_name="qwen2.5:14b",
            risk_level="medium",
            audit_json={
                "report": {
                    "risk_level": "medium",
                    "summary": "Аудит выявил ковенант по кредиту.",
                    "red_flags": [
                        {
                            "text": "Ковенант по кредиту",
                            "quote": "ковенант",
                            "source_section": "debt",
                            "page": 1,
                            "quote_verified": True,
                            "note": None,
                        }
                    ],
                    "related_party_notes": [],
                    "contingent_liabilities_notes": [],
                    "audit_opinion_notes": [],
                },
                "fragments": [],
                "sections": ["debt"],
            },
            fragments_count=1,
            generation_ms=5,
        )
    )
    await session.flush()
    return issue


async def test_facts_include_full_dossier_context(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Факты содержат досье, а промпт — все его секции."""
    issue = await _seed(db_session, factory)
    client = _FakeProfileClient()

    facts = await build_issue_facts(
        db_session,
        issue.id,
        settings=LOCAL_SETTINGS,
        company_client=client,
    )

    assert facts is not None
    assert facts.company_profile.status == "ok"
    assert facts.company_profile.summary == PROFILE_SUMMARY
    assert facts.ratings_all and facts.ratings_all[0].code == "AAA(RU)"
    assert facts.financial_years and facts.financial_years[0].year == 2025
    assert facts.issues_aggregate.total >= 2
    assert facts.issues_overview
    # Целевой выпуск всегда входит в детализированный контекст (первым).
    assert facts.issues_overview[0].external_id == issue.external_id
    assert facts.moex_bonds and facts.moex_bonds[0].secid == "DOSSEAIR01"
    assert facts.dossier_facts
    assert facts.audit is not None and facts.audit.red_flags
    assert facts.dossier_notes is not None
    assert PROMPT_VERSION == "v4"

    prompt = build_ollama_messages(facts)[1]["content"]
    for key in (
        "company_profile",
        "ratings_all",
        "financial_years",
        "issues_aggregate",
        "issues_overview",
        "moex_bonds",
        "dossier_facts",
        "audit",
        "dossier_notes",
    ):
        assert f'"{key}"' in prompt
    assert client.calls == 1


async def test_generation_caches_report_and_reuses_profile_cache(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Успешный ответ Ollama кэшируется; профиль не запрашивается повторно."""
    issue = await _seed(db_session, factory)
    client = _FakeProfileClient()

    generated = await generate_issue_report(
        db_session,
        LOCAL_SETTINGS,
        issue.id,
        client=_ollama_client(_llm_payload()),
        company_client=client,
    )

    assert generated is not None and generated.report is not None
    assert generated.report.source == "ollama"
    assert generated.report.prompt_version == PROMPT_VERSION
    assert generated.report.cached is False
    assert generated.report.generation_ms >= 0
    assert client.calls == 1

    def forbidden_ollama(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Ollama не должна вызываться из кэша: {request.url}")

    cached = await generate_issue_report(
        db_session,
        LOCAL_SETTINGS,
        issue.id,
        client=OllamaClient(LOCAL_SETTINGS, transport=httpx.MockTransport(forbidden_ollama)),
        company_client=_RaisingProfileClient(),
    )

    assert cached is not None and cached.report is not None
    assert cached.report.cached is True
    assert cached.is_stale is False
    assert client.calls == 1

    read_view = await read_issue_report(db_session, issue.id)
    assert read_view is not None and read_view.report is not None
    assert read_view.report.cached is True
    assert read_view.is_stale is False


async def test_old_prompt_version_marks_report_stale(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Сохранённый отчёт старой версии промпта помечается `is_stale`."""
    issue = await _seed(db_session, factory)
    facts = await build_issue_facts(
        db_session,
        issue.id,
        settings=LOCAL_SETTINGS,
        company_client=_FakeProfileClient(),
    )
    assert facts is not None
    db_session.add(
        IssueReport(
            issue_id=issue.id,
            input_hash=compute_facts_hash(facts),
            prompt_version="v3",
            source="ollama",
            model_name="old-model:1b",
            report_json=_llm_payload(),
            generation_ms=10,
        )
    )
    await db_session.flush()

    view = await read_issue_report(db_session, issue.id)

    assert view is not None
    assert view.report is not None
    assert view.report.prompt_version == "v3"
    assert view.report.cached is True
    assert view.is_stale is True


async def test_changed_dossier_input_changes_facts_hash(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Новая облигация MOEX меняет досье и ключ кэша отчёта."""
    issue = await _seed(db_session, factory)
    client = _FakeProfileClient()
    before = await build_issue_facts(
        db_session,
        issue.id,
        settings=LOCAL_SETTINGS,
        company_client=client,
    )
    assert before is not None
    issuer = issue.issuer
    assert issuer is not None
    await factory.bond(db_session, issuer, secid="DOSSEAIR02", ytm=Decimal("19.500000"))
    await db_session.flush()

    after = await build_issue_facts(
        db_session,
        issue.id,
        settings=LOCAL_SETTINGS,
        company_client=_RaisingProfileClient(),
    )

    assert after is not None
    assert len(after.moex_bonds) > len(before.moex_bonds)
    assert compute_facts_hash(before) != compute_facts_hash(after)
