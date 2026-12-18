"""Интеграционные тесты нормализатора ОИС: идемпотентность и статусы полноты."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.time import now_utc
from db.models import CashFlowRecord, DfaIssue, IssueMetrics, Issuer, RawDocument
from domain.types import (
    CouponType,
    ExtractionStatus,
    MetricsSkipReason,
    ValidationStatus,
)
from ingestion.ois.base import RawOisIssue
from ingestion.ois.normalizer import normalize_and_upsert, normalize_raw_issue
from services.metrics import recompute_metrics

ASSUMED_KEY_RATE = Decimal("16.50")


def _complete_raw() -> RawOisIssue:
    """Полный выпуск: фикс 20% с календарём выплат (как отдаёт Токеон)."""
    return RawOisIssue(
        ois_name="Токеон",
        external_id="TEST-FIX-1",
        title="ТЕСТ-1",
        source_url="https://tokeon.ru/vypuski/dfa/TEST-FIX-1",
        pdf_url="https://userapi.tokeon.ru/files/shared/x/decision.pdf",
        issuer_name="ПАО «Тестовый Эмитент»",
        coupon_type=CouponType.FIXED,
        nominal=Decimal("1000"),
        issue_volume=Decimal("1000000"),
        placement_price_percent=Decimal("100"),
        coupon_rate=Decimal("20"),
        placement_date=date(2026, 1, 1),
        maturity_date=date(2026, 7, 1),
        payment_dates=(date(2026, 4, 1), date(2026, 7, 1)),
        status="issued",
    )


def _incomplete_raw() -> RawOisIssue:
    """Выпуск без номинала и ставки — параметры есть только в PDF."""
    return RawOisIssue(
        ois_name="ЦФА Хаб",
        external_id="99641/IssueDecision_AFKS_38",
        title="АФК Система: Решение № 38 от 01.12.2026",
        source_url="https://cfahub.ru",
        pdf_url="https://img.cfahub.ru/files/emission/99641/IssueDecision_AFKS_38.pdf",
        issuer_name="АФК Система",
        status="active",
    )


async def _raw_document(session: AsyncSession, *, external_id: str) -> RawDocument:
    """Зарегистрировать строку Raw (файл в хранилище этим тестам не нужен)."""
    document = RawDocument(
        source="ois_tokeon",
        external_id=external_id,
        sha256="0" * 64,
        storage_path=f"raw/ois_tokeon/00/{'0' * 64}.pdf",
        content_type="application/pdf",
        raw_payload={"file_name": "decision.pdf", "content_type": "pdf"},
        fetched_at=now_utc(),
    )
    session.add(document)
    await session.flush()
    return document


async def test_normalize_is_idempotent(db_session: AsyncSession) -> None:
    document = await _raw_document(db_session, external_id="TEST-FIX-1")
    normalized = [normalize_raw_issue(_complete_raw(), assumed_key_rate_percent=ASSUMED_KEY_RATE)]

    first = await normalize_and_upsert(
        db_session,
        ois_name="Токеон",
        normalized=normalized,
        document_ids={"TEST-FIX-1": document.id},
    )
    second = await normalize_and_upsert(
        db_session,
        ois_name="Токеон",
        normalized=normalized,
        document_ids={"TEST-FIX-1": document.id},
    )

    assert (first.issues_created, first.issues_updated) == (1, 0)
    assert (second.issues_created, second.issues_updated) == (0, 1)
    assert first.complete == 1
    assert second.cashflows_written == first.cashflows_written == 3
    assert second.cashflows_deleted == 0

    issues = (
        await db_session.scalars(select(DfaIssue).where(DfaIssue.external_id == "TEST-FIX-1"))
    ).all()
    assert len(issues) == 1
    issue = issues[0]
    assert issue.extraction_status is ExtractionStatus.COMPLETE
    assert issue.validation_status is ValidationStatus.VALIDATED
    assert issue.is_demo is False
    assert issue.document_raw_id == document.id
    assert issue.source_url is not None
    # ИНН не выдуман: в каталоге его не было — остаётся NULL.
    assert issue.issuer_inn is None
    assert issue.issuer_name == "ПАО «Тестовый Эмитент»"

    flows = (
        await db_session.scalars(select(CashFlowRecord).where(CashFlowRecord.issue_id == issue.id))
    ).all()
    assert len(flows) == 3


async def test_needs_extraction_issue_has_no_cashflows_and_no_metrics(
    db_session: AsyncSession,
) -> None:
    document = await _raw_document(db_session, external_id="99641/IssueDecision_AFKS_38")
    normalized = [normalize_raw_issue(_incomplete_raw(), assumed_key_rate_percent=ASSUMED_KEY_RATE)]

    report = await normalize_and_upsert(
        db_session,
        ois_name="ЦФА Хаб",
        normalized=normalized,
        document_ids={"99641/IssueDecision_AFKS_38": document.id},
    )

    assert report.needs_extraction == 1
    assert report.complete == 0
    issue = await db_session.scalar(
        select(DfaIssue).where(DfaIssue.external_id == "99641/IssueDecision_AFKS_38")
    )
    assert issue is not None
    assert issue.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
    assert issue.validation_status is ValidationStatus.REQUIRES_REVIEW
    assert issue.coupon_type is None
    assert issue.nominal is None
    assert issue.maturity_date is None
    assert issue.document_raw_id == document.id

    flows = (
        await db_session.scalars(select(CashFlowRecord).where(CashFlowRecord.issue_id == issue.id))
    ).all()
    assert flows == []

    # Пересчёт метрик не падает: строка метрик создаётся с причиной пропуска
    # (needs_extraction), чтобы отсутствие доходности не выглядело как «ноль».
    metrics = await recompute_metrics(db_session, as_of=date(2026, 12, 9))
    assert metrics.metrics_written == 0
    assert metrics.issues_skipped == 1
    assert metrics.issues_total == 1
    assert metrics.skip_reasons == {"needs_extraction": 1}
    stored = await db_session.scalar(select(IssueMetrics).where(IssueMetrics.issue_id == issue.id))
    assert stored is not None
    assert stored.gross_xirr is None
    assert stored.metrics_skip_reason is MetricsSkipReason.NEEDS_EXTRACTION
    assert await db_session.scalar(select(func.count()).select_from(Issuer)) == 0


async def test_issuer_created_only_for_valid_inn(db_session: AsyncSession) -> None:
    base = _complete_raw()
    with_inn = RawOisIssue(
        ois_name=base.ois_name,
        external_id="TEST-WITH-INN",
        title=base.title,
        issuer_name="ПАО «Северсталь»",
        issuer_inn="3528000597",
        coupon_type=base.coupon_type,
        nominal=base.nominal,
        placement_price_percent=base.placement_price_percent,
        coupon_rate=base.coupon_rate,
        placement_date=base.placement_date,
        maturity_date=base.maturity_date,
        payment_dates=base.payment_dates,
    )
    broken = RawOisIssue(
        ois_name=base.ois_name,
        external_id="TEST-BAD-INN",
        title=base.title,
        issuer_name="ООО «Битый ИНН»",
        issuer_inn="1234567890",
        coupon_type=base.coupon_type,
        nominal=base.nominal,
        placement_price_percent=base.placement_price_percent,
        coupon_rate=base.coupon_rate,
        placement_date=base.placement_date,
        maturity_date=base.maturity_date,
        payment_dates=base.payment_dates,
    )
    normalized = [
        normalize_raw_issue(with_inn, assumed_key_rate_percent=ASSUMED_KEY_RATE),
        normalize_raw_issue(broken, assumed_key_rate_percent=ASSUMED_KEY_RATE),
    ]

    report = await normalize_and_upsert(
        db_session, ois_name="Токеон", normalized=normalized, document_ids={}
    )

    assert report.issuers_created == 1
    issuer = await db_session.scalar(select(Issuer).where(Issuer.inn == "3528000597"))
    assert issuer is not None
    assert issuer.is_demo is False
    bad_issue = await db_session.scalar(
        select(DfaIssue).where(DfaIssue.external_id == "TEST-BAD-INN")
    )
    assert bad_issue is not None
    assert bad_issue.issuer_inn is None


async def test_metrics_are_computed_for_complete_live_issue(db_session: AsyncSession) -> None:
    normalized = [normalize_raw_issue(_complete_raw(), assumed_key_rate_percent=ASSUMED_KEY_RATE)]
    await normalize_and_upsert(
        db_session, ois_name="Токеон", normalized=normalized, document_ids={}
    )

    report = await recompute_metrics(db_session, as_of=date(2026, 2, 1))

    assert report.metrics_written == 1
    assert report.issues_total == 1


def test_normalize_discards_non_positive_nominal() -> None:
    """Нулевой и отрицательный номинал не сохраняются в БД и переводят выпуск в needs_extraction."""
    base = _complete_raw()
    for bad_nominal in (Decimal("0"), Decimal("-100")):
        raw = RawOisIssue(
            ois_name=base.ois_name,
            external_id="TEST-ZERO-NOM",
            title=base.title,
            issuer_name=base.issuer_name,
            coupon_type=base.coupon_type,
            nominal=bad_nominal,
            placement_price_percent=base.placement_price_percent,
            coupon_rate=base.coupon_rate,
            placement_date=base.placement_date,
            maturity_date=base.maturity_date,
            payment_dates=base.payment_dates,
        )
        normalized = normalize_raw_issue(raw, assumed_key_rate_percent=ASSUMED_KEY_RATE)
        assert normalized.nominal is None
        assert normalized.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
        assert "nominal" in normalized.missing_fields
        assert normalized.cashflows == ()
