"""Коннектор реестра рейтингов АКРА (`acra-ratings.ru`).

Источник — публичный реестр рейтингуемых лиц. Поиск работает **по ИНН**: это
главное требование к коннектору (сопоставление эмитентов идёт строго по ИНН,
а не «по похожему названию»).

Как устроен доступ (проверено на живом источнике 11.12.2026):

1. ``GET /ratings/issuers/`` — страница реестра; в разметке лежит
   ``<meta name="api-token" content="…">`` — CSRF-токен для AJAX-запроса;
2. ``POST /local/ajax/get_rate_person.php`` с JSON
   ``{"text": "<ИНН>", "page": 1, "sort": ""}`` и заголовком ``X-CSRF-Token`` —
   ответ ``{"success": true, "data": {"items": [...], "total": N}}``;
3. в строке результата ``info[].rate.value`` — код рейтинга (``AAA(RU)``),
   прогноз, признак отзыва и ссылка на пресс-релиз с датой действия.

Особенность TLS: ``acra-ratings.ru`` отдаёт **неполную цепочку** (только
листовой сертификат), поэтому проверка TLS требует промежуточного
сертификата GlobalSign (`backend/certs/…pem`, настройка
`RATINGS_HTTP_CA_BUNDLE`). Отключать проверку TLS нельзя.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final
from urllib.parse import urljoin

import structlog

from core.time import MOSCOW_TZ, now_utc
from domain.ratings import (
    is_rating_code,
    is_withdrawn_marker,
    normalize_outlook,
    normalize_rating_code,
)
from ingestion.http import MarketHttpClient
from ingestion.ratings.base import (
    AGENCY_ACRA,
    AGENCY_SOURCES,
    RatingParseError,
    RatingRecord,
    store_rating_json_snapshot,
)

logger = structlog.get_logger(__name__)

ACRA_BASE_URL: Final = "https://www.acra-ratings.ru"
#: Страница реестра рейтингуемых лиц (здесь же лежит CSRF-токен).
ACRA_REGISTRY_URL: Final = f"{ACRA_BASE_URL}/ratings/issuers/"
#: AJAX-поиск рейтингов: POST JSON, заголовок `X-CSRF-Token`.
ACRA_SEARCH_URL: Final = f"{ACRA_BASE_URL}/local/ajax/get_rate_person.php"
#: ``rating_scale_id`` национальной рейтинговой шкалы АКРА.
ACRA_NATIONAL_SCALE_ID: Final = "106"
#: Маркер национальной шкалы в тексте источника.
ACRA_NATIONAL_SCALE_MARKER: Final = "национальная"

_ACRA_API_META_PREFIX: Final = '<meta name="api-token" content="'


@dataclass(frozen=True, slots=True)
class AcraRating:
    """Одно рейтинговое действие АКРА по рейтингуемому лицу."""

    rating: str
    outlook: str | None
    rating_date: date | None
    is_withdrawn: bool
    rating_scale: str | None = None
    rating_scale_id: str | None = None
    action_name: str | None = None
    press_release_url: str | None = None

    @property
    def is_national_scale(self) -> bool:
        """Рейтинг присвоен по национальной шкале (``AAA(RU)``), а не международной."""
        if self.rating_scale_id == ACRA_NATIONAL_SCALE_ID:
            return True
        if self.rating_scale and ACRA_NATIONAL_SCALE_MARKER in self.rating_scale.casefold():
            return True
        return self.rating.endswith("(RU)")


@dataclass(frozen=True, slots=True)
class AcraSubject:
    """Рейтингуемое лицо из ответа поиска АКРА."""

    title: str
    url: str
    ratings: tuple[AcraRating, ...]

    @property
    def national_rating(self) -> AcraRating | None:
        """Последнее по дате рейтинговое действие по национальной шкале."""
        candidates = [rating for rating in self.ratings if rating.is_national_scale]
        if not candidates:
            return None
        return max(candidates, key=lambda rating: rating.rating_date or date.min)


def registry_url() -> str:
    """Адрес страницы реестра (источник CSRF-токена)."""
    return ACRA_REGISTRY_URL


def search_url() -> str:
    """Адрес AJAX-поиска рейтингов."""
    return ACRA_SEARCH_URL


def extract_api_token(html: str) -> str | None:
    """Достать CSRF-токен из разметки страницы реестра (``None`` — не найден)."""
    index = html.find(_ACRA_API_META_PREFIX)
    if index < 0:
        return None
    start = index + len(_ACRA_API_META_PREFIX)
    end = html.find('"', start)
    if end < 0:
        return None
    return html[start:end] or None


def _timestamp_to_date(value: object) -> date | None:
    """Epoch-секунды пресс-релиза → календарная дата по Москве."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value <= 0:
        return None
    return datetime.fromtimestamp(value, tz=MOSCOW_TZ).date()


