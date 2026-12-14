"""Оркестрация одного провайдера ОИС: каталог → Raw → нормализация в БД.

Слой `ingestion` знает про `db` и `domain`, поэтому здесь живёт связка
«коннектор → raw_documents → dfa_issues/cashflows». Сервисный слой и API
этот модуль не используют: они читают уже материализованные таблицы.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import moscow_today, now_utc
from db.models.cashflow import CashFlowRecord
from db.models.issue import DfaIssue
from ingestion.archive import ArchiveError
from ingestion.http import MarketHttpError
from ingestion.ois.base import BaseOisConnector, OisCatalog, RawOisIssue
from ingestion.ois.normalizer import NormalizeReport, normalize_and_upsert, normalize_raw_issue
from ingestion.raw import (
    RawDocumentError,
    find_raw_document,
    json_payload,
    store_raw_binary_document,
    store_raw_document,
)

logger = structlog.get_logger(__name__)

#: Расширение файла снимка каталога по его `Content-Type`.
SNAPSHOT_SUFFIXES: dict[str, str] = {"text/html": "html", "application/json": "json"}


@dataclass(frozen=True, slots=True)
class OisSyncResult:
    """Итог синхронизации одной площадки."""

    ois_name: str
    source: str
    issues_fetched: int
    documents_stored: int
    documents_reused: int
    report: NormalizeReport
    catalog_raw_created: bool
    #: Сколько документов пропущено (битый файл или недоступная ссылка).
    documents_skipped: int = 0

    @property
    def issues_written(self) -> int:
        """Сколько выпусков записано в аналитические таблицы."""
        return self.report.issues_total

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines = [
            (
                f"{self.ois_name}: найдено {self.issues_fetched} выпусков, "
                f"записано {self.issues_written}"
            ),
            (
                f"  PDF: скачано {self.documents_stored}, "
                f"переиспользовано из хранилища {self.documents_reused}"
                + (f", пропущено {self.documents_skipped}" if self.documents_skipped else "")
            ),
        ]
        lines.extend(f"  {line}" for line in self.report.as_lines())
        return lines


async def _with_stored_fields(
    session: AsyncSession,
    *,
    ois_name: str,
    issue: RawOisIssue,
) -> RawOisIssue:
    """Дополнить сырой выпуск уже сохранёнными полями каталога/PDF.

    Каталоги без публичных реквизитов (А-Токен: только ссылка на ZIP) не должны
    «обнулять» параметры, которые уже извлечены из PDF и лежат в ``dfa_issues``:
    повторный ``sync-ois`` обязан быть идемпотентным, а не сбрасывать выпуск в
    ``needs_extraction``. Приоритет остаётся у источника: его непустые значения
    не перекрываются. Даты выплат при необходимости восстанавливаются из
    ``cashflows``, чтобы нормализатор пересобрал тот же график.
    """
    existing = await session.scalar(
        select(DfaIssue).where(
            DfaIssue.ois_name == ois_name,
            DfaIssue.external_id == issue.external_id,
        )
    )
    if existing is None:
        return issue

    payment_dates = issue.payment_dates
    if not payment_dates:
        stored_dates = await session.scalars(
            select(CashFlowRecord.payment_date).where(CashFlowRecord.issue_id == existing.id)
        )
        payment_dates = tuple(sorted(set(stored_dates)))

    return replace(
        issue,
        issuer_name=issue.issuer_name or existing.issuer_name,
        issuer_inn=issue.issuer_inn or existing.issuer_inn,
        coupon_type=issue.coupon_type or existing.coupon_type,
        nominal=issue.nominal if issue.nominal is not None else existing.nominal,
        issue_volume=issue.issue_volume
        if issue.issue_volume is not None
        else existing.issue_volume,
        placement_price_percent=(
            issue.placement_price_percent
            if issue.placement_price_percent is not None
            else existing.placement_price_percent
        ),
        coupon_rate=issue.coupon_rate if issue.coupon_rate is not None else existing.coupon_rate,
        floater_spread=(
            issue.floater_spread if issue.floater_spread is not None else existing.floater_spread
        ),
        placement_date=issue.placement_date or existing.placement_date,
        maturity_date=issue.maturity_date or existing.maturity_date,
        subscription_end_date=issue.subscription_end_date or existing.subscription_end_date,
        payment_dates=payment_dates,
        is_qualified_only=issue.is_qualified_only or existing.is_qualified_only,
        has_call_option=issue.has_call_option or existing.has_call_option,
        status=issue.status or existing.status,
    )


async def sync_ois_connector(
    session: AsyncSession,
    storage: FileStorage,
    *,
    connector: BaseOisConnector,
    limit: int,
    assumed_key_rate_percent: Decimal,
    today: date | None = None,
) -> OisSyncResult:
    """Полный проход по одной площадке: каталог, PDF, нормализация (идемпотентно)."""
    catalog = await connector.fetch_catalog(limit=limit)
    day = today or moscow_today()

    catalog_raw_created = await _store_catalog_snapshot(
        session,
        storage,
        connector=connector,
        catalog=catalog,
        external_id=f"catalog:{day.isoformat()}",
        fetched_at=now_utc(),
    )

    document_ids: dict[str, int] = {}
    stored = 0
    reused = 0
    skipped = 0
    for issue in catalog.issues:
        try:
            document = await connector.fetch_document(session, storage, issue=issue)
        except (ArchiveError, RawDocumentError, MarketHttpError) as exc:
            # Один битый или недоступный файл не должен обнулять площадку:
            # выпуск остаётся в каталоге со статусом `needs_extraction` без
            # привязанного документа, а причина видна в логах.
            skipped += 1
            logger.warning(
                "ois_document_skipped",
                ois=connector.slug,
                external_id=issue.external_id,
                url=issue.pdf_url,
                error=type(exc).__name__,
                detail=str(exc)[:300],
            )
            continue
        if document is None:
            continue
        document_ids[issue.external_id] = document.raw_document_id
        if document.reused:
            reused += 1
        else:
            stored += 1

    normalized = [
        normalize_raw_issue(
            await _with_stored_fields(session, ois_name=connector.ois_name, issue=issue),
            assumed_key_rate_percent=assumed_key_rate_percent,
        )
        for issue in catalog.issues
    ]
    report = await normalize_and_upsert(
        session,
        ois_name=connector.ois_name,
        normalized=normalized,
        document_ids=document_ids,
    )

    logger.info(
        "ois_sync_finished",
        ois=connector.slug,
        issues=len(catalog.issues),
        documents_stored=stored,
        documents_reused=reused,
        documents_skipped=skipped,
        complete=report.complete,
        needs_extraction=report.needs_extraction,
    )
    return OisSyncResult(
        ois_name=connector.ois_name,
        source=connector.source,
        issues_fetched=len(catalog.issues),
        documents_stored=stored,
        documents_reused=reused,
        report=report,
        catalog_raw_created=catalog_raw_created,
        documents_skipped=skipped,
    )


async def _store_catalog_snapshot(
    session: AsyncSession,
    storage: FileStorage,
    *,
    connector: BaseOisConnector,
    catalog: OisCatalog,
    external_id: str,
    fetched_at: datetime,
) -> bool:
    """Идемпотентно сохранить снимок каталога в контур Raw.

    JSON-каталоги (Токеон, ЦФА Хаб) пишутся в ``raw_payload`` как раньше.
    Статические HTML-страницы (СПБ Биржа — 2.9 МБ, ВТБ — 160 КБ) сохраняются
    **файлом** в ``FileStorage``: раздувать JSONB целой страницей нельзя, а
    SHA-256 от HTML делает повторный прогон бесшовным.

    :returns: ``True``, если создана новая строка Raw; ``False`` — снимок уже был.
    """
    if catalog.raw_bytes is None:
        return await store_raw_document(
            session,
            storage,
            source=connector.source,
            external_id=external_id,
            content_type="application/json",
            payload=json_payload(source_url=catalog.source_url, document=catalog.payload),
            fetched_at=fetched_at,
        )

    digest = hashlib.sha256(catalog.raw_bytes).hexdigest()
    existing = await find_raw_document(
        session,
        source=connector.source,
        external_id=external_id,
        content_type=catalog.raw_content_type,
    )
    # Снимок страницы — **на дату** (`external_id = catalog:<день>`): разметка ОИС
    # содержит изменчивые токены, поэтому SHA-256 у двух запросов подряд разный,
    # а повторный прогон в тот же день не должен складывать в Raw новые копии
    # многомегабайтной страницы.
    if existing is not None and await storage.exists(existing.storage_path):
        logger.debug(
            "ois_catalog_snapshot_unchanged",
            ois=connector.slug,
            external_id=external_id,
            sha256=existing.sha256[:12],
        )
        return False

    payload: dict[str, Any] = (
        dict(catalog.payload)
        if isinstance(catalog.payload, dict)
        else {"source_url": catalog.source_url, "document": catalog.payload}
    )
    payload.setdefault("snapshot_sha256", digest)
    payload.setdefault("snapshot_size_bytes", len(catalog.raw_bytes))
    await store_raw_binary_document(
        session,
        storage,
        source=connector.source,
        external_id=external_id,
        content_type=catalog.raw_content_type,
        data=catalog.raw_bytes,
        payload=payload,
        fetched_at=fetched_at,
        suffix=SNAPSHOT_SUFFIXES.get(catalog.raw_content_type, "bin"),
    )
    return True
