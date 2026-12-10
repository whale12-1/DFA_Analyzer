"""Интеграционные тесты разбора PDF и карточки выпуска (отдельная БД).

Проверяется связка «Raw → PyMuPDF → валидатор → dfa_issues/issuers/cashflows →
issue_metrics → GET /api/v1/issues/{id}» на реалистичных фикстурах ЦФА Хаб и
Токеон: обогащение полей, создание эмитента по ИНН из PDF, идемпотентность
повторного прогона, построение графика выплат и 404 для неизвестного выпуска.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_session, get_storage
from api.main import create_app
from core.config import Settings
from core.storage import LocalFileStorage, make_binary_storage_key
from core.time import now_utc
from db.models import CashFlowRecord, DfaIssue, Issuer, RawDocument
from domain.types import ExtractionStatus
from extraction.service import extract_pending_documents
from services.metrics import recompute_metrics
from tests.integration.conftest import DbFactory
from tests.pdf_helpers import (
    CFAHUB_BROKEN,
    CFAHUB_COMPLETE,
    TOKEON_FLOATER,
    render_fixture_pdf,
)

ASSUMED_KEY_RATE = Decimal("16.5")


async def _store_pdf(
    session: AsyncSession,
    storage: LocalFileStorage,
    *,
    fixture: str,
    external_id: str,
) -> RawDocument:
    """Положить реальный PDF фикстуры в хранилище и зарегистрировать в Raw."""
    data = render_fixture_pdf(fixture)
    key = make_binary_storage_key(source="ois_cfahub", payload=data, suffix="pdf")
    await storage.save(key, data)
    document = RawDocument(
        source="ois_cfahub",
        external_id=external_id,
        sha256=hashlib.sha256(data).hexdigest(),
        storage_path=key,
        content_type="application/pdf",
        raw_payload={"file_name": f"{external_id}.pdf"},
        fetched_at=now_utc(),
    )
    session.add(document)
    await session.flush()
    return document


async def _issue_with_document(
    session: AsyncSession,
    storage: LocalFileStorage,
    *,
    fixture: str,
    external_id: str,
    ois_name: str,
) -> DfaIssue:
    """Живой выпуск без параметров, но с сохранённым PDF решения."""
    document = await _store_pdf(session, storage, fixture=fixture, external_id=external_id)
    issue = DfaIssue(
        ois_name=ois_name,
        external_id=external_id,
        issuer_inn=None,
        issuer_name=None,
        title=f"Выпуск {external_id}",
        placement_price_percent=Decimal("100"),
        is_qualified_only=False,
        has_call_option=False,
        extraction_status=ExtractionStatus.NEEDS_EXTRACTION,
        is_demo=False,
        document_raw_id=document.id,
    )
    session.add(issue)
    await session.flush()
    return issue


async def test_extraction_enriches_cfahub_issue_and_builds_cashflows(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    issue = await _issue_with_document(
        db_session, storage, fixture=CFAHUB_COMPLETE, external_id="WBI-46", ois_name="ЦФА Хаб"
    )

    report = await extract_pending_documents(
        db_session, storage, assumed_key_rate_percent=ASSUMED_KEY_RATE
    )

    assert report.processed == 1
    assert report.complete == 1
    assert issue.extraction_status is ExtractionStatus.COMPLETE
    assert issue.nominal == Decimal("1000.00")
    assert issue.issue_volume == Decimal("100000000.00")
    assert issue.coupon_rate == Decimal("16")
    assert issue.placement_date == date(2026, 11, 30)
    assert issue.maturity_date == date(2027, 3, 9)
    assert issue.has_collateral is False
    assert issue.has_call_option is False
    assert issue.has_put_option is None
    assert issue.extracted_at is not None
    assert issue.legal_terms is not None
    codes = {item["code"] for item in issue.legal_terms}
    assert {"collateral_or_guarantee", "default_terms"} <= codes
    assert all(item["quote"] for item in issue.legal_terms)

    flows = list(
        await db_session.scalars(
            select(CashFlowRecord)
            .where(CashFlowRecord.issue_id == issue.id)
            .order_by(CashFlowRecord.payment_date)
        )
    )
    assert len(flows) == 3  # 2 купона + погашение
    assert str(flows[-1].flow_type) == "redemption"
    assert flows[-1].payment_date == issue.maturity_date


async def test_extraction_is_idempotent(db_session: AsyncSession, tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    await _issue_with_document(
        db_session, storage, fixture=CFAHUB_COMPLETE, external_id="WBI-47", ois_name="ЦФА Хаб"
    )
    await extract_pending_documents(db_session, storage, assumed_key_rate_percent=ASSUMED_KEY_RATE)
    counters = {
        "cashflows": await db_session.scalar(select(func.count()).select_from(CashFlowRecord)),
        "issuers": await db_session.scalar(select(func.count()).select_from(Issuer)),
        "issues": await db_session.scalar(select(func.count()).select_from(DfaIssue)),
    }

    second = await extract_pending_documents(
        db_session, storage, assumed_key_rate_percent=ASSUMED_KEY_RATE, force=True
    )

    assert second.processed == 1
    assert second.cashflows_written == 0
    assert second.issuers_created == 0
    assert (
        await db_session.scalar(select(func.count()).select_from(CashFlowRecord))
        == counters["cashflows"]
    )
    assert await db_session.scalar(select(func.count()).select_from(Issuer)) == counters["issuers"]
    assert await db_session.scalar(select(func.count()).select_from(DfaIssue)) == counters["issues"]


async def test_extraction_links_issuer_inn_from_tokeon_pdf(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    issue = await _issue_with_document(
        db_session, storage, fixture=TOKEON_FLOATER, external_id="GTLK5", ois_name="Токеон"
    )

    report = await extract_pending_documents(
        db_session, storage, assumed_key_rate_percent=ASSUMED_KEY_RATE
    )

    assert report.complete == 1
    assert report.issuers_created == 1
    # ИНН эмитента из раздела 2, а не ИНН оператора (9722023772).
    assert issue.issuer_inn == "7720261827"
    issuer = await db_session.scalar(select(Issuer).where(Issuer.inn == "7720261827"))
    assert issuer is not None and issuer.is_demo is False
    assert issuer.ogrn == "1027739407189"
    assert issue.floater_spread == Decimal("3.5")
    assert issue.has_call_option is True
    assert issue.has_collateral is False


async def test_broken_pdf_marks_issue_needs_review(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    issue = await _issue_with_document(
        db_session, storage, fixture=CFAHUB_BROKEN, external_id="BROKEN-1", ois_name="ЦФА Хаб"
    )

    report = await extract_pending_documents(
        db_session, storage, assumed_key_rate_percent=ASSUMED_KEY_RATE
    )

    assert report.needs_review == 1
    assert issue.extraction_status is ExtractionStatus.NEEDS_REVIEW
    assert issue.extraction_notes is not None
    codes = {item["code"] for item in issue.extraction_notes}
    assert {"invalid_inn", "volume_mismatch", "dates_order"} <= codes
    assert issue.issuer_inn is None
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(CashFlowRecord)
            .where(CashFlowRecord.issue_id == issue.id)
        )
        == 0
    )


async def test_api_issue_card_returns_terms_cashflows_and_metrics(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    issue = await _issue_with_document(
        db_session, storage, fixture=CFAHUB_COMPLETE, external_id="WBI-48", ois_name="ЦФА Хаб"
    )
    await extract_pending_documents(db_session, storage, assumed_key_rate_percent=ASSUMED_KEY_RATE)
    await factory.key_rate(db_session)
    await factory.ofz_curve(db_session)
    await recompute_metrics(db_session, as_of=date(2026, 12, 10))

    app = create_app(Settings(environment="ci", storage_dir=str(tmp_path)))

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_storage] = lambda: storage

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get(f"/api/v1/issues/{issue.id}")
        not_found = await client.get("/api/v1/issues/999999")

    assert response.status_code == 200
    payload = response.json()
    assert payload["external_id"] == "WBI-48"
    assert payload["nominal"] == "1000.00"
    assert payload["issue_volume"] == "100000000.00"
    assert payload["coupon_rate"] == "16.0000"
    assert payload["has_collateral"] is False
    assert payload["has_put_option"] is None
    assert payload["has_document"] is True
    assert payload["document_url"] == f"/api/v1/issues/{issue.id}/document"
    assert len(payload["cashflows"]) == 3
    assert {item["flow_type"] for item in payload["cashflows"]} == {"coupon", "redemption"}
    assert {item["code"] for item in payload["legal_terms"]} >= {
        "collateral_or_guarantee",
        "default_terms",
    }
    assert payload["metrics"]["gross_xirr"] is not None
    assert payload["metrics"]["spread_to_ofz_bps"] is not None
    assert not_found.status_code == 404
