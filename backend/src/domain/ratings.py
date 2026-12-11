"""Нормализация кредитных рейтингов (чистые функции, без I/O).

Агентства публикуют один и тот же рейтинг в разной записи: АКРА — ``AAA(RU)``,
Эксперт РА — ``ruAAA``. Скоринг и UI должны видеть единый словарь, поэтому
приведение значений вынесено в домен: им пользуются коннекторы
(`ingestion.ratings`) и презентация.

Правила намеренно консервативные:

* код рейтинга **не переводится между шкалами**: ``AAA(RU)`` (национальная
  шкала АКРА) и ``ruAAA`` (национальная шкала Эксперт РА) — разные записи
  одной величины, а международные шкалы — вообще другая величина;
* все пробелы внутри кода убираются (``ru AA+`` → ``ruAA+``), но регистр
  сохраняется: ``ru`` — часть обозначения национальной шкалы;
* «отозван» — это признак (`is_withdrawn`), а не код рейтинга;
* прогноз сводится к каноническим значениям; незнакомый текст сохраняется
  как есть, чтобы не потерять данные источника;
* отозванный рейтинг **не является действующим**: он не участвует ни в
  отображении (`best_active_rating`), ни в оценке риска (`worst_active_rating`).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final

from domain.types import RatingQuality

__all__ = [
    "AGENCY_LABELS",
    "GRADE_INVESTMENT_MAX",
    "GRADE_PRIME_MAX",
    "GRADE_SPECULATIVE_MAX",
    "GRADE_STRONG_MAX",
    "NEGATIVE_OUTLOOKS",
    "OUTLOOK_CANONICAL",
    "RATING_GRADES",
    "RATING_LEVELS",
    "IssuerRatingSnapshot",
    "active_ratings",
    "best_active_rating",
    "is_rating_code",
    "is_withdrawn_marker",
    "normalize_outlook",
    "normalize_rating_code",
    "rating_grade",
    "rating_quality",
    "withdrawn_ratings",
    "worst_active_rating",
]

#: Уровни рейтинга в порядке убывания кредитного качества.
RATING_LEVELS: Final[tuple[str, ...]] = (
    "AAA",
    "AA+",
    "AA",
    "AA-",
    "A+",
    "A",
    "A-",
    "BBB+",
    "BBB",
    "BBB-",
    "BB+",
    "BB",
    "BB-",
    "B+",
    "B",
    "B-",
    "CCC+",
    "CCC",
    "CCC-",
    "CC",
    "C",
    "D",
)

#: Канонические прогнозы (values в `issuer_ratings.outlook`).
OUTLOOK_CANONICAL: Final[dict[str, str]] = {
    "стабильный": "Стабильный",
    "позитивный": "Позитивный",
    "негативный": "Негативный",
    "развивающийся": "Развивающийся",
    "на пересмотре": "На пересмотре",
    "рейтинг под наблюдением": "На пересмотре",
    "под наблюдением": "На пересмотре",
    "stable": "Стабильный",
    "positive": "Позитивный",
    "negative": "Негативный",
    "developing": "Развивающийся",
    "under review": "На пересмотре",
    "watch": "На пересмотре",
}

#: Признаки отозванного рейтинга в тексте источника.
WITHDRAWN_MARKERS: Final[tuple[str, ...]] = ("отозван", "withdrawn", "отозв")

#: Прогнозы, которые скоринг считает негативными (риск пересмотра вниз).
NEGATIVE_OUTLOOKS: Final[tuple[str, ...]] = ("Негативный", "Развивающийся", "На пересмотре")

#: Человекочитаемые названия агентств (слаги в `issuer_ratings.agency`).
AGENCY_LABELS: Final[dict[str, str]] = {"acra": "АКРА", "raexpert": "Эксперт РА"}

#: Порядковый грейд уровня: 0 — ``AAA``, 21 — ``D``.
RATING_GRADES: Final[dict[str, int]] = {level: index for index, level in enumerate(RATING_LEVELS)}

#: Границы групп качества по грейду (включительно): ``AA-``, ``BBB-``, ``B-``.
GRADE_PRIME_MAX: Final[int] = 3
GRADE_INVESTMENT_MAX: Final[int] = 9
GRADE_SPECULATIVE_MAX: Final[int] = 15
#: «Высокий» инвестиционный рейтинг (``A-`` и выше) — позитивный сигнал скоринга.
GRADE_STRONG_MAX: Final[int] = 6

_LEVEL = "|".join(re.escape(level) for level in RATING_LEVELS)
#: Код рейтинга: ``ruAAA``, ``AAA(RU)``, ``BB+(RU)``, ``A+ (III)``, ``ruBBB-``.
_CODE_RE: Final = re.compile(
    rf"^(?:ru)?(?:{_LEVEL})(?:\((?:RU|III|[A-Z]{{2,3}})\))?$",
)
#: Уровень внутри кода: ``AAA(RU)``, ``RUAA+``, ``A+(III)`` (регистр не важен).
_GRADE_RE: Final = re.compile(
    r"^(?:RU)?(?P<level>AAA|AA|A|BBB|BB|B|CCC|CC|C|D)(?P<sign>[+-])?(?:\([A-Z]{2,3}\))?$"
)

_WHITESPACE: Final = re.compile(r"\s+")


def normalize_rating_code(value: str | None) -> str | None:
    """Привести код рейтинга к сравнимому виду (без пробелов, как в источнике).

    ``None``/пустая строка → ``None``; текст не распознаётся как код рейтинга
    и не превращается в код насильно — возвращается очищенная строка, чтобы
    вызывающий сам решил, доверять ли ей (`is_rating_code`).
    """
    if value is None:
        return None
    cleaned = _WHITESPACE.sub("", value).strip()
    return cleaned or None


def is_rating_code(value: str | None) -> bool:
    """Строка является кодом рейтинга (``AAA(RU)``, ``ruAA+``), а не «отозван»."""
    if not value:
        return False
    candidate = _WHITESPACE.sub("", value)
    return _CODE_RE.match(candidate) is not None


def is_withdrawn_marker(value: str | None) -> bool:
    """Текст источника сообщает об отзыве рейтинга."""
    if not value:
        return False
    lowered = value.casefold()
    return any(marker in lowered for marker in WITHDRAWN_MARKERS)


def normalize_outlook(value: str | None) -> str | None:
    """Свести прогноз к каноническому значению (`OUTLOOK_CANONICAL`).

    Незнакомый текст возвращается очищенным и усечённым до длины колонки
    (`String(64)`): лучше показать формулировку источника, чем потерять её.
    """
    if value is None:
        return None
    cleaned = _WHITESPACE.sub(" ", value).strip(" .;")
    if not cleaned:
        return None
    canonical = OUTLOOK_CANONICAL.get(cleaned.casefold())
    return canonical or cleaned[:64]


def rating_grade(value: str | None) -> int | None:
    """Порядковый грейд рейтинга: ``0`` — ``AAA``, ``21`` — ``D``.

    Принимает обе национальные записи (``AAA(RU)`` АКРА и ``ruAAA`` Эксперт РА)
    и международные коды с уточнением шкалы (``A+(III)``). ``None`` — код не
    распознан: подставлять «средний» рейтинг вместо непонятного нельзя.
    """
    code = normalize_rating_code(value)
    if code is None:
        return None
    match = _GRADE_RE.match(code.upper())
    if match is None:
        return None
    level = f"{match.group('level')}{match.group('sign') or ''}"
    return RATING_GRADES.get(level)


def rating_quality(value: str | None) -> RatingQuality | None:
    """Группа качества рейтинга: первоклассный / средний / спекулятивный / дефолт."""
    grade = rating_grade(value)
    if grade is None:
        return None
    if grade <= GRADE_PRIME_MAX:
        return RatingQuality.INVESTMENT_PRIME
    if grade <= GRADE_INVESTMENT_MAX:
        return RatingQuality.INVESTMENT_MID
    if grade <= GRADE_SPECULATIVE_MAX:
        return RatingQuality.SPECULATIVE
    return RatingQuality.DISTRESSED


@dataclass(frozen=True, slots=True)
class IssuerRatingSnapshot:
    """Один рейтинг эмитента от агентства (строка `issuer_ratings`) без ORM.

    ``rating`` хранится в записи источника (``AAA(RU)`` / ``ruAAA``): шкалы
    агентств не пересчитываются друг в друга, сравнивается только грейд.
    """

    agency: str
    rating: str
    outlook: str | None = None
    rating_date: date | None = None
    is_withdrawn: bool = False
    source_url: str | None = None
    fetched_at: datetime | None = None

    @property
    def grade(self) -> int | None:
        """Порядковый грейд кода рейтинга (``None`` — код не распознан)."""
        return rating_grade(self.rating)

    @property
    def quality(self) -> RatingQuality | None:
        """Группа качества кода рейтинга."""
        return rating_quality(self.rating)

    @property
    def is_active(self) -> bool:
        """Рейтинг действующий: не отозван и код распознан."""
        return not self.is_withdrawn and self.grade is not None

    @property
    def has_negative_outlook(self) -> bool:
        """Прогноз негативный / развивающийся / рейтинг на пересмотре."""
        return normalize_outlook(self.outlook) in NEGATIVE_OUTLOOKS

    @property
    def agency_label(self) -> str:
        """Название агентства для текста причины риска и UI."""
        return AGENCY_LABELS.get(self.agency, self.agency)


def _grade_key(item: IssuerRatingSnapshot) -> int:
    """Грейд для сортировки: нераспознанный код уходит в конец (худший)."""
    grade = item.grade
    return len(RATING_LEVELS) if grade is None else grade


def active_ratings(
    ratings: Sequence[IssuerRatingSnapshot],
) -> tuple[IssuerRatingSnapshot, ...]:
    """Только действующие рейтинги (отозванные и нераспознанные отброшены)."""
    return tuple(item for item in ratings if item.is_active)


def withdrawn_ratings(
    ratings: Sequence[IssuerRatingSnapshot],
) -> tuple[IssuerRatingSnapshot, ...]:
    """Отозванные рейтинги — для пояснения «действующего рейтинга нет»."""
    return tuple(item for item in ratings if item.is_withdrawn)


def best_active_rating(
    ratings: Sequence[IssuerRatingSnapshot],
) -> IssuerRatingSnapshot | None:
    """Лучший действующий рейтинг (минимальный грейд) — для отображения.

    Агентства могут расходиться на одну ступень; для бейджа берётся лучший,
    для оценки риска — консервативный (:func:`worst_active_rating`).
    """
    active = active_ratings(ratings)
    return min(active, key=_grade_key) if active else None


def worst_active_rating(
    ratings: Sequence[IssuerRatingSnapshot],
) -> IssuerRatingSnapshot | None:
    """Консервативный действующий рейтинг (максимальный грейд) — для скоринга."""
    active = active_ratings(ratings)
    return max(active, key=_grade_key) if active else None
