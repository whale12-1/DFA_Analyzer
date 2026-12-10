"""Интеграционный тест коннектора ОИС «Атомайз»: Raw, PDF и идемпотентность.

Проверяется главное для этапа 3А-4: JSON-каталог и zip-решение доезжают до
выпуска (`document_raw_id` заполнен, статус ``needs_extraction``), повторный
прогон ничего не перекачивает, дублей в `dfa_issues`/`raw_documents` нет, а
одноразовый токен подписи не попадает в Raw.
"""

from __future__ import annotations

import json
import zipfile
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any, cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import LocalFileStorage
from db.models import DfaIssue, RawDocument
from domain.types import ExtractionStatus
from ingestion.http import MarketHttpClient
from ingestion.ois.atomyze import AtomyzeConnector
from ingestion.ois.sync import sync_ois_connector

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF_BYTES = (FIXTURES / "minimal.pdf").read_bytes()
ASSUMED_KEY_RATE = Decimal("16.50")
TODAY = date(2026, 12, 10)


class StubClient:
    """HTTP-клиент без сети: каталог из фикстуры и zip с PDF решения."""

    def __init__(self, *, payload: dict[str, Any], archive: bytes) -> None:
        self._payload = payload
        self._archive = archive
        self.calls: list[str] = []

    async def get_text(self, url: str, **_: object) -> str:
        self.calls.append(url)
        return json.dumps(self._payload, ensure_ascii=False)

    async def get_bytes(self, url: str, **_: object) -> bytes:
        self.calls.append(url)
        return self._archive


def _decision_archive() -> bytes:
    """Ответ `/stream` Атомайза: PDF решения + отсоединённая подпись `.sig`."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Решение о выпуске № 858 Тбанк.pdf.sig", b"signature")
        archive.writestr("Решение о выпуске № 858 Тбанк.pdf", PDF_BYTES)
    return buffer.getvalue()


async def test_atomyze_sync_is_idempotent(db_session: AsyncSession, tmp_path: Path) -> None:
    payload: dict[str, Any] = json.loads(
        (FIXTURES / "atomyze_emissions.json").read_text(encoding="utf-8")
    )
    client = StubClient(payload=payload, archive=_decision_archive())
    storage = LocalFileStorage(tmp_path)
    connector = AtomyzeConnector(client=cast(MarketHttpClient, client), request_pause_seconds=0.0)

    first = await sync_ois_connector(
        db_session,
        storage,
        connector=connector,
        limit=2,
        assumed_key_rate_percent=ASSUMED_KEY_RATE,
        today=TODAY,
    )
    second = await sync_ois_connector(
        db_session,
        storage,
        connector=connector,
        limit=2,
        assumed_key_rate_percent=ASSUMED_KEY_RATE,
        today=TODAY,
    )

    assert first.issues_fetched == 2
    assert first.documents_stored == 2
    assert first.documents_reused == 0
    assert first.report.issues_created == 2
    assert first.report.needs_extraction == 2
    assert second.documents_stored == 0  # повторно PDF не скачивается
    assert second.documents_reused == 2
    assert second.report.issues_created == 0
    assert second.report.issues_updated == 2

    issues = (await db_session.scalars(select(DfaIssue).order_by(DfaIssue.external_id))).all()
    assert [issue.external_id for issue in issues] == [
        "NDM_TBNK-PP-FIXPRCNT-12.26-55",
        "NDM_TRTD-PP-FIXPRCNT-03.27",
    ]
    for issue in issues:
        assert issue.ois_name == "Атомайз"
        assert issue.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
        assert issue.document_raw_id is not None
        assert issue.issuer_name is not None
        assert issue.source_url is not None
        assert "atomyze.ru" in issue.source_url
    assert [issue.placement_date for issue in issues] == [date(2026, 12, 15), date(2026, 12, 14)]

    # 2 PDF (распакованных из zip) + 1 снимок JSON-каталога.
    assert await db_session.scalar(select(func.count()).select_from(RawDocument)) == 3
    pdfs = (
        await db_session.scalars(
            select(RawDocument).where(RawDocument.content_type == "application/pdf")
        )
    ).all()
    assert len(pdfs) == 2
    for document in pdfs:
        assert document.raw_payload["unpacked_from_zip"] is True
        # Одноразовая подпись ссылки в Raw не сохраняется.
        assert "?" not in document.raw_payload["source_url"]
        assert document.raw_payload["source_url"].endswith("/stream")
        assert "?" not in document.raw_payload["archive_url"]
        assert document.raw_payload["file_name"] == "Решение о выпуске № 858 Тбанк.pdf"
        stored = await storage.read(document.storage_path)
        assert stored.startswith(b"%PDF-")

    catalog = await db_session.scalar(
        select(RawDocument).where(RawDocument.content_type == "application/json")
    )
    assert catalog is not None
    assert catalog.external_id == "catalog:2026-12-10"
    assert catalog.raw_payload["document"]["issues_total"] == 363
    assert len(catalog.raw_payload["document"]["issues"]) == 3
