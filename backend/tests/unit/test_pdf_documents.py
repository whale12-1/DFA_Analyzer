"""Тесты валидации и безопасной выдачи PDF «Решения о выпуске»."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from ingestion.raw import MAX_PDF_BYTES, RawDocumentError, validate_pdf_document
from services.documents import is_safe_storage_key, safe_file_name

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def test_validate_pdf_accepts_real_signature() -> None:
    data = (FIXTURES / "minimal.pdf").read_bytes()

    digest = validate_pdf_document(data)

    assert data.startswith(b"%PDF-")
    assert digest == hashlib.sha256(data).hexdigest()


def test_validate_pdf_rejects_html_error_page() -> None:
    with pytest.raises(RawDocumentError, match="не является PDF"):
        validate_pdf_document(b"<!DOCTYPE html><html>404</html>")


def test_validate_pdf_rejects_empty_and_oversized() -> None:
    with pytest.raises(RawDocumentError, match="Пустой"):
        validate_pdf_document(b"")

    with pytest.raises(RawDocumentError, match="лимита"):
        validate_pdf_document(b"%PDF-1.7" + b"0" * (MAX_PDF_BYTES + 1))


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("raw/ois_tokeon/ab/abcdef.pdf", True),
        ("../etc/passwd", False),
        ("raw/ois_tokeon/../../secret.pdf", False),
        ("C:/windows/system32/config", False),
        ("/absolute/raw/file.pdf", False),
        ("storage/raw/file.pdf", False),
    ],
)
def test_is_safe_storage_key(key: str, expected: bool) -> None:
    assert is_safe_storage_key(key) is expected


def test_safe_file_name_sanitizes_header_value() -> None:
    assert safe_file_name("IssueDecision_AFKS_38.pdf", fallback="issue-1") == (
        "IssueDecision_AFKS_38.pdf"
    )
    assert safe_file_name('решение "№38".pdf', fallback="issue-1") == "38-.pdf"
    assert safe_file_name(None, fallback="issue-7") == "issue-7.pdf"
    assert safe_file_name("../../etc/passwd", fallback="issue-7") == "etc-passwd.pdf"
