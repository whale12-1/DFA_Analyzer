"""Коннектор ЦБ РФ: ключевая ставка через веб-сервис DailyInfo (SOAP).

Источник — официальный ``https://www.cbr.ru/DailyInfoWebServ/DailyInfo.asmx``.
Метод ``KeyRateXML`` отдаёт **дату вступления ставки в силу** и значение по всем
дням диапазона (одна и та же ставка повторяется, пока не изменится), поэтому
перед записью в БД ряд схлопывается по фактическим изменениям.

Почему SOAP, а не «парсинг сайта»: это официальный машиночитаемый интерфейс ЦБ,
он стабилен и не требует HTML-скрейпинга (скраперы ОИС — отдельный этап 2Б).

Все величины — ``Decimal``; даты — календарные по Москве (``DT`` приходит с
``+03:00``).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import structlog
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings
from core.storage import FileStorage
from core.time import MOSCOW_TZ, now_utc
from db.models.rates import CbrKeyRate
from ingestion.http import MarketHttpClient
from ingestion.raw import SOURCE_CBR_DAILY_INFO, store_raw_document, xml_payload

logger = structlog.get_logger(__name__)

CBR_DAILY_INFO_URL = "https://www.cbr.ru/DailyInfoWebServ/DailyInfo.asmx"
CBR_KEY_RATE_SOAP_ACTION = "http://web.cbr.ru/KeyRateXML"

KEY_RATE_REQUEST_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
               xmlns:xsd="http://www.w3.org/2001/XMLSchema"
               xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <KeyRateXML xmlns="http://web.cbr.ru/">
      <fromDate>{from_date}</fromDate>
      <ToDate>{to_date}</ToDate>
    </KeyRateXML>
  </soap:Body>
</soap:Envelope>"""


class CbrParseError(ValueError):
    """Ответ ЦБ РФ не соответствует ожидаемой схеме."""


@dataclass(frozen=True, slots=True)
class KeyRatePoint:
    """Действующая ключевая ставка с определённой даты."""

    effective_date: date
    rate_percent: Decimal


@dataclass(frozen=True, slots=True)
class KeyRateSyncResult:
    """Итог синхронизации ключевой ставки."""

    points_parsed: int
    points_saved: int
    latest_rate_percent: Decimal | None
    latest_effective_date: date | None
    raw_document_created: bool


def _local_name(tag: str) -> str:
    """Имя элемента без namespace-prefix (SOAP/XML Schema бывают разными)."""
    return tag.rsplit("}", 1)[-1]


def build_key_rate_request(*, from_date: date, to_date: date) -> str:
    """SOAP-конверт запроса ``KeyRateXML`` за диапазон дат."""
    if to_date < from_date:
        msg = f"Конец диапазона {to_date} раньше начала {from_date}"
        raise CbrParseError(msg)
    return KEY_RATE_REQUEST_TEMPLATE.format(
        from_date=from_date.isoformat(), to_date=to_date.isoformat()
    )


def _parse_date(value: str | None) -> date:
    """Разобрать ``DT`` вида ``2026-12-09T00:00:00+03:00``."""
    if not value:
        msg = "В ответе ЦБ РФ отсутствует дата ставки (DT)"
        raise CbrParseError(msg)
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        msg = f"Не удалось разобрать дату ставки ЦБ РФ: {value!r}"
        raise CbrParseError(msg) from exc
    if moment.tzinfo is not None:
        return moment.astimezone(MOSCOW_TZ).date()
    return moment.date()


def _parse_rate(value: str | None) -> Decimal:
    """Разобрать значение ставки (в ответе бывает и запятая, и точка)."""
    if value is None or not value.strip():
        msg = "В ответе ЦБ РФ отсутствует значение ставки (Rate)"
        raise CbrParseError(msg)
    try:
        rate = Decimal(value.strip().replace(",", "."))
    except InvalidOperation as exc:
        msg = f"Не удалось разобрать ставку ЦБ РФ: {value!r}"
        raise CbrParseError(msg) from exc
    if not rate.is_finite() or rate <= 0:
        msg = f"Некорректная ключевая ставка ЦБ РФ: {rate}"
        raise CbrParseError(msg)
    return rate


