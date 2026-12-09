"""Тесты разбора ответа ЦБ РФ (`KeyRateXML`) на реальной фикстуре."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from core.config import Settings
from ingestion.cbr import (
    CbrParseError,
    KeyRatePoint,
    build_key_rate_request,
    key_rate_history_window,
    parse_key_rate_xml,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parse_key_rate_xml_collapses_daily_repeats() -> None:
    """ЦБ отдаёт значение на каждый день: в БД пишутся только изменения."""
    points = parse_key_rate_xml(_fixture("cbr_key_rate.xml"))

    assert [point.rate_percent for point in points] == [
        Decimal("14.50"),
        Decimal("14.25"),
        Decimal("14.00"),
    ]
    assert points[0].effective_date == date(2026, 6, 15)
    assert points[1].effective_date == date(2026, 6, 22)
    assert points[2].effective_date == date(2026, 7, 27)


def test_parse_key_rate_xml_applies_moscow_date() -> None:
    """`DT` приходит с `+03:00`: календарная дата должна остаться московской."""
    points = parse_key_rate_xml(_fixture("cbr_key_rate.xml"))

    assert all(isinstance(point.effective_date, date) for point in points)
    assert points[-1].effective_date == date(2026, 7, 27)


def test_parse_key_rate_xml_accepts_comma_decimal() -> None:
    xml = (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
        '<KeyRateXMLResponse xmlns="http://web.cbr.ru/"><KeyRateXMLResult><KeyRate>'
        "<KR><DT>2026-05-01T00:00:00+03:00</DT><Rate>15,50</Rate></KR>"
        "</KeyRate></KeyRateXMLResult></KeyRateXMLResponse></soap:Body></soap:Envelope>"
    )

    points = parse_key_rate_xml(xml)

    assert points == (KeyRatePoint(effective_date=date(2026, 5, 1), rate_percent=Decimal("15.50")),)


def test_parse_key_rate_xml_rejects_garbage() -> None:
    with pytest.raises(CbrParseError):
        parse_key_rate_xml("<html>502 Bad Gateway</html>")


def test_parse_key_rate_xml_rejects_empty_result() -> None:
    xml = (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
        '<KeyRateXMLResponse xmlns="http://web.cbr.ru/"><KeyRateXMLResult>'
        "</KeyRateXMLResult></KeyRateXMLResponse></soap:Body></soap:Envelope>"
    )

    with pytest.raises(CbrParseError):
        parse_key_rate_xml(xml)


def test_parse_key_rate_xml_rejects_non_positive_rate() -> None:
    xml = (
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
        '<KeyRateXMLResponse xmlns="http://web.cbr.ru/"><KeyRateXMLResult><KeyRate>'
        "<KR><DT>2026-05-01T00:00:00+03:00</DT><Rate>0</Rate></KR>"
        "</KeyRate></KeyRateXMLResult></KeyRateXMLResponse></soap:Body></soap:Envelope>"
    )

    with pytest.raises(CbrParseError):
        parse_key_rate_xml(xml)


def test_build_key_rate_request_contains_dates() -> None:
    body = build_key_rate_request(from_date=date(2024, 1, 1), to_date=date(2026, 12, 9))

    assert "<fromDate>2024-01-01</fromDate>" in body
    assert "<ToDate>2026-12-09</ToDate>" in body
    assert "KeyRateXML" in body


def test_build_key_rate_request_rejects_inverted_range() -> None:
    with pytest.raises(CbrParseError):
        build_key_rate_request(from_date=date(2026, 1, 2), to_date=date(2026, 1, 1))


def test_key_rate_history_window_uses_settings_depth() -> None:
    settings = Settings(environment="ci", cbr_key_rate_history_days=30)

    start, end = key_rate_history_window(settings, today=date(2026, 12, 9))

    assert end == date(2026, 12, 9)
    assert (end - start).days == 30
