"""Оркестрация одного провайдера ОИС: каталог → Raw → нормализация в БД.

Слой `ingestion` знает про `db` и `domain`, поэтому здесь живёт связка
«коннектор → raw_documents → dfa_issues/cashflows». Сервисный слой и API
этот модуль не используют: они читают уже материализованные таблицы.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import moscow_today, now_utc
from ingestion.ois.base import BaseOisConnector
from ingestion.ois.normalizer import NormalizeReport, normalize_and_upsert, normalize_raw_issue
from ingestion.raw import json_payload, store_raw_document

logger = structlog.get_logger(__name__)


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
            ),
        ]
        lines.extend(f"  {line}" for line in self.report.as_lines())
        return lines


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

    catalog_raw_created = await store_raw_document(
        session,
        storage,
        source=connector.source,
        external_id=f"catalog:{day.isoformat()}",
        content_type="application/json",
        payload=json_payload(source_url=catalog.source_url, document=catalog.payload),
        fetched_at=now_utc(),
    )

    document_ids: dict[str, int] = {}
    stored = 0
    reused = 0
    for issue in catalog.issues:
        document = await connector.fetch_document(session, storage, issue=issue)
        if document is None:
            continue
        document_ids[issue.external_id] = document.raw_document_id
        if document.reused:
            reused += 1
        else:
            stored += 1

    normalized = [
        normalize_raw_issue(issue, assumed_key_rate_percent=assumed_key_rate_percent)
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
    )
