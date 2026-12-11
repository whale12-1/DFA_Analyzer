"""Тесты нормализации кредитных рейтингов (чистые функции домена)."""

from __future__ import annotations

from domain.ratings import (
    is_rating_code,
    is_withdrawn_marker,
    normalize_outlook,
    normalize_rating_code,
)


def test_normalize_rating_code_removes_spaces_and_keeps_scale() -> None:
    assert normalize_rating_code(" ru AA+ ") == "ruAA+"
    assert normalize_rating_code("AAA (RU)") == "AAA(RU)"
    assert normalize_rating_code("ruBBB-") == "ruBBB-"
    assert normalize_rating_code("") is None
    assert normalize_rating_code(None) is None


def test_is_rating_code_accepts_national_and_international_codes() -> None:
    assert is_rating_code("AAA(RU)")
    assert is_rating_code("BB+(RU)")
    assert is_rating_code("ruAA+")
    assert is_rating_code("ruBBB-")
    assert is_rating_code("A+ (III)")
    assert not is_rating_code("отозван")
    assert not is_rating_code("Стабильный")
    assert not is_rating_code(None)
    assert not is_rating_code("")


def test_is_withdrawn_marker_recognizes_source_wording() -> None:
    assert is_withdrawn_marker("отозван")
    assert is_withdrawn_marker("Рейтинг отозван 09.02.2026")
    assert is_withdrawn_marker("withdrawn")
    assert not is_withdrawn_marker("Стабильный")
    assert not is_withdrawn_marker(None)


def test_normalize_outlook_maps_canonical_values() -> None:
    assert normalize_outlook("стабильный") == "Стабильный"
    assert normalize_outlook("СТАБИЛЬНЫЙ") == "Стабильный"
    assert normalize_outlook("Развивающийся") == "Развивающийся"
    assert normalize_outlook("Рейтинг под наблюдением") == "На пересмотре"
    assert normalize_outlook("under review") == "На пересмотре"
    assert normalize_outlook("  ") is None
    assert normalize_outlook(None) is None


def test_normalize_outlook_keeps_unknown_wording() -> None:
    # Незнакомую формулировку источника не подменяем «Стабильным».
    assert normalize_outlook("Смешанный прогноз") == "Смешанный прогноз"
    assert normalize_outlook("x" * 100) == "x" * 64
