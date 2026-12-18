"""Тесты безопасной распаковки `.zip` с «Решением о выпуске» (этап 3А-2).

Фикстуры — реальные сценарии площадок: PDF + отсоединённая подпись внутри
архива, кириллица в имени, CP866 без флага UTF-8, вторичные документы
(«Изменения», «Приложение»), zip-бомбы и битые архивы.
"""

from __future__ import annotations

import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from ingestion.archive import (
    ArchiveError,
    EmptyArchiveError,
    decode_entry_name,
    extract_document_from_zip,
    extract_pdf_from_zip,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF_BYTES = (FIXTURES / "minimal.pdf").read_bytes()


def _zip(entries: dict[str, bytes]) -> bytes:
    """Собрать zip-архив в памяти (порядок записей сохраняется)."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def test_extract_pdf_skips_signature_and_macosx_folder() -> None:
    archive = _zip(
        {
            "Решение о выпуске_Открепленная подпись.sign": b"signature",
            "__MACOSX/._Решение о выпуске.pdf": b"macos",
            "Решение о выпуске.pdf": PDF_BYTES,
        }
    )

    file_name, data = extract_pdf_from_zip(archive)

    assert file_name == "Решение о выпуске.pdf"
    assert data == PDF_BYTES


def test_extract_pdf_prefers_main_document_over_changes() -> None:
    archive = _zip(
        {
            "Изменения в решение о выпуске.pdf": PDF_BYTES + b"\n% big",
            "Решение о выпуске.pdf": PDF_BYTES,
        }
    )

    file_name, _ = extract_pdf_from_zip(archive)

    assert file_name == "Решение о выпуске.pdf"


def test_extract_pdf_finds_main_document_without_extension() -> None:
    archive = _zip({"Решение о выпуске": PDF_BYTES, "readme.txt": b"not a pdf"})

    file_name, data = extract_pdf_from_zip(archive)

    assert file_name == "Решение о выпуске.pdf"
    assert data == PDF_BYTES


def test_extract_pdf_strips_directories_from_name() -> None:
    archive = _zip({"docs/2026/Решение о выпуске.pdf": PDF_BYTES})

    file_name, _ = extract_pdf_from_zip(archive)

    assert file_name == "Решение о выпуске.pdf"


def test_extract_pdf_ignores_pdf_with_broken_signature() -> None:
    archive = _zip({"Решение о выпуске.pdf": b"<!DOCTYPE html><html>404</html>"})

    with pytest.raises(ArchiveError, match="не найден PDF"):
        extract_pdf_from_zip(archive)


def test_extract_pdf_raises_without_pdf() -> None:
    archive = _zip({"подпись.sig": b"sig", "решение.docx": b"PK-does-not-matter"})

    with pytest.raises(ArchiveError, match="не найден PDF"):
        extract_pdf_from_zip(archive)


def test_extract_pdf_rejects_oversized_entry() -> None:
    archive = _zip({"Решение о выпуске.pdf": PDF_BYTES})

    with pytest.raises(ArchiveError, match="больше лимита"):
        extract_pdf_from_zip(archive, max_pdf_bytes=10)


def test_extract_pdf_rejects_too_many_entries() -> None:
    archive = _zip(
        {
            "Решение о выпуске.pdf": PDF_BYTES,
            "подпись.sig": b"sig",
            "ещё-файл.pdf": PDF_BYTES,
        }
    )

    with pytest.raises(ArchiveError, match="записей"):
        extract_pdf_from_zip(archive, max_entries=2)


@pytest.mark.parametrize("broken", [b"", b"PK\x03\x04broken-archive", b"not a zip at all"])
def test_extract_pdf_rejects_broken_archive(broken: bytes) -> None:
    with pytest.raises(ArchiveError):
        extract_pdf_from_zip(broken)


def test_decode_entry_name_restores_cp866_without_utf8_flag() -> None:
    """Российские архиваторы пишут CP866 без флага UTF-8: имя нужно восстановить."""
    original = "Решение о выпуске №1.pdf"
    mojibake = original.encode("cp866").decode("cp437")
    info = zipfile.ZipInfo(mojibake)
    info.flag_bits = 0

    assert decode_entry_name(info) == original


def test_decode_entry_name_keeps_ascii_names() -> None:
    info = zipfile.ZipInfo("reshenie_o_vypuske_vtb18.pdf")

    assert decode_entry_name(info) == "reshenie_o_vypuske_vtb18.pdf"


def test_empty_and_signature_only_zip_raises_empty_archive_error() -> None:
    empty = _zip({})
    sig_only = _zip({"decision.sig": b"SIG", "zero.pdf": b"", "__MACOSX/._a": b"x"})

    with pytest.raises(EmptyArchiveError):
        extract_pdf_from_zip(empty)
    with pytest.raises(EmptyArchiveError):
        extract_document_from_zip(sig_only)


def test_extract_document_from_zip_supports_docx_fallback() -> None:
    docx_bytes = _zip({"word/document.xml": b"<w:document/>"})
    archive = _zip({"подпись.p7s": b"SIG", "Решение о выпуске.docx": docx_bytes})

    name, data, kind = extract_document_from_zip(archive)

    assert name == "Решение о выпуске.docx"
    assert data == docx_bytes
    assert kind == "docx"