def _value_of(node: object) -> Mapping[str, Any]:
    """Развернуть обёртку ``{"type": …, "value": {…}}`` (пустой словарь, если нет)."""
    if not isinstance(node, Mapping):
        return {}
    value = node.get("value")
    return value if isinstance(value, Mapping) else {}


def parse_rating_entry(entry: Mapping[str, Any]) -> AcraRating | None:
    """Разобрать один элемент ``info[]`` строки поиска.

    ``None`` — элемент не содержит распознанного кода рейтинга.
    """
    rate = _value_of(entry.get("rate"))
    raw_title = rate.get("title")
    code = normalize_rating_code(raw_title if isinstance(raw_title, str) else None)
    withdrawn = bool(rate.get("is_withdrawn")) or is_withdrawn_marker(raw_title)
    if code is None:
        return None
    if not withdrawn and not is_rating_code(code):
        return None

    press_release = _value_of(entry.get("pressRelease"))
    forecast = rate.get("forecast")
    outlook = normalize_outlook(forecast if isinstance(forecast, str) else None)
    press_url = press_release.get("url")
    scale = rate.get("rating_scale")
    scale_id = rate.get("rating_scale_id")
    action_name = rate.get("action_name")
    return AcraRating(
        rating=code,
        outlook=None if withdrawn else outlook,
        rating_date=_timestamp_to_date(press_release.get("timestamp")),
        is_withdrawn=withdrawn,
        rating_scale=scale if isinstance(scale, str) else None,
        rating_scale_id=str(scale_id) if scale_id is not None else None,
        action_name=action_name if isinstance(action_name, str) else None,
        press_release_url=(
            urljoin(ACRA_BASE_URL, press_url) if isinstance(press_url, str) else None
        ),
    )


def parse_search_response(payload: object) -> tuple[AcraSubject, ...]:
    """Разобрать ответ AJAX-поиска АКРА в список рейтингуемых лиц.

    :raises RatingParseError: ответ не является объектом поиска или источник
        сообщил ``success: false``.
    """
    if not isinstance(payload, Mapping):
        msg = f"Ожидался объект ответа АКРА, получено {type(payload).__name__}"
        raise RatingParseError(msg)
    if payload.get("success") is False:
        msg = "АКРА вернула success=false в ответе поиска"
        raise RatingParseError(msg)
    data = payload.get("data")
    if not isinstance(data, Mapping):
        msg = "В ответе АКРА нет блока `data`"
        raise RatingParseError(msg)
    items = data.get("items")
    if not isinstance(items, Sequence) or isinstance(items, str | bytes):
        msg = "В ответе АКРА нет массива `data.items`"
        raise RatingParseError(msg)

    subjects: dict[str, AcraSubject] = {}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        entries = item.get("info")
        if not isinstance(entries, Sequence) or isinstance(entries, str | bytes):
            continue
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            person = _value_of(entry.get("ratePerson"))
            title = person.get("title")
            url = person.get("url")
            if not isinstance(title, str) or not isinstance(url, str):
                continue
            rating = parse_rating_entry(entry)
            if rating is None:
                continue
            absolute = urljoin(ACRA_BASE_URL, url)
            known = subjects.get(absolute)
            ratings = (rating,) if known is None else (*known.ratings, rating)
            subjects[absolute] = AcraSubject(
                title=_clean_title(title), url=absolute, ratings=ratings
            )
    return tuple(subjects.values())


