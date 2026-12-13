"""Интеграционные тесты полного досье эмитента (`services.dossier`).

Проверяется сборка из БД/PDF/MOEX/рейтингов/аудита, приоритет загруженного
отчёта над публичным источником, честная фиксация недоступного источника и
кэширование справки в `issuer_profiles` (включая неудачу).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings
from core.storage import LocalFileStorage, make_binary_storage_key
from core.time import now_utc
from db.models.audit import IssuerAudit
from db.models.profile import IssuerProfileRecord
from db.models.raw import RawDocument
from domain.types import CouponType, RiskLevel
from ingestion.company_profile import PublicCompanyProfile
from services.dossier import build_issuer_dossier
from tests.integration.conftest import DbFactory

LOCAL_SETTINGS = Settings(
    environment="local",
    company_profile_fetch_enabled=True,
    company_profile_timeout_seconds=1.0,
    company_profile_cache_days=90,
)

PROFILE_SUMMARY = (
    "ПАО «Тест Досье» — крупный эмитент цифровых финансовых активов, "
    "основанный в 1999 году. Компания осуществляет лизинговую деятельность "
    "и развивает цифровые сервисы для корпоративных клиентов."
)


class _FakeProfileClient:
    """Заглушка публичного клиента справки с подсчётом вызовов."""

    def __init__(self, result: PublicCompanyProfile) -> None:
        self.result = result
        self.calls = 0
        self.queries: list[str] = []

    async def lookup(
        self, queries: Sequence[str], *, inn: str | None = None
    ) -> PublicCompanyProfile:
        """Вернуть заранее заданный результат и посчитать вызов."""
        _ = inn
        self.calls += 1
        self.queries = list(queries)
        return self.result


class _RaisingProfileClient:
    """Клиент, который падает при вызове: кэш должен предотвратить сеть."""

    async def lookup(
        self, queries: Sequence[str], *, inn: str | None = None
    ) -> PublicCompanyProfile:
        """Любой вызов — ошибка теста."""
        raise AssertionError(f"Публичный источник не должен вызываться: {queries} / {inn}")


async def _seed_issuer(session: AsyncSession, factory: DbFactory) -> tuple[Any, Any, Any]:
    """Эмитент с рейтингом, БФО, выпуском, облигацией MOEX и аудитом."""
    issuer = await factory.issuer(
        session,
        inn="7709999001",
        name="ПАО «Тест Досье»",
        short_name="Тест Досье",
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
        receivables=Decimal("3000000000.00"),
    )
    issue = await factory.issue(
        session,
        issuer,
        external_id="DOSSIER-01",
        coupon_type=CouponType.FIXED,
        coupon_rate=Decimal("18.500000"),
        placement_date=date(2026, 1, 20),
        maturity_date=date(2027, 1, 20),
        is_demo=False,
    )
    issue.legal_terms = [
        {
            "code": "collateral_or_guarantee",
            "title": "Обеспечение выпуска",
            "detected": True,
            "quote": "Выпуск обеспечен поручительством эмитента.",
            "page": 2,
        }
    ]
    await factory.metrics(
        session,
        issue,
        gross_xirr=Decimal("18.500000"),
        net_xirr_13=Decimal("16.095000"),
    )
    bond = await factory.bond(session, issuer, secid="TESTDOS01", ytm=Decimal("17.200000"))
    await factory.ofz_curve(session)
    session.add(
        IssuerAudit(
            issuer_id=issuer.id,
            source_kind="girbo_excerpt",
            source_name="girbo-excerpt.txt",
            period_key="2025",
            source_doc_hash="a" * 64,
            prompt_version="v1",
            source="ollama",
            model_name="qwen2.5:14b",
            risk_level="medium",
            audit_json={
                "report": {
                    "risk_level": "medium",
                    "summary": "Аудит выявил ковенанты по кредитам.",
                    "red_flags": [
                        {
                            "text": "Ковенант по кредитному договору",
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
                "fragments": [{"kind": "debt", "page": 1, "chars": 100}],
                "sections": ["debt"],
            },
            fragments_count=1,
            generation_ms=10,
        )
    )
    await session.flush()
    return issuer, issue, bond


async def test_dossier_collects_db_pdf_moex_ratings_audit_and_caches_profile(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Досье собирает все источники, а публичная справка кэшируется в БД."""
    issuer, issue, bond = await _seed_issuer(db_session, factory)
    client = _FakeProfileClient(
        PublicCompanyProfile(
            status="ok",
            title="Тест Досье",
            summary=PROFILE_SUMMARY,
            source_url="https://ru.wikipedia.org/wiki/Тест_Досье",
        )
    )

    dossier = await build_issuer_dossier(
        db_session,
        issuer_id=issuer.id,
        settings=LOCAL_SETTINGS,
        profile_client=client,
        allow_public_fetch=True,
    )

    assert dossier is not None
    assert dossier.company_profile.status == "ok"
    assert dossier.company_profile.source == "wikipedia"
    assert dossier.company_profile.summary == PROFILE_SUMMARY
    assert dossier.best_rating is not None
    assert dossier.best_rating.rating == "AAA(RU)"
    assert dossier.financials and dossier.financials[0].year == 2025
    assert len(dossier.issues) == 1
    assert dossier.issues[0].issue_id == issue.id
    assert dossier.issues[0].legal_terms[0].detected is True
    assert dossier.moex_bonds and dossier.moex_bonds[0].secid == bond.secid
    assert dossier.moex_bonds[0].spread_to_ofz_bps is not None
    assert dossier.moex_gspread_bps is not None
    codes = {fact.code for fact in dossier.facts}
    assert "moex_gspread" in codes
    assert dossier.audit is not None
    assert dossier.audit.risk_level == "medium"
    assert dossier.audit.red_flags
    assert any("аудит" in note.casefold() for note in dossier.notes) is False
    assert client.calls == 1

    cached = await build_issuer_dossier(
        db_session,
        issuer_id=issuer.id,
        settings=LOCAL_SETTINGS,
        profile_client=_RaisingProfileClient(),
        allow_public_fetch=True,
    )

    assert cached is not None
    assert cached.company_profile.summary == PROFILE_SUMMARY
    assert client.calls == 1
    rows = list((await db_session.scalars(select(IssuerProfileRecord))).all())
    assert len(rows) == 1
    assert rows[0].source == "wikipedia"
    assert rows[0].status == "ok"


