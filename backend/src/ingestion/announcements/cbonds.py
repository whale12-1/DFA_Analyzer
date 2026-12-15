"""Cbonds как источник анонсов размещений ЦФА (этап 7.2).

Публичный JSON ``GET https://cbonds.ru/api/get-cfa-assets/`` (именно без
``www`` — у ``www.cbonds.ru`` самоподписанный TLS-сертификат) отдаёт записи
активных размещений и последних размещений по уже подключённым ОИС:
``document`` («ВБ Инвест, 16% 22mar2027, RUB (ЦФА, 48)»),
``date_of_end_placing``, ``maturity_date``, ``remaining_outstand_amount``,
``status_id``/``status_name``, ``information_system_operator_name``.

Поля маппятся в структурированный :class:`domain.upcoming.ParsedAnnouncement`
(эмитент, ставка, объём, даты, площадка, стадия) без повторного разбора
текста; идентификатор источника — ``web:cbonds``. Стадия считается по сроку
размещения: «Размещается» с будущей датой — ``open_book``, после срока —
``expired``; записи «В обращении» (последние размещения) в ленту открытых книг
не попадают.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, Final

from core.time import now_utc
from domain.types import (
    AnnouncementCouponKind,
    AnnouncementSourceKind,
    AnnouncementStage,
)
from domain.upcoming import (
    MOSCOW_TZ,
    ParsedAnnouncement,
    classify_stage,
    detect_ois_slug,
    parse_decimal,
)
from ingestion.announcements.models import AnnouncementSourceError, RawPost
from ingestion.http import MarketHttpClient, MarketHttpError

CBONDS_CFA_ASSETS_URL: Final = "https://cbonds.ru/api/get-cfa-assets/"
CBONDS_DFA_PAGE_URL: Final = "https://cbonds.ru/dfa/"
CBONDS_SOURCE_NAME: Final = "web:cbonds"

#: Статусы cbonds: 256 — «Размещается», 192 — «Последние размещения».
OPEN_STATUS_IDS: Final[frozenset[int]] = frozenset({256})
PLACED_STATUS_IDS: Final[frozenset[int]] = frozenset({192})

_RATE_RE: Final[re.Pattern[str]] = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
_DOTTED_DATE_RE: Final[re.Pattern[str]] = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
_ISO_DATE_RE: Final[re.Pattern[str]] = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def source_name() -> str:
    """Идентификатор источника в БД и `sync_runs`: ``web:cbonds``."""
    return CBONDS_SOURCE_NAME


def _text(value: Any) -> str | None:
    """Непустая строка источника без лишних пробелов (``None`` — пусто)."""
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def _parse_date(value: Any) -> date | None:
    """Дата ``ДД.ММ.ГГГГ`` (или ``YYYY-MM-DD``) из поля cbonds."""
    text = _text(value)
    if text is None:
        return None
    match = _DOTTED_DATE_RE.search(text)
    if match is not None:
        try:
            return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        except ValueError:
            return None
    match = _ISO_DATE_RE.search(text)
    if match is not None:
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def _parse_moment(value: Any) -> datetime | None:
    """Момент публикации (ISO) → aware UTC, если он есть в JSON."""
    text = _text(value)
    if text is None:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _parse_amount(value: Any) -> Decimal | None:
    """Сумма «100 000 000,00» → ``Decimal`` (``float`` не принимается)."""
    if value is None or isinstance(value, (bool, float)):
        return None
    if isinstance(value, int):
        return Decimal(value)
    if not isinstance(value, str) or not value.strip():
        return None
    return parse_decimal(value)


def _book_end_at(day: date) -> datetime:
    """Срок размещения «до даты» — конец дня по Москве в UTC."""
    return datetime.combine(day, time(23, 59), tzinfo=MOSCOW_TZ).astimezone(UTC)


def _status_id(value: Any) -> int | None:
    """Числовой ``status_id`` (строка/число; мусор → ``None``)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _issuer_from_document(document: str) -> str | None:
    """Эмитент из ``document``: часть до первой запятой."""
    head = document.split(",", 1)[0].strip()
    return head or None


def _rate_from_document(document: str) -> Decimal | None:
    """Ставка из ``document``: «ВБ Инвест, 16% 22mar2027…» → ``16``."""
    tail = document.split(",", 1)[1] if "," in document else document
    match = _RATE_RE.search(tail)
    if match is None:
        return None
    rate = parse_decimal(match.group(1))
    return rate if rate is not None and 0 < rate <= 100 else None


