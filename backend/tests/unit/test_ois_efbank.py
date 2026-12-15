"""Тесты коннектора ОИС «Еврофинанс Моснарбанк» и DOCX-экстрактора (этап 7.3).

Фикстура ``efbank_release.html`` повторяет архив ``/finassets/release_dfa/``:
PDF, DOCX, DOC и подписи ``.sig``. Синтетический DOCX собирается stdlib-ом
(``zipfile`` + ``word/document.xml``) — тяжёлые зависимости не нужны.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import cast

import pytest

from extraction.office import (
    DOC_CONTENT_TYPE,
    DOCX_CONTENT_TYPE,
    OfficeDocumentError,
    extract_legacy_doc_text,
    read_docx,
)
from extraction.service import read_document
from ingestion.http import MarketHttpClient
from ingestion.ois.efbank import (
    EFBANK_RELEASE_URL,
    EfbankConnector,
    issue_code,
    parse_documents,
    validate_document_bytes,
)
from ingestion.raw import RawDocumentError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _html() -> str:
    return (FIXTURES / "efbank_release.html").read_text(encoding="utf-8")


def make_docx(paragraphs: list[str]) -> bytes:
    """Собрать минимальный DOCX (zip с ``word/document.xml``) в памяти."""
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{WORD_NS}"><w:body>{body}</w:body></w:document>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        archive.writestr("word/document.xml", xml.encode("utf-8"))
    return buffer.getvalue()


def test_parse_documents_keeps_pdf_docx_doc_and_skips_sig() -> None:
    documents = parse_documents(_html())

    by_kind = {document.kind for document in documents}
    assert by_kind == {"pdf", "docx", "doc"}
    assert all(not document.url.endswith(".sig") for document in documents)
    assert all("svrp_sout" not in document.url for document in documents)
    codes = {document.code for document in documents}
    assert "EFMNB-01-032024" in codes
    assert "SAT-04-03-2024-EFMNB" in codes
    assert "UOMZ1-12.23" in codes
    assert "EF-NOVIKOM-191224" in codes
    novikom = next(doc for doc in documents if doc.code == "EF-NOVIKOM-191224")
    assert novikom.kind == "doc"
    assert novikom.decision_date is not None and novikom.decision_date.isoformat() == "2024-12-19"
    docx = next(doc for doc in documents if doc.code == "EFMNB-01-032024")
    assert docx.kind == "docx"
    assert docx.decision_date is not None and docx.decision_date.isoformat() == "2024-03-18"


def test_issue_code_prefers_caption_code() -> None:
    assert (
        issue_code(
            "Решение о выпуске цифровых финансовых активов САТ-04-03-2024-ЕФМНБ",
            "release_dfa_САТ-04-03-2024.pdf",
        )
        == "SAT-04-03-2024-EFMNB"
    )
    assert (
        issue_code(
            "Решение о выпуске ЦФА_НОВИКОМ_191224.doc",
            "Решение о выпуске ЦФА_НОВИКОМ_191224.doc",
        )
        == "EF-NOVIKOM-191224"
    )


class _FakeClient:
    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        _ = (params, headers)
        assert url == EFBANK_RELEASE_URL
        return _html()


async def test_fetch_catalog_and_limit() -> None:
    connector = EfbankConnector(
        client=cast(MarketHttpClient, _FakeClient()),
        request_pause_seconds=0,
    )

    catalog = await connector.fetch_catalog(limit=2)
    assert len(catalog.issues) == 2
    assert catalog.payload["issues_total"] == 6
    assert catalog.raw_content_type == "text/html"
    issue = catalog.issues[0]
    assert issue.ois_name == "Еврофинанс Моснарбанк"
    assert issue.payload["document_kind"] in {"pdf", "docx", "doc"}


def test_validate_document_bytes_by_signature() -> None:
    pdf = b"%PDF-1.5\nrest"
    docx = make_docx(["Решение о выпуске"])
    doc = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest"

    assert len(validate_document_bytes("pdf", pdf)) == 64
    assert len(validate_document_bytes("docx", docx)) == 64
    assert len(validate_document_bytes("doc", doc)) == 64
    with pytest.raises(RawDocumentError):
        validate_document_bytes("pdf", b"not a pdf")
    with pytest.raises(RawDocumentError):
        validate_document_bytes("docx", b"PK\x03\x04broken")
    with pytest.raises(RawDocumentError):
        validate_document_bytes("doc", b"plain text")


def test_read_docx_and_dispatch_by_content_type() -> None:
    data = make_docx(["Решение о выпуске ЦФА", "Полное наименование", "ООО «ТЕСТ»"])

    document = read_docx(data)
    assert document.page_count == 1
    assert "ООО «ТЕСТ»" in document.joined_text()
    assert document.metadata["source_format"] == "docx"

    same = read_document(data, content_type=DOCX_CONTENT_TYPE)
    assert same is not None and "Полное наименование" in same.joined_text()


def test_legacy_doc_is_honestly_unsupported_and_does_not_crash() -> None:
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 200

    assert extract_legacy_doc_text(ole) is None
    assert read_document(ole, content_type=DOC_CONTENT_TYPE) is None
    with pytest.raises(OfficeDocumentError):
        read_docx(b"not a zip")
    rtf = b"{\\rtf1\\ansi " + ("решение о выпуске " * 30).encode("cp1251") + b"}"
    assert extract_legacy_doc_text(rtf) is not None
