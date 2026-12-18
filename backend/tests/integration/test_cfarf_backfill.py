"""Интеграционные тесты добора документов для существующих `CFARF-*` (без сети)."""

from __future__ import annotations

import zipfile
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings
from core.storage import LocalFileStorage
from db.models import DfaIssue, RawDocument
from domain.types import DocumentUnavailableReason, ExtractionStatus
from ingestion.aggregators.cfarf import CfarfRecord
from ingestion.aggregators.cfarf_links import SkipReason
from ingestion.http import HttpSettings, MarketHttpClient
from ingestion.raw import DOCX_CONTENT_TYPE, PDF_CONTENT_TYPE
from scripts.sync_cfarf import (
    backfill_missing,
    load_existing_cfarf_without_doc,
    load_existing_state,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF_BYTES = (FIXTURES / "minimal.pdf").read_bytes()


def _docx_bytes() -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "word/document.xml",
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            b"<w:body><w:p><w:r><w:t>Test DOCX</w:t></w:r></w:p></w:body></w:document>",
        )
    return buffer.getvalue()


def _record(ordinal: str, decision_url: str | None, *, day: date) -> CfarfRecord:
    return CfarfRecord(
        ordinal=ordinal,
        platform="ЦФА ХАБ",
        record_date=day,
        issuer="ООО «Тест»",
        softcap=None,
        hardcap=None,
        rate_text="18%",
        rate=Decimal("18"),
        floater_spread=None,
        placement_start=day,
        placement_end=None,
        maturity=date(2027, 12, 1),
        cfa_type="Денежное требование",
        conditions=None,
        decision_url=decision_url,
        state=None,
    )


async def test_backfill_existing_cfarf_docs_without_duplicates_and_unlimited_mode(
    db_session: AsyncSession, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    docx = _docx_bytes()

    # Создаём 3 уже существующих CFARF-* выпуска без документа.
    existing_ids = ["CFARF-9001", "CFARF-9002", "CFARF-9003"]
    for external_id in existing_ids:
        db_session.add(
            DfaIssue(
                ois_name="ЦФА Хаб",
                external_id=external_id,
                title=f"Выпуск {external_id}",
                placement_price_percent=Decimal("100"),
                is_qualified_only=False,
                has_call_option=False,
                extraction_status=ExtractionStatus.NEEDS_EXTRACTION,
                is_demo=False,
                document_raw_id=None,
            )
        )
    await db_session.flush()

    existing_map = await load_existing_cfarf_without_doc(db_session)
    assert set(existing_map) == {("ЦФА Хаб", ext_id) for ext_id in existing_ids}

    records = [
        # 9001: пустой URL — ранняя отсечка, бюджет не тратится
        _record("9001", None, day=date(2026, 12, 18)),
        # 9002: прямой PDF
        _record("9002", "https://img.cfahub.ru/files/9002/dec.pdf", day=date(2026, 12, 17)),
        # 9003: прямой DOCX
        _record("9003", "https://img.cfahub.ru/files/9003/dec.docx", day=date(2026, 12, 16)),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("dec.pdf"):
            return httpx.Response(200, content=PDF_BYTES)
        if str(request.url).endswith("dec.docx"):
            return httpx.Response(200, content=docx)
        return httpx.Response(404)

    client = MarketHttpClient(
        HttpSettings(max_retries=1, backoff_seconds=0.0),
        transport=httpx.MockTransport(handler),
    )
    async with client:
        counters = await backfill_missing(
            db_session,
            storage,
            client,
            records=[],
            settings=Settings(environment="ci"),
            limit_pdfs=0,  # 0 — без ограничения: скачиваются оба документа
            pause_seconds=0.0,
            all_records=records,
            existing_without_doc=existing_map,
        )

    assert counters.backfilled == 0
    assert counters.docs_candidates == 3
    assert counters.pdfs_downloaded == 2
    assert counters.docx_downloaded == 1
    assert counters.pdfs_errors == 0
    assert counters.skipped[SkipReason.EMPTY_URL.value] == 1

    # Дубли выпусков не создались, а 9002 и 9003 получили document_raw_id.
    total_issues = await db_session.scalar(select(func.count()).select_from(DfaIssue))
    assert total_issues == 3

    issues = {row.external_id: row for row in (await db_session.scalars(select(DfaIssue))).all()}
    assert issues["CFARF-9001"].document_raw_id is None
    assert issues["CFARF-9001"].document_unavailable_reason is DocumentUnavailableReason.EMPTY_URL
    assert issues["CFARF-9002"].document_raw_id is not None
    assert issues["CFARF-9002"].document_unavailable_reason is None
    assert issues["CFARF-9003"].document_raw_id is not None
    assert issues["CFARF-9003"].document_unavailable_reason is None

    # Повторный отбор без --retry-unavailable пропускает CFARF-9001.
    assert await load_existing_cfarf_without_doc(db_session) == {}
    retried = await load_existing_cfarf_without_doc(db_session, retry_unavailable=True)
    assert set(retried) == {("ЦФА Хаб", "CFARF-9001")}

    # При восстановлении документа причина недоступности сбрасывается.
    recovered_record = _record(
        "9001", "https://img.cfahub.ru/files/9001/dec.pdf", day=date(2026, 12, 18)
    )
    async with MarketHttpClient(
        HttpSettings(max_retries=1, backoff_seconds=0.0),
        transport=httpx.MockTransport(handler),
    ) as retry_client:
        retry_counters = await backfill_missing(
            db_session,
            storage,
            retry_client,
            records=[],
            settings=Settings(environment="ci"),
            limit_pdfs=0,
            pause_seconds=0.0,
            all_records=[recovered_record],
            existing_without_doc=retried,
        )
    assert retry_counters.pdfs_downloaded == 1
    db_session.expire_all()
    recovered = await db_session.scalar(
        select(DfaIssue).where(DfaIssue.external_id == "CFARF-9001")
    )
    assert recovered is not None
    assert recovered.document_raw_id is not None
    assert recovered.document_unavailable_reason is None

    docs = {row.external_id: row for row in (await db_session.scalars(select(RawDocument))).all()}
    assert docs["CFARF-9002"].content_type == PDF_CONTENT_TYPE
    assert docs["CFARF-9003"].content_type == DOCX_CONTENT_TYPE

    # load_existing_state видит и PDF, и DOCX ссылки.
    _, links = await load_existing_state(db_session)
    linked_ids = {link.external_id for link in links}
    assert {"CFARF-9002", "CFARF-9003"} <= linked_ids
