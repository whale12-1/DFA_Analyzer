"""Тесты валидатора ИНН: длина, контрольные суммы, нормализация, форматирование."""

from __future__ import annotations

import pytest

from domain.inn import (
    InvalidInnError,
    format_inn,
    is_valid_inn,
    normalize_inn,
    validate_inn,
)


def test_valid_10_digit_inn_is_accepted() -> None:
    assert validate_inn("8401005730") == "8401005730"


def test_10_digit_inn_with_wrong_checksum_is_rejected() -> None:
    with pytest.raises(InvalidInnError, match="контрольная сумма"):
        validate_inn("8401005731")


def test_valid_12_digit_inn_is_accepted() -> None:
    assert validate_inn("500100732259") == "500100732259"


def test_12_digit_inn_with_wrong_last_digit_is_rejected() -> None:
    with pytest.raises(InvalidInnError):
        validate_inn("500100732258")


def test_inn_with_spaces_and_hyphens_is_normalized() -> None:
    assert normalize_inn(" 8401-005-730 ") == "8401005730"


@pytest.mark.parametrize("bad_value", ["", "12345", "84010057301", "abcdefghij"])
def test_malformed_inn_raises(bad_value: str) -> None:
    with pytest.raises(InvalidInnError):
        normalize_inn(bad_value)


def test_is_valid_inn_does_not_raise() -> None:
    assert is_valid_inn("7701234560") is True
    assert is_valid_inn("7701234561") is False


def test_format_inn_groups_digits() -> None:
    assert format_inn("8401005730") == "8401 005 730"
    assert format_inn("500100732259") == "5001 007322 59"
