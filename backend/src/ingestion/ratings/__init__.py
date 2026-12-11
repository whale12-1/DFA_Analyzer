"""Коннекторы официальных реестров кредитных рейтингов (этап 3Б-1).

Слой `ingestion`: коннекторы читают публичные реестры (АКРА, Эксперт РА),
пишут снимки ответов в контур Raw (`raw_documents`) и нормализованную таблицу
`issuer_ratings`. Ни FastAPI, ни сервисов здесь нет.
"""

from __future__ import annotations

from ingestion.ratings.base import (
    AGENCY_ACRA,
    AGENCY_RAEXPERT,
    SOURCE_RATINGS_ACRA,
    SOURCE_RATINGS_RAEXPERT,
    RatingParseError,
    RatingRecord,
)

__all__ = [
    "AGENCY_ACRA",
    "AGENCY_RAEXPERT",
    "SOURCE_RATINGS_ACRA",
    "SOURCE_RATINGS_RAEXPERT",
    "RatingParseError",
    "RatingRecord",
]
