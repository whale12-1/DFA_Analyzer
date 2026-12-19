"""Интеграционные тесты коннекторов с `.zip`-решениями: Raw, PDF и идемпотентность.

Проверяется главное для этапа 3А-2: решение из архива доезжает до выпуска
(`document_raw_id` заполнен, статус ``needs_extraction``), повторный прогон
ничего не перекачивает, дублей в `dfa_issues`/`raw_documents` нет, а битый
документ не роняет шаг синхронизации.
"""

from __future__ import annotations

import zipfile
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import LocalFileStorage
from db.models import DfaIssue, RawDocument
from domain.types import ExtractionStatus
from ingestion.http import MarketHttpClient
from ingestion.ois.base import RawOisIssue
from ingestion.ois.documents import ArchiveDocumentConnector
from ingestion.ois.spbexchange import SpbExchangeConnector
from ingestion.ois.sync import sync_ois_connector
from ingestion.ois.vtb import VtbConnector
from ingestion.raw import DOCX_CONTENT_TYPE, PDF_CONTENT_TYPE

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF_BYTES = (FIXTURES / "minimal.pdf").read_bytes()
ASSUMED_KEY_RATE = Decimal("16.50")
TODAY = date(2026, 12, 10)


class StubClient:
    """HTTP-клиент без сети: страница раскрытия и zip-архив из фикстур.

    ``broken_markers`` — подстроки адресов, по которым площадка отдаёт не
    документ, а страницу ошибки: такой файл должен быть пропущен, не ломая шаг.
    """

    def __init__(
        self,
        *,
        page: str,
        payload: bytes,
        broken_markers: tuple[str, ...] = (),
    ) -> None:
        self._page = page
        self._payload = payload
        self._broken_markers = broken_markers
        self.calls: list[str] = []

    async def get_text(self, url: str, **_: object) -> str:
        self.calls.append(url)
        return self._page

    async def get_bytes(self, url: str, **_: object) -> bytes:
        self.calls.append(url)
        if any(marker in url for marker in self._broken_markers):
            return b"<!DOCTYPE html><html><body>403 Forbidden</body></html>"
        return self._payload


def _decision_archive() -> bytes:
    """`vtb18.zip` как на площадке: PDF решения + отсоединённая подпись `.sig`."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Решение о выпуске_Открепленная подпись.sig", b"signature")
        archive.writestr("Решение о выпуске ЦФА VTB18.pdf", PDF_BYTES)
    return buffer.getvalue()


def _connector(client: StubClient) -> VtbConnector:
    return VtbConnector(client=cast(MarketHttpClient, client), request_pause_seconds=0.0)


async def test_vtb_archive_sync_is_idempotent(db_session: AsyncSession, tmp_path: Path) -> None:
    page = (FIXTURES / "vtb_disclosure_page.html").read_text(encoding="utf-8")
    client = StubClient(page=page, payload=_decision_archive())
    storage = LocalFileStorage(tmp_path)
    connector = _connector(client)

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
    assert [issue.external_id for issue in issues] == ["VTB17", "VTB18"]
    for issue in issues:
        assert issue.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
        assert issue.document_raw_id is not None
        assert issue.source_url is not None
        assert "vtb.ru" in issue.source_url

    # 2 PDF (распакованных из zip) + 1 снимок HTML-страницы.
    assert await db_session.scalar(select(func.count()).select_from(RawDocument)) == 3
    pdfs = (
        await db_session.scalars(
            select(RawDocument).where(RawDocument.content_type == "application/pdf")
        )
    ).all()
    assert len(pdfs) == 2
    for document in pdfs:
        assert document.raw_payload["unpacked_from_zip"] is True
        assert document.raw_payload["file_name"] == "Решение о выпуске ЦФА VTB18.pdf"
        assert document.raw_payload["archive_file_name"].endswith(".zip")
        stored = await storage.read(document.storage_path)
        assert stored.startswith(b"%PDF-")
    html = await db_session.scalar(
        select(RawDocument).where(RawDocument.content_type == "text/html")
    )
    assert html is not None
    assert html.raw_payload["issues_total"] == 16


async def test_spb_broken_document_does_not_break_sync(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """СПБ Биржа: `.zip` распаковывается, а документ со страницей ошибки пропускается."""
    page = (FIXTURES / "spbexchange_ois_page.html").read_text(encoding="utf-8")
    storage = LocalFileStorage(tmp_path)
    connector = SpbExchangeConnector(
        client=cast(
            MarketHttpClient,
            # По адресу прямого PDF `SPH100000002` площадка отдаёт страницу 403:
            # документ пропускается, выпуск всё равно сохраняется.
            StubClient(page=page, payload=_decision_archive(), broken_markers=("SPH100000002",)),
        ),
        request_pause_seconds=0.0,
    )

    first = await sync_ois_connector(
        db_session,
        storage,
        connector=connector,
        limit=15,
        assumed_key_rate_percent=ASSUMED_KEY_RATE,
        today=TODAY,
    )
    second = await sync_ois_connector(
        db_session,
        storage,
        connector=connector,
        limit=15,
        assumed_key_rate_percent=ASSUMED_KEY_RATE,
        today=TODAY,
    )

    assert first.issues_fetched == 4
    assert first.documents_stored == 3  # три решения в .zip
    assert second.documents_stored == 0
    assert second.documents_reused == 3

    issues = (await db_session.scalars(select(DfaIssue).order_by(DfaIssue.external_id))).all()
    assert [issue.external_id for issue in issues] == [
        "SPD100000120",
        "SPD100000128",
        "SPD100000153",
        "SPH100000002",
    ]
    linked = {issue.external_id: issue.document_raw_id is not None for issue in issues}
    # Документ, по которому отдана страница ошибки, пропущен — выпуск сохранён.
    assert linked == {
        "SPD100000120": True,
        "SPD100000128": True,
        "SPD100000153": True,
        "SPH100000002": False,
    }
    assert all(issue.extraction_status is ExtractionStatus.NEEDS_EXTRACTION for issue in issues)


def _minimal_docx_bytes() -> bytes:
    """Минимальный валидный DOCX (`word/document.xml`)."""
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>Решение о выпуске ЦФА</w:t></w:r></w:p></w:body></w:document>"
    ).encode()
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


def _zip_with_docx(docx_data: bytes) -> bytes:
    """ZIP-архив с DOCX и подписью `.sig` (формат `Спитзмар.zip` на МРЦ)."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Спитзмар_Решение.docx", docx_data)
        archive.writestr("Спитзмар_Решение.docx.sig", b"signature")
    return buffer.getvalue()


