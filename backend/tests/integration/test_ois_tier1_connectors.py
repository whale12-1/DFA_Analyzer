"""Интеграционные тесты коннекторов 3Г-2: Raw, PDF, идемпотентность, изоляция.

Три площадки Tier 1 реестра ЦБ РФ — «Банк Уралсиб» (прямые PDF), «ВТБ Капитал
Трейдинг» (PDF + `.zip` + `.rar`) и «Лайтхаус» (PDF + `.zip`).
Проверяется главное для шага: документ доезжает до выпуска (`document_raw_id`
заполнен, статус ``needs_extraction``), повторный прогон ничего не перекачивает,
дублей в `dfa_issues`/`raw_documents` нет, а битый документ одной площадки не
роняет остальные выпуски.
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
from ingestion.ois.base import BaseOisConnector
from ingestion.ois.lighthouse import LighthouseConnector
from ingestion.ois.sync import OisSyncResult, sync_ois_connector
from ingestion.ois.uralsib import UralsibConnector
from ingestion.ois.vtbcapital import VtbCapitalConnector

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF_BYTES = (FIXTURES / "minimal.pdf").read_bytes()
ASSUMED_KEY_RATE = Decimal("16.50")
TODAY = date(2026, 12, 11)


class StubClient:
    """HTTP-клиент без сети: страница раскрытия, PDF и zip-архив из фикстур.

    ``broken_markers`` — подстроки адресов, по которым площадка отдаёт не
    документ, а страницу ошибки: такой файл должен быть пропущен, не ломая шаг.
    """

    def __init__(
        self,
        *,
        page: str,
        archive: bytes,
        pdf: bytes = PDF_BYTES,
        broken_markers: tuple[str, ...] = (),
    ) -> None:
        self._page = page
        self._pdf = pdf
        self._archive = archive
        self._broken_markers = broken_markers
        self.calls: list[str] = []

    async def get_text(self, url: str, **_: object) -> str:
        self.calls.append(url)
        return self._page

    async def get_bytes(self, url: str, **_: object) -> bytes:
        self.calls.append(url)
        if any(marker in url for marker in self._broken_markers):
            return b"<!DOCTYPE html><html><body>403 Forbidden</body></html>"
        if url.lower().endswith(".zip"):
            return self._archive
        return self._pdf


def _decision_archive(name: str = "Решение о выпуске.pdf") -> bytes:
    """Zip как на площадке: PDF решения + отсоединённая подпись `.sig`."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Открепленная подпись.sig", b"signature")
        archive.writestr(name, PDF_BYTES)
    return buffer.getvalue()