def _clean_title(value: str) -> str:
    """Убрать HTML-экранирование из наименования (``&quot;`` → ``"``)."""
    return value.replace("&quot;", '"').replace("&amp;", "&").strip()


def select_subject(subjects: Sequence[AcraSubject]) -> AcraSubject | None:
    """Выбрать единственное рейтингуемое лицо из выдачи по ИНН.

    Поиск АКРА принимает ИНН и обычно возвращает одну организацию. Если
    результат неоднозначен (несколько лиц с национальным рейтингом), связывать
    рейтинг «на глаз» нельзя — возвращается ``None``.
    """
    if not subjects:
        return None
    if len(subjects) == 1:
        return subjects[0]
    with_rating = [subject for subject in subjects if subject.national_rating is not None]
    return with_rating[0] if len(with_rating) == 1 else None


def to_record(subject: AcraSubject) -> RatingRecord | None:
    """Собрать нормализованный рейтинг из карточки АКРА (``None`` — нет рейтинга)."""
    rating = subject.national_rating
    if rating is None:
        return None
    return RatingRecord(
        agency=AGENCY_ACRA,
        rating=rating.rating,
        outlook=rating.outlook,
        rating_date=rating.rating_date,
        is_withdrawn=rating.is_withdrawn,
        source_url=subject.url,
        subject=subject.title,
    )


async def fetch_api_token(client: MarketHttpClient) -> tuple[str, str]:
    """Загрузить страницу реестра и вернуть ``(CSRF-токен, HTML страницы)``.

    :raises RatingParseError: на странице нет мета-тега с токеном.
    """
    html = await client.get_text(ACRA_REGISTRY_URL)
    token = extract_api_token(html)
    if token is None:
        msg = f"АКРА: на странице {ACRA_REGISTRY_URL} нет мета-тега api-token"
        raise RatingParseError(msg)
    return token, html


async def lookup_rating(
    client: MarketHttpClient,
    *,
    inn: str,
    token: str,
) -> tuple[tuple[AcraSubject, ...], Any, str]:
    """Найти рейтинги организации по ИНН.

    :returns: ``(найденные лица, разобранный JSON, сырой текст ответа)``.
        Сырой текст возвращается для контура Raw.
    :raises RatingParseError: источник ответил не JSON.
    """
    body = json.dumps({"text": inn, "page": 1, "sort": ""}, ensure_ascii=False)
    headers = {
        "Content-Type": "application/json",
        "X-CSRF-Token": token,
        "Referer": ACRA_REGISTRY_URL,
        "Origin": ACRA_BASE_URL,
    }
    text = await client.post_text(ACRA_SEARCH_URL, content=body, headers=headers)
    try:
        document: Any = json.loads(text)
    except json.JSONDecodeError as exc:
        msg = f"АКРА вернула не JSON по ИНН {inn}"
        raise RatingParseError(msg) from exc
    return parse_search_response(document), document, text


async def store_snapshot(
    session: Any,
    storage: Any,
    *,
    inn: str,
    document: Any,
) -> None:
    """Сохранить снимок ответа поиска АКРА в контур Raw (по SHA-256)."""
    await store_rating_json_snapshot(
        session,
        storage,
        source=AGENCY_SOURCES[AGENCY_ACRA],
        external_id=f"issuer:{inn}",
        source_url=f"{ACRA_SEARCH_URL}#inn={inn}",
        document=document,
        fetched_at=now_utc(),
    )


__all__ = [
    "ACRA_BASE_URL",
    "ACRA_NATIONAL_SCALE_ID",
    "ACRA_REGISTRY_URL",
    "ACRA_SEARCH_URL",
    "AcraRating",
    "AcraSubject",
    "extract_api_token",
    "fetch_api_token",
    "lookup_rating",
    "parse_rating_entry",
    "parse_search_response",
    "registry_url",
    "search_url",
    "select_subject",
    "store_snapshot",
    "to_record",
]