async def test_archive_connector_handles_direct_docx_zip_docx_and_rar(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docx_bytes = _minimal_docx_bytes()
    zip_docx_bytes = _zip_with_docx(docx_bytes)
    fake_rar_bytes = b"Rar!\x1a\x07\x01\x00FAKE_RAR_PAYLOAD"

    payloads = {
        "https://img.cfahub.ru/files/emission/99714/IssueDecision_ETALONFINANS_9.docx": docx_bytes,
        "https://mrz.ru/upload/cfa/Spitzmar.zip": zip_docx_bytes,
        "https://www.vtbcapital.ru/upload/VTBF6.rar": fake_rar_bytes,
    }

    class MapClient:
        def __init__(self) -> None:
            self.calls: list[str] = []

        async def get_bytes(self, url: str, **_: object) -> bytes:
            self.calls.append(url)
            return payloads[url]

    def _fake_extract_rar(data: bytes) -> tuple[str, bytes]:
        assert data == fake_rar_bytes
        return "VTBF6.pdf", PDF_BYTES

    monkeypatch.setattr("ingestion.ois.documents.extract_pdf_from_rar", _fake_extract_rar)

    client = MapClient()
    storage = LocalFileStorage(tmp_path)
    connector = SpbExchangeConnector(
        client=cast(MarketHttpClient, client),
        request_pause_seconds=0.0,
    )
    assert isinstance(connector, ArchiveDocumentConnector)

    direct_issue = RawOisIssue(
        ois_name="ЦФА Хаб",
        external_id="99714/IssueDecision_ETALONFINANS_9.docx",
        title="Эталон-Финанс",
        pdf_url="https://img.cfahub.ru/files/emission/99714/IssueDecision_ETALONFINANS_9.docx",
    )
    zip_docx_issue = RawOisIssue(
        ois_name="МРЦ",
        external_id="MRZ-SPITZMAR",
        title="Спитзмар",
        pdf_url="https://mrz.ru/upload/cfa/Spitzmar.zip",
    )
    rar_issue = RawOisIssue(
        ois_name="ВТБ Капитал Трейдинг",
        external_id="VTBF6",
        title="VTBF6",
        pdf_url="https://www.vtbcapital.ru/upload/VTBF6.rar",
    )

    ref_direct = await connector.fetch_document(db_session, storage, issue=direct_issue)
    ref_direct_again = await connector.fetch_document(db_session, storage, issue=direct_issue)
    ref_zip_docx = await connector.fetch_document(db_session, storage, issue=zip_docx_issue)
    ref_rar = await connector.fetch_document(db_session, storage, issue=rar_issue)

    assert ref_direct is not None and ref_direct.reused is False
    assert ref_direct_again is not None and ref_direct_again.reused is True
    assert ref_direct_again.raw_document_id == ref_direct.raw_document_id
    assert ref_zip_docx is not None and ref_zip_docx.reused is False
    assert ref_rar is not None and ref_rar.reused is False
    assert len(client.calls) == 3  # повторный direct_docx переиспользован

    docs = {doc.external_id: doc for doc in (await db_session.scalars(select(RawDocument))).all()}
    assert docs[direct_issue.external_id].content_type == DOCX_CONTENT_TYPE
    assert docs[zip_docx_issue.external_id].content_type == DOCX_CONTENT_TYPE
    assert docs[zip_docx_issue.external_id].raw_payload["unpacked_from_zip"] is True
    assert docs[rar_issue.external_id].content_type == PDF_CONTENT_TYPE
    assert docs[rar_issue.external_id].raw_payload["unpacked_from_rar"] is True
