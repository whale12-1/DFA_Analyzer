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
  как есть, чтобы не потерять данные источника.
"""

from __future__ import annotations

import re
from typing import Final

__all__ = [
    "OUTLOOK_CANONICAL",
    "RATING_LEVELS",
    "is_rating_code",
    "is_withdrawn_marker",
    "normalize_outlook",
    "normalize_rating_code",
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

_LEVEL = "|".join(re.escape(level) for level in RATING_LEVELS)
#: Код рейтинга: ``ruAAA``, ``AAA(RU)``, ``BB+(RU)``, ``A+ (III)``, ``ruBBB-``.
_CODE_RE: Final = re.compile(
    rf"^(?:ru)?(?:{_LEVEL})(?:\((?:RU|III|[A-Z]{{2,3}})\))?$",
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
