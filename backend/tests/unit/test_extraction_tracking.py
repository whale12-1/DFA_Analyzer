"""Юнит-тесты фильтров и констант трекинга разбора PDF (Фаза 1)."""

from __future__ import annotations

import pytest

from domain.types import ExtractionStatus
from extraction.service import EXTRACTOR_VERSION, REPARSEABLE_STATUSES
from scripts.extract_pdfs import parse_status_filter


def test_parse_status_filter_valid_and_deduplicated() -> None:
    assert parse_status_filter(None) is None
    assert parse_status_filter("   ") is None
    assert parse_status_filter("needs_review") == (ExtractionStatus.NEEDS_REVIEW,)
    assert parse_status_filter("needs_review, needs_extraction, NEEDS_REVIEW") == (
        ExtractionStatus.NEEDS_REVIEW,
        ExtractionStatus.NEEDS_EXTRACTION,
    )


def test_parse_status_filter_rejects_unknown_status() -> None:
    with pytest.raises(ValueError, match="неизвестный статус"):
        parse_status_filter("needs_review,bogus")


def test_reparseable_statuses_include_needs_review_and_exclude_complete() -> None:
    assert ExtractionStatus.NEEDS_EXTRACTION in REPARSEABLE_STATUSES
    assert ExtractionStatus.NEEDS_REVIEW in REPARSEABLE_STATUSES
    assert ExtractionStatus.COMPLETE not in REPARSEABLE_STATUSES
    assert EXTRACTOR_VERSION == "4"