def parse_key_rate_xml(xml_text: str) -> tuple[KeyRatePoint, ...]:
    """Разобрать SOAP-ответ ``KeyRateXML`` в точки «дата → ставка».

    Возвращаются только **изменения** ставки: ЦБ отдаёт значение для каждого дня
    диапазона, повторяя действующую ставку. Результат отсортирован по дате.
    """
    try:
        root = ET.fromstring(xml_text)  # noqa: S314 - источник официальный, HTTPS
    except ET.ParseError as exc:
        msg = f"Ответ ЦБ РФ не является корректным XML: {exc}"
        raise CbrParseError(msg) from exc

    by_date: dict[date, Decimal] = {}
    for element in root.iter():
        if _local_name(element.tag) != "KR":
            continue
        raw_date: str | None = None
        raw_rate: str | None = None
        for child in element:
            name = _local_name(child.tag)
            if name == "DT":
                raw_date = child.text
            elif name == "Rate":
                raw_rate = child.text
        by_date[_parse_date(raw_date)] = _parse_rate(raw_rate)

    if not by_date:
        msg = "В ответе ЦБ РФ не найдено ни одной точки KeyRate"
        raise CbrParseError(msg)

    changes: list[KeyRatePoint] = []
    for point_date in sorted(by_date):
        rate = by_date[point_date]
        if not changes or changes[-1].rate_percent != rate:
            changes.append(KeyRatePoint(effective_date=point_date, rate_percent=rate))
    return tuple(changes)


def key_rate_history_window(settings: Settings, *, today: date) -> tuple[date, date]:
    """Диапазон запроса истории ключевой ставки (по умолчанию ~2 года)."""
    start = today - timedelta(days=max(1, settings.cbr_key_rate_history_days))
    return start, today


async def sync_key_rates(
    session: AsyncSession,
    *,
    client: MarketHttpClient,
    storage: FileStorage,
    from_date: date,
    to_date: date,
) -> KeyRateSyncResult:
    """Загрузить историю ключевой ставки и идемпотентно записать её в БД.

    Идемпотентность: ``INSERT ... ON CONFLICT (effective_date) DO UPDATE`` по
    первичному ключу — повторный прогон обновляет значения, но не плодит строки.
    """
    request_body = build_key_rate_request(from_date=from_date, to_date=to_date)
    xml_text = await client.post_text(
        CBR_DAILY_INFO_URL,
        content=request_body,
        headers={
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": CBR_KEY_RATE_SOAP_ACTION,
        },
    )
    points = parse_key_rate_xml(xml_text)
    fetched_at = now_utc()

    created_raw = await store_raw_document(
        session,
        storage,
        source=SOURCE_CBR_DAILY_INFO,
        external_id=f"KeyRateXML:{from_date.isoformat()}:{to_date.isoformat()}",
        content_type="text/xml",
        payload=xml_payload(source_url=CBR_DAILY_INFO_URL, body=xml_text),
        fetched_at=fetched_at,
    )

    if points:
        statement = pg_insert(CbrKeyRate).values(
            [
                {
                    "effective_date": point.effective_date,
                    "rate": point.rate_percent,
                    "fetched_at": fetched_at,
                }
                for point in points
            ]
        )
        statement = statement.on_conflict_do_update(
            index_elements=[CbrKeyRate.effective_date],
            set_={"rate": statement.excluded.rate, "fetched_at": statement.excluded.fetched_at},
        )
        await session.execute(statement)

    latest = points[-1]
    logger.info(
        "cbr_key_rates_synced",
        from_date=str(from_date),
        to_date=str(to_date),
        points=len(points),
        latest_rate=str(latest.rate_percent),
        latest_effective_date=str(latest.effective_date),
        raw_created=created_raw,
    )
    return KeyRateSyncResult(
        points_parsed=len(points),
        points_saved=len(points),
        latest_rate_percent=latest.rate_percent,
        latest_effective_date=latest.effective_date,
        raw_document_created=created_raw,
    )
