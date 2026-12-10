"""Тесты разбора выписки ЕГРЮЛ (ОГРН → ИНН)."""

from __future__ import annotations

import pytest

from ingestion.egrul import EgrulParseError, parse_search_result


def test_parse_search_result_reads_inn_by_ogrn() -> None:
    payload = {
        "rows": [
            {
                "i": "6949003359",
                "o": "1076949002261",
                "n": 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "ОЗОН КАПИТАЛ"',
                "c": 'ООО "ОЗОН КАПИТАЛ"',
                "k": "org",
            }
        ]
    }

    organizations = parse_search_result(payload, ogrn="1076949002261")

    assert len(organizations) == 1
    assert organizations[0].inn == "6949003359"
    assert organizations[0].ogrn == "1076949002261"
    assert organizations[0].name == 'ООО "ОЗОН КАПИТАЛ"'


def test_parse_search_result_filters_foreign_ogrn() -> None:
    payload = {"rows": [{"i": "3666141120", "o": "1073667012484", "n": "ООО «ИНТЕГРА»"}]}

    assert parse_search_result(payload, ogrn="1255000000122") == ()


def test_parse_search_result_empty_rows_is_not_an_error() -> None:
    assert parse_search_result({"rows": []}) == ()


def test_parse_search_result_skips_invalid_inn() -> None:
    payload = {"rows": [{"i": "1234567890", "o": "1076949002261", "n": "Мусор"}]}

    assert parse_search_result(payload, ogrn="1076949002261") == ()


def test_parse_search_result_rejects_antibot_payload() -> None:
    with pytest.raises(EgrulParseError):
        parse_search_result({"ERRORS": "captcha"})