def _format_rate(rate: Decimal) -> str:
    """Ставка строкой без лишних нулей: ``16``, ``14.75``."""
    text = format(rate.quantize(Decimal("0.0001")), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _stage_for(
    *,
    status_id: int | None,
    status_name: str | None,
    book_end_at: datetime | None,
    now: datetime,
) -> AnnouncementStage:
    """Стадия анонса cbonds: активные книги открыты, прошедшие — ``expired``."""
    label = (status_name or "").casefold()
    if status_id in OPEN_STATUS_IDS or "размещается" in label:
        if book_end_at is not None and book_end_at < now:
            return AnnouncementStage.EXPIRED
        return AnnouncementStage.OPEN_BOOK
    if status_id in PLACED_STATUS_IDS or "в обращении" in label or "размещен" in label:
        return AnnouncementStage.EXPIRED
    return classify_stage(book_start_at=None, book_end_at=book_end_at, now=now)


def _raw_text(
    *,
    document: str,
    operator: str | None,
    end_date: date | None,
    maturity_date: date | None,
    volume: Decimal | None,
) -> str:
    """Человекочитаемый текст записи для `raw_text`/`content_hash`."""
    lines = [document]
    if operator:
        lines.append(f"Площадка ОИС: {operator}")
    if end_date is not None:
        lines.append(f"Размещение до: {end_date.strftime('%d.%m.%Y')}")
    if maturity_date is not None:
        lines.append(f"Погашение: {maturity_date.strftime('%d.%m.%Y')}")
    if volume is not None:
        lines.append(f"Объём: {volume}")
    return "\n".join(lines)


def parse_asset(item: Any, *, now: datetime) -> RawPost | None:
    """Запись ``body[]`` cbonds → :class:`RawPost` со структурированным разбором."""
    if not isinstance(item, dict):
        return None
    document = _text(item.get("document"))
    if document is None:
        return None
    raw_id = item.get("id")
    external_id = _text(str(raw_id)) if raw_id is not None else None
    if external_id is None:
        digest = hashlib.sha256(
            f"{document}|{item.get('date_of_end_placing')}".encode()
        ).hexdigest()[:32]
        external_id = f"cbonds-{digest}"
    operator = _text(item.get("information_system_operator_name"))
    end_date = _parse_date(item.get("date_of_end_placing"))
    book_end_at = _book_end_at(end_date) if end_date is not None else None
    maturity_date = _parse_date(item.get("maturity_date"))
    status_id = _status_id(item.get("status_id"))
    status_name = _text(item.get("status_name"))
    stage = _stage_for(
        status_id=status_id,
        status_name=status_name,
        book_end_at=book_end_at,
        now=now,
    )
    rate = _rate_from_document(document)
    coupon_kind = (
        AnnouncementCouponKind.FIXED if rate is not None else AnnouncementCouponKind.UNKNOWN
    )
    volume = _parse_amount(item.get("remaining_outstand_amount"))
    issuer = _issuer_from_document(document)
    source_url = _text(item.get("url")) or CBONDS_DFA_PAGE_URL
    parsed = ParsedAnnouncement(
        title=document[:200],
        issuer_name_raw=issuer,
        ois_slug=detect_ois_slug(operator) if operator else None,
        rate_text=f"{_format_rate(rate)}% годовых" if rate is not None else None,
        coupon_kind=coupon_kind,
        expected_rate_pct=rate,
        volume_rub=volume,
        book_start_at=None,
        book_end_at=book_end_at,
        maturity_date=maturity_date,
        term_days=None,
        qualified_only=None,
        stage=stage,
    )
    return RawPost(
        source_kind=AnnouncementSourceKind.WEB,
        source_name=CBONDS_SOURCE_NAME,
        external_id=external_id[:200],
        source_url=source_url,
        published_at=_parse_moment(item.get("published_at")),
        text=_raw_text(
            document=document,
            operator=operator,
            end_date=end_date,
            maturity_date=maturity_date,
            volume=volume,
        ),
        parsed=parsed,
    )


def parse_cbonds_assets(
    payload: Any,
    *,
    now: datetime,
    limit: int = 0,
) -> tuple[RawPost, ...]:
    """Разобрать ответ ``/api/get-cfa-assets/`` в публикации радара.

    :raises AnnouncementSourceError: ответ не содержит массива ``body``.
    """
    if not isinstance(payload, dict):
        raise AnnouncementSourceError(
            "cbonds: ответ не является JSON-объектом", status="parse_error"
        )
    body = payload.get("body")
    if not isinstance(body, list):
        raise AnnouncementSourceError("cbonds: в ответе нет массива body", status="parse_error")
    posts = [post for item in body if (post := parse_asset(item, now=now)) is not None]
    return tuple(posts[:limit] if limit > 0 else posts)


async def fetch_cbonds(
    client: MarketHttpClient,
    url: str = CBONDS_CFA_ASSETS_URL,
    *,
    limit: int,
    now: datetime | None = None,
) -> tuple[RawPost, ...]:
    """Забрать публичный JSON Cbonds и разобрать анонсы.

    :raises AnnouncementSourceError: HTTP-ошибка, таймаут/TLS или не-JSON ответ.
    """
    try:
        response = await client.get_response(url, raise_for_status=False)
    except MarketHttpError as exc:
        raise AnnouncementSourceError(str(exc)[:300], status="unavailable") from exc
    if response.status_code != 200:
        raise AnnouncementSourceError(
            f"GET {url} -> HTTP {response.status_code}",
            status="http_error",
            code=response.status_code,
        )
    try:
        payload = json.loads(response.text)
    except (TypeError, ValueError) as exc:
        raise AnnouncementSourceError(
            f"cbonds: ответ {url} не является JSON ({exc})", status="parse_error"
        ) from exc
    return parse_cbonds_assets(payload, now=now or now_utc(), limit=limit)


__all__ = [
    "CBONDS_CFA_ASSETS_URL",
    "CBONDS_DFA_PAGE_URL",
    "CBONDS_SOURCE_NAME",
    "OPEN_STATUS_IDS",
    "PLACED_STATUS_IDS",
    "fetch_cbonds",
    "parse_asset",
    "parse_cbonds_assets",
    "source_name",
]
