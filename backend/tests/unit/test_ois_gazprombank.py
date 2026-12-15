"""Тесты коннектора ОИС «Газпромбанк» (этап 7.2).

Фикстура `gazprombank_cfa_page.html` — урезанная реальная Next.js SSR-страница
`gazprombank.ru/personal/page/cfa/`: путь
``blocks[5].block.tabs[2].blocks[0].block.items`` содержит три самых свежих
решения, а в соседнем блоке — «Правила информационной системы» (не выпуск).
Архивы `.7z` строятся синтетически через `py7zr`: PDF + подписи `.sig`.
"""

from __future__ import annotations

import io
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast

import py7zr
import pytest

from ingestion.archive import (
    MAX_PDF_BYTES,
    ArchiveError,
    extract_pdf_from_7z,
    is_safe_archive_name,
)
from ingestion.http import MarketHttpClient
from ingestion.ois.base import OisParseError
from ingestion.ois.gazprombank import (
    DEFAULT_DOCUMENT_LIMIT,
    GAZPROMBANK_CFA_URL,
    GazprombankConnector,
    issue_code,
    parse_documents,
    parse_next_data,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
MINIMAL_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


def _html() -> str:
    return (FIXTURES / "gazprombank_cfa_page.html").read_text(encoding="utf-8")


def _make_7z(entries: dict[str, bytes]) -> bytes:
    """Собрать синтетический 7z-архив в памяти (в т.ч. с небезопасными именами)."""
    buffer = io.BytesIO()
    with py7zr.SevenZipFile(buffer, mode="w") as archive:
        for name, data in entries.items():
            try:
                archive.writestr(data, name)
            except ValueError:
                # py7zr.writestr запрещает `..`; чтобы проверить защиту
                # распаковщика от path traversal, пишем запись в обход проверки.
                archive._writef(io.BytesIO(data), name)
    return buffer.getvalue()


def test_parse_documents_reads_decisions_and_skips_rules() -> None:
    documents = parse_documents(_html())

    assert [doc.code for doc in documents] == [
        "GPBF-365-16122026-00002",
        "GPBF-365-16122026-00001",
        "GPBF-271-16122026-00002",
    ]
    first = documents[0]
    assert first.title == "Решение о выпуске ЦФА GPBF-365-16122026-00002"
    assert first.extension == "7z"
    assert first.url.startswith("https://www.gazprombank.ru/upload/files/")
    assert first.url.endswith(".7z")
    assert first.created_date == date(2026, 12, 15)
    assert first.created_at == datetime(2026, 12, 15, 10, 42, 2, tzinfo=UTC)
    assert all("Правила" not in doc.title for doc in documents)


def test_parse_catalog_builds_raw_issues() -> None:
    connector = GazprombankConnector(client=cast(MarketHttpClient, None))
    issues = connector.parse_catalog(_html())

    assert len(issues) == 3
    first = issues[0]
    assert first.ois_name == "Газпромбанк"
    assert first.external_id == "GPBF-365-16122026-00002"
    assert first.source_url == GAZPROMBANK_CFA_URL
    assert first.pdf_url is not None and first.pdf_url.endswith(".7z")
    assert first.placement_date == date(2026, 12, 15)
    assert first.payload["document_kind"] == "7z"
    assert first.payload["document_url"] == first.pdf_url
    # Номинал/ставка/ИНН из каталога не выдумываются — только из PDF.
    assert first.nominal is None
    assert first.coupon_rate is None
    assert first.issuer_inn is None


def test_parse_next_data_error_on_broken_html() -> None:
    with pytest.raises(OisParseError):
        parse_next_data("<html><body>no next data</body></html>")
    with pytest.raises(OisParseError):
        parse_next_data('<script id="__NEXT_DATA__">{broken</script>')


def test_issue_code_prefers_file_name_on_duplicate_titles() -> None:
    code = issue_code(
        "Решение о выпуске ЦФА GPBF-180-28102026-00002",
        "Reshenie-o-vypuske-TSFA-GPBF_271_28102026_00002.7z",
        fallback="GPB-1",
    )
    assert code == "GPBF-271-28102026-00002"


class _FakeClient:
    """Заглушка HTTP-клиента: отдаёт SSR-страницу и архив."""

    def __init__(self, *, html: str, archive: bytes | None = None) -> None:
        self._html = html
        self._archive = archive
        self.downloaded: list[str] = []

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        _ = (params, headers)
        assert url == GAZPROMBANK_CFA_URL
        return self._html

    async def get_bytes(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> bytes:
        _ = (params, headers)
        self.downloaded.append(url)
        assert self._archive is not None
        return self._archive


async def test_fetch_catalog_keeps_all_metadata_but_limits_documents() -> None:
    html = _html()
    fake = _FakeClient(html=html)
    connector = GazprombankConnector(
        client=cast(MarketHttpClient, fake),
        request_pause_seconds=0,
    )

    catalog = await connector.fetch_catalog(limit=2)

    assert len(catalog.issues) == 3
    assert catalog.issues[0].pdf_url is not None
    assert catalog.issues[1].pdf_url is not None
    assert catalog.issues[2].pdf_url is None
    assert catalog.issues[2].payload["document_url"].endswith(".7z")
    assert catalog.payload["issues_total"] == 3
    assert catalog.payload["document_limit"] == 2
    assert catalog.raw_content_type == "text/html"
    assert catalog.raw_bytes == html.encode("utf-8")


async def test_fetch_catalog_zero_limit_uses_safe_default() -> None:
    fake = _FakeClient(html=_html())
    connector = GazprombankConnector(
        client=cast(MarketHttpClient, fake),
        request_pause_seconds=0,
    )

    catalog = await connector.fetch_catalog(limit=0)

    assert catalog.payload["document_limit"] == DEFAULT_DOCUMENT_LIMIT
    assert all(issue.pdf_url is not None for issue in catalog.issues)


def test_extract_pdf_from_7z_ignores_signatures_and_keeps_pdf() -> None:
    archive = _make_7z(
        {
            "Решение о выпуске ЦФА GPBF-365-16122026-00002.pdf": MINIMAL_PDF,
            "Решение о выпуске ЦФА GPBF-365-16122026-00002.pdf.sig": b"signature",
            "Решение о выпуске ЦФА GPBF-365-16122026-00002.pdf..sig": b"signature-2",
        }
    )

    file_name, data = extract_pdf_from_7z(archive)

    assert data == MINIMAL_PDF
    assert file_name.endswith(".pdf")
    assert not file_name.endswith(".sig")


def test_extract_pdf_from_7z_rejects_path_traversal() -> None:
    assert is_safe_archive_name("../evil.pdf") is False
    assert is_safe_archive_name("/etc/passwd.pdf") is False
    assert is_safe_archive_name("C:\\evil.pdf") is False
    assert is_safe_archive_name("Решение о выпуске.pdf") is True

    only_evil = _make_7z({"../evil.pdf": MINIMAL_PDF})
    with pytest.raises(ArchiveError):
        extract_pdf_from_7z(only_evil)

    mixed = _make_7z(
        {
            "../evil.pdf": b"%PDF-1.4 evil",
            "Вложенная/Решение о выпуске.pdf": MINIMAL_PDF,
        }
    )
    _, data = extract_pdf_from_7z(mixed)
    assert data == MINIMAL_PDF


def test_extract_pdf_from_7z_limits_size_and_requires_pdf() -> None:
    archive = _make_7z({"Решение о выпуске.pdf": MINIMAL_PDF})
    with pytest.raises(ArchiveError):
        extract_pdf_from_7z(archive, max_pdf_bytes=len(MINIMAL_PDF) - 1)

    only_signature = _make_7z({"Решение.pdf.sig": b"signature"})
    with pytest.raises(ArchiveError):
        extract_pdf_from_7z(only_signature)


async def test_connector_loads_pdf_from_7z_in_memory() -> None:
    archive = _make_7z(
        {
            "Решение о выпуске ЦФА GPBF-365-16122026-00002.pdf": MINIMAL_PDF,
            "Решение о выпуске ЦФА GPBF-365-16122026-00002.pdf.sig": b"signature",
        }
    )
    fake = _FakeClient(html=_html(), archive=archive)
    connector = GazprombankConnector(
        client=cast(MarketHttpClient, fake),
        request_pause_seconds=0,
    )
    issue = connector.parse_catalog(_html())[0]

    data, file_name, extra = await connector._load_document_payload(issue)

    assert data == MINIMAL_PDF
    assert file_name.endswith(".pdf")
    assert extra["unpacked_from_7z"] is True
    assert extra["archive_size_bytes"] == len(archive)
    assert len(fake.downloaded) == 1
    assert fake.downloaded[0].endswith(".7z")


def test_default_pdf_limit_is_small() -> None:
    assert DEFAULT_DOCUMENT_LIMIT <= 10
    assert MAX_PDF_BYTES == 25 * 1024 * 1024