async def test_dossier_handles_unavailable_public_source_and_caches_failure(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Недоступный источник: честный статус, причина в notes и кэш неудачи."""
    issuer = await factory.issuer(
        db_session,
        inn="7709999002",
        name="ООО «Без Справки»",
        short_name="Без Справки",
        credit_rating=None,
        risk_level=RiskLevel.MEDIUM,
    )
    client = _FakeProfileClient(
        PublicCompanyProfile(status="unavailable", reason="источник вернул HTTP 503")
    )

    dossier = await build_issuer_dossier(
        db_session,
        issuer_id=issuer.id,
        settings=LOCAL_SETTINGS,
        profile_client=client,
        allow_public_fetch=True,
    )

    assert dossier is not None
    assert dossier.company_profile.status == "unavailable"
    assert dossier.company_profile.reason == "источник вернул HTTP 503"
    assert any("недоступна" in note for note in dossier.notes)
    assert client.calls == 1

    again = await build_issuer_dossier(
        db_session,
        issuer_id=issuer.id,
        settings=LOCAL_SETTINGS,
        profile_client=_RaisingProfileClient(),
        allow_public_fetch=True,
    )

    assert again is not None
    assert again.company_profile.status == "unavailable"
    assert client.calls == 1
    row = await db_session.scalar(
        select(IssuerProfileRecord).where(IssuerProfileRecord.issuer_inn == issuer.inn)
    )
    assert row is not None
    assert row.status == "unavailable"
    assert row.reason == "источник вернул HTTP 503"


async def test_dossier_prefers_uploaded_report_over_public_source(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Загруженный отчёт эмитента даёт историю компании; сеть не вызывается."""
    issuer = await factory.issuer(
        db_session,
        inn="7709999003",
        name="ПАО «Отчётный Эмитент»",
        short_name="Отчётный Эмитент",
        credit_rating=None,
        risk_level=RiskLevel.LOW,
    )
    text = (
        "ПАО «Отчётный Эмитент» основано в 1999 году и является крупным "
        "эмитентом цифровых финансовых активов. Компания осуществляет "
        "лизинговую деятельность и развивает цифровые сервисы для клиентов. "
        "Группа обслуживает более миллиона корпоративных клиентов."
    ).encode()
    storage = LocalFileStorage(tmp_path)
    key = make_binary_storage_key(source="issuer_report", payload=text, suffix="txt")
    await storage.save(key, text)
    db_session.add(
        RawDocument(
            source="issuer_report",
            external_id=f"inn:{issuer.inn}:annual",
            sha256=hashlib.sha256(text).hexdigest(),
            storage_path=key,
            content_type="text/plain",
            raw_payload={"report_kind": "annual", "issuer_inn": issuer.inn},
            fetched_at=now_utc(),
        )
    )
    await db_session.flush()
    client = _FakeProfileClient(PublicCompanyProfile(status="ok", summary=PROFILE_SUMMARY))

    dossier = await build_issuer_dossier(
        db_session,
        issuer_id=issuer.id,
        settings=LOCAL_SETTINGS,
        storage=storage,
        profile_client=client,
        allow_public_fetch=True,
    )

    assert dossier is not None
    assert dossier.company_profile.status == "ok"
    assert dossier.company_profile.source == "issuer_report"
    assert dossier.company_profile.history
    assert "основано в 1999" in (dossier.company_profile.summary or "")
    assert client.calls == 0
