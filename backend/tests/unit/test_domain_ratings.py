"""Тесты нормализации кредитных рейтингов (чистые функции домена)."""

from __future__ import annotations

from domain.ratings import (
    IssuerRatingSnapshot,
    active_ratings,
    best_active_rating,
    is_rating_code,
    is_withdrawn_marker,
    normalize_outlook,
    normalize_rating_code,
    rating_grade,
    rating_quality,
    withdrawn_ratings,
    worst_active_rating,
)
from domain.types import RatingQuality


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


def test_rating_grade_unifies_agency_notations() -> None:
    # АКРА пишет AAA(RU), Эксперт РА — ruAAA: грейд один и тот же.
    assert rating_grade("AAA(RU)") == 0
    assert rating_grade("ruAAA") == 0
    assert rating_grade("AAA (RU)") == 0
    assert rating_grade("AA-(RU)") == rating_grade("ruAA-") == 3
    assert rating_grade("A+(RU)") == rating_grade("ruA+") == 4
    assert rating_grade("A+ (III)") == 4
    assert rating_grade("BBB-") == 9
    assert rating_grade("BB+") == 10
    assert rating_grade("B-") == 15
    assert rating_grade("CCC") == 17
    assert rating_grade("D") == 21
    # Нераспознанный текст не превращается в «средний» рейтинг.
    assert rating_grade("отозван") is None
    assert rating_grade("мусор") is None
    assert rating_grade(None) is None
    assert rating_grade("") is None


def test_rating_quality_groups() -> None:
    assert rating_quality("AAA(RU)") is RatingQuality.INVESTMENT_PRIME
    assert rating_quality("ruAA-") is RatingQuality.INVESTMENT_PRIME
    assert rating_quality("A+(RU)") is RatingQuality.INVESTMENT_MID
    assert rating_quality("ruBBB-") is RatingQuality.INVESTMENT_MID
    assert rating_quality("BB+(RU)") is RatingQuality.SPECULATIVE
    assert rating_quality("ruB-") is RatingQuality.SPECULATIVE
    assert rating_quality("CCC(RU)") is RatingQuality.DISTRESSED
    assert rating_quality("D") is RatingQuality.DISTRESSED
    assert rating_quality("нет рейтинга") is None


def test_snapshot_flags_negative_outlook() -> None:
    assert IssuerRatingSnapshot(
        agency="acra", rating="A+(RU)", outlook="Негативный"
    ).has_negative_outlook
    assert IssuerRatingSnapshot(
        agency="acra", rating="A+(RU)", outlook="Развивающийся"
    ).has_negative_outlook
    assert IssuerRatingSnapshot(
        agency="acra", rating="A+(RU)", outlook="На пересмотре"
    ).has_negative_outlook
    assert not IssuerRatingSnapshot(
        agency="acra", rating="A+(RU)", outlook="Стабильный"
    ).has_negative_outlook
    assert not IssuerRatingSnapshot(agency="acra", rating="A+(RU)").has_negative_outlook


def test_withdrawn_rating_is_not_active() -> None:
    withdrawn = IssuerRatingSnapshot(
        agency="acra", rating="AAA(RU)", outlook="Стабильный", is_withdrawn=True
    )
    active = IssuerRatingSnapshot(agency="raexpert", rating="ruA", outlook="Стабильный")

    assert withdrawn.grade == 0  # код сохраняется как последний присвоенный
    assert withdrawn.is_active is False
    assert active.is_active is True
    assert active_ratings((withdrawn, active)) == (active,)
    assert withdrawn_ratings((withdrawn, active)) == (withdrawn,)


def test_best_and_worst_active_rating_ignore_withdrawn() -> None:
    acra = IssuerRatingSnapshot(agency="acra", rating="AAA(RU)", outlook="Стабильный")
    raexpert = IssuerRatingSnapshot(agency="raexpert", rating="ruAA-", outlook="Стабильный")
    withdrawn = IssuerRatingSnapshot(
        agency="raexpert", rating="ruD", outlook=None, is_withdrawn=True
    )

    assert best_active_rating((acra, raexpert, withdrawn)) is acra
    assert worst_active_rating((acra, raexpert, withdrawn)) is raexpert
    assert best_active_rating((withdrawn,)) is None
    assert worst_active_rating(()) is None
