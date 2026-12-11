"""Тесты разбора ответов АКРА (фикстура — реальный AJAX-ответ, урезанный)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from ingestion.ratings.acra import (
    ACRA_SEARCH_URL,
    AcraSubject,
    extract_api_token,
    parse_rating_entry,
    parse_search_response,
    select_subject,
    to_record,
)
from ingestion.ratings.base import RatingParseError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
#: Epoch-секунды пресс-релиза из фикстуры (18.08.2026 по Москве).
VTB_TIMESTAMP = 1787045480


def _payload() -> Any:
    return json.loads((FIXTURES / "acra_rate_person_vtb.json").read_text(encoding="utf-8"))


def test_extract_api_token_from_registry_page() -> None:
    html = '<html><head><meta name="api-token" content="1ed26cad0338"></head></html>'
    assert extract_api_token(html) == "1ed26cad0338"
    assert extract_api_token("<html></html>") is None


def test_parse_search_response_reads_national_rating() -> None:
    subjects = parse_search_response(_payload())

    assert len(subjects) == 1
    subject = subjects[0]
    assert subject.title == "БАНК ВТБ (ПАО)"
    assert subject.url == "https://www.acra-ratings.ru/ratings/issuers/365/"
    rating = subject.national_rating
    assert rating is not None
    assert rating.rating == "AAA(RU)"
    assert rating.outlook == "Стабильный"
    assert rating.is_withdrawn is False
    assert rating.rating_date == date(2026, 8, 18)


def test_to_record_builds_normalized_row() -> None:
    subject = parse_search_response(_payload())[0]
    record = to_record(subject)

    assert record is not None
    assert record.agency == "acra"
    assert record.rating == "AAA(RU)"
    assert record.outlook == "Стабильный"
    assert record.rating_date == date(2026, 8, 18)
    assert record.is_withdrawn is False
    assert record.source_url == subject.url


def test_international_scale_is_not_taken_as_national() -> None:
    entry = {
        "ratePerson": {"value": {"title": "X", "url": "/ratings/issuers/1/"}},
        "rate": {
            "value": {
                "title": "BBB",
                "rating_scale": "Международная рейтинговая шкала",
                "rating_scale_id": "103",
                "forecast": "Стабильный",
                "is_withdrawn": False,
            }
        },
    }
    subject = AcraSubject(
        title="X", url="https://www.acra-ratings.ru/ratings/issuers/1/", ratings=()
    )
    rating = parse_rating_entry(entry)
    assert rating is not None
    assert rating.is_national_scale is False
    assert subject.national_rating is None


def test_withdrawn_rating_keeps_code_and_drops_outlook() -> None:
    entry = {
        "ratePerson": {"value": {"title": "X", "url": "/ratings/issuers/2/"}},
        "rate": {
            "value": {
                "title": "ruAA",
                "rating_scale_id": "106",
                "forecast": "Стабильный",
                "is_withdrawn": True,
            }
        },
    }
    rating = parse_rating_entry(entry)
    assert rating is not None
    assert rating.is_withdrawn is True
    assert rating.outlook is None


def test_unknown_code_is_skipped() -> None:
    entry = {
        "ratePerson": {"value": {"title": "X", "url": "/ratings/issuers/3/"}},
        "rate": {"value": {"title": "нет рейтинга", "is_withdrawn": False}},
    }
    assert parse_rating_entry(entry) is None


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {"success": False, "data": {}},
        {"success": True},
        {"success": True, "data": {"items": "oops"}},
    ],
)
def test_parse_search_response_rejects_broken_payload(payload: object) -> None:
    with pytest.raises(RatingParseError):
        parse_search_response(payload)


def test_select_subject_prefers_single_match() -> None:
    subjects = parse_search_response(_payload())
    assert select_subject(subjects) is subjects[0]
    assert select_subject(()) is None
    # Два лица с национальным рейтингом — связывать «на глаз» нельзя.
    ambiguous = (
        *subjects,
        AcraSubject(title="Другое", url="https://e/2", ratings=subjects[0].ratings),
    )
    assert select_subject(ambiguous) is None


def test_search_url_points_to_ajax_endpoint() -> None:
    assert ACRA_SEARCH_URL.endswith("/local/ajax/get_rate_person.php")