def _page(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _connector(connector_type: type[BaseOisConnector], client: StubClient) -> BaseOisConnector:
    return connector_type(client=cast(MarketHttpClient, client), request_pause_seconds=0.0)


async def _sync(
    connector: BaseOisConnector,
    session: AsyncSession,
    storage: LocalFileStorage,
    *,
    limit: int,
) -> OisSyncResult:
    return await sync_ois_connector(
        session,
        storage,
        connector=connector,
        limit=limit,
        assumed_key_rate_percent=ASSUMED_KEY_RATE,
        today=TODAY,
    )


async def _pdf_documents(session: AsyncSession) -> list[RawDocument]:
    return list(
        (
            await session.scalars(
                select(RawDocument)
                .where(RawDocument.content_type == "application/pdf")
                .order_by(RawDocument.external_id)
            )
        ).all()
    )


async def test_uralsib_sync_is_idempotent_and_isolates_errors(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """Уралсиб: прямые PDF, повторный прогон — 0 скачиваний, битый файл пропущен."""
    storage = LocalFileStorage(tmp_path)
    client = StubClient(
        page=_page("uralsib_cfa_page.html"),
        archive=_decision_archive(),
        # По адресу решения `URALSIB-D-1` площадка отдаёт страницу 403:
        # документ пропускается, выпуск всё равно сохраняется.
        broken_markers=("rov-uralsib-d-1-",),
    )
    connector = _connector(UralsibConnector, client)

    first = await _sync(connector, db_session, storage, limit=15)
    second = await _sync(connector, db_session, storage, limit=15)

    assert first.issues_fetched == 3
    assert first.documents_stored == 2
    assert first.documents_reused == 0
    assert first.report.needs_extraction == 3
    assert second.documents_stored == 0  # повторно PDF не скачивается
    assert second.documents_reused == 2
    assert second.report.issues_created == 0
    assert second.report.issues_updated == 3

    issues = (await db_session.scalars(select(DfaIssue).order_by(DfaIssue.external_id))).all()
    assert [issue.external_id for issue in issues] == ["INTLIZ-D-41", "INTLIZ-D-42", "URALSIB-D-1"]
    assert all(issue.ois_name == "Банк Уралсиб" for issue in issues)
    assert all(issue.extraction_status is ExtractionStatus.NEEDS_EXTRACTION for issue in issues)
    linked = {issue.external_id: issue.document_raw_id is not None for issue in issues}
    assert linked == {"INTLIZ-D-41": True, "INTLIZ-D-42": True, "URALSIB-D-1": False}

    # 2 PDF + 1 снимок HTML-страницы (битый документ в Raw не попадает).
    assert await db_session.scalar(select(func.count()).select_from(RawDocument)) == 3
    for document in await _pdf_documents(db_session):
        assert (await storage.read(document.storage_path)).startswith(b"%PDF-")
    html = await db_session.scalar(
        select(RawDocument).where(RawDocument.content_type == "text/html")
    )
    assert html is not None
    assert html.raw_payload["issues_total"] == 3
    assert html.raw_payload["source_url"] == "https://www.uralsib.ru/investicii/cfa"


async def test_vtbcapital_sync_uses_pdf_zip_and_rar(
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ВТБ Капитал Трейдинг: PDF, `.zip` и `.rar` доезжают до Raw."""
    storage = LocalFileStorage(tmp_path)
    client = StubClient(
        page=_page("vtbcapital_dfa_page.html"),
        archive=_decision_archive("Решение о выпуске ЦФА VTB11.pdf"),
    )
    monkeypatch.setattr(
        "ingestion.ois.documents.extract_pdf_from_rar",
        lambda _data: ("decision_from_rar.pdf", PDF_BYTES),
    )
    connector = _connector(VtbCapitalConnector, client)

    first = await _sync(connector, db_session, storage, limit=15)
    second = await _sync(connector, db_session, storage, limit=15)

    assert first.issues_fetched == 5  # DP10/VTBF6 (rar), VTB11 (zip), VTBFI9/VTBFI8 (pdf)
    assert first.documents_stored == 5
    assert second.documents_stored == 0
    assert second.documents_reused == 5

    issues = (await db_session.scalars(select(DfaIssue).order_by(DfaIssue.external_id))).all()
    assert [issue.external_id for issue in issues] == ["DP10", "VTB11", "VTBF6", "VTBFI8", "VTBFI9"]
    assert all(issue.ois_name == "ВТБ Капитал Трейдинг" for issue in issues)
    assert all(issue.document_raw_id is not None for issue in issues)
    assert all(issue.extraction_status is ExtractionStatus.NEEDS_EXTRACTION for issue in issues)

    pdfs = await _pdf_documents(db_session)
    assert len(pdfs) == 5
    assert sum(1 for document in pdfs if document.raw_payload.get("unpacked_from_zip")) == 1
    assert sum(1 for document in pdfs if document.raw_payload.get("unpacked_from_rar")) == 2
    for document in pdfs:
        assert (await storage.read(document.storage_path)).startswith(b"%PDF-")

    html = await db_session.scalar(
        select(RawDocument).where(RawDocument.content_type == "text/html")
    )
    assert html is not None
    assert html.raw_payload["documents_skipped"] == 0
    assert html.raw_payload["documents_skipped_names"] == []


async def test_lighthouse_sync_pairs_headings_with_documents(
    db_session: AsyncSession,
    tmp_path: Path,
) -> None:
    """Лайтхаус: решение № 10 из `.zip`, № 9 и № 2 — прямыми PDF."""
    storage = LocalFileStorage(tmp_path)
    client = StubClient(
        page=_page("lighthouse_disclosure_page.html"),
        archive=_decision_archive("Решение о выпуске №10.pdf"),
    )
    connector = _connector(LighthouseConnector, client)

    first = await _sync(connector, db_session, storage, limit=15)
    second = await _sync(connector, db_session, storage, limit=15)

    assert first.issues_fetched == 3
    assert first.documents_stored == 3
    assert second.documents_stored == 0
    assert second.documents_reused == 3

    issues = (await db_session.scalars(select(DfaIssue).order_by(DfaIssue.external_id))).all()
    assert [issue.external_id for issue in issues] == [
        "LIGHTHOUSE-10",
        "LIGHTHOUSE-2",
        "LIGHTHOUSE-9",
    ]
    assert all(issue.ois_name == "Лайтхаус" for issue in issues)
    # Название берётся из заголовка блока, дата решения — из него же.
    by_id = {issue.external_id: issue for issue in issues}
    assert by_id["LIGHTHOUSE-9"].title.startswith("Решение № 9 о выпуске")
    assert by_id["LIGHTHOUSE-9"].placement_date == date(2023, 12, 26)
    assert all(issue.document_raw_id is not None for issue in issues)

    pdfs = await _pdf_documents(db_session)
    assert len(pdfs) == 3
    assert sum(1 for document in pdfs if document.raw_payload.get("unpacked_from_zip")) == 1
    for document in pdfs:
        assert (await storage.read(document.storage_path)).startswith(b"%PDF-")

    html = await db_session.scalar(
        select(RawDocument).where(RawDocument.content_type == "text/html")
    )
    assert html is not None
    assert html.raw_payload["issues_total"] == 3
    assert html.raw_payload["source_url"] == "https://cfa.digital/disclosure"
