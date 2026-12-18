"""Юнит-тесты парсеров банковских форм ЦБ РФ (`CreditOrgInfo.asmx`), ОГРН и RAEX."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest

from extraction.reader import PdfDocument
from extraction.templates.atoken import AtokenProfile
from extraction.templates.atomyze import AtomyzeProfile
from ingestion.cbr_banks import (
    FALLBACK_BANK_REG_NUMBERS,
    CbrBanksClient,
    parse_f123_capital,
    parse_f135_ratios,
    parse_f806_balance,
    parse_f807_profit,
    parse_form_dates,
    parse_full_co_list,
)
from ingestion.http import HttpSettings, MarketHttpClient
from ingestion.ratings.raexpert import fetch_csrf_token

F123_XML = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body><Data123FormFullXMLResponse xmlns="http://web.cbr.ru/">
    <Data123FormFullXMLResult><F123DATA OnDate="20261101" xmlns="">
      <F123><CODE>000</CODE><NAME>Капитал итого</NAME><VALUE>503170184</VALUE></F123>
      <F123><CODE>100</CODE><NAME>Базовый</NAME><VALUE>300000000</VALUE></F123>
    </F123DATA></Data123FormFullXMLResult>
  </Data123FormFullXMLResponse></soap:Body>
</soap:Envelope>"""

F135_XML = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body><Data135FormFullXMLResponse xmlns="http://web.cbr.ru/">
    <Data135FormFullXMLResult><F135DATA OnDate="20261101" xmlns="">
      <F135_3><C3>Н1.0</C3><V3>11.757</V3></F135_3>
      <F135_3><C3>Н1.1</C3><V3>9.194</V3></F135_3>
      <F135_3><C3>Н1.2</C3><V3>10.221</V3></F135_3>
    </F135DATA></Data135FormFullXMLResult>
  </Data135FormFullXMLResponse></soap:Body>
</soap:Envelope>"""

F806_XML = """<?xml version="1.0" encoding="utf-8"?>
<Docs OnDate="01.01.2026 0:00:00">
  <f806>
    <row NUM_STR="14" LABEL="Всего активов" KOL3="4393277758.000" />
    <row NUM_STR="24" LABEL="Всего обязательств" KOL3="3934170959.000" />
    <row NUM_STR="38" LABEL="Всего источников собственных средств" KOL3="459106799.000" />
  </f806>
</Docs>"""

F807_XML = """<?xml version="1.0" encoding="utf-8"?>
<Docs OnDate="01.01.2026 0:00:00">
  <f807-1>
    <row NUM_STR="26" LABEL="Прибыль (убыток) за отчетный период" KOL3="40864158.000" />
  </f807-1>
</Docs>"""

DATES_XML = """<?xml version="1.0" encoding="utf-8"?>
<Dates><dt>2026-10-01T00:00:00</dt><dt>2026-11-01T00:00:00</dt></Dates>"""


def test_parse_cbr_xml_forms_use_decimal_rubles() -> None:
    assert parse_f123_capital(F123_XML) == Decimal("503170184000.00")
    assert parse_f135_ratios(F135_XML) == {
        "n1_0": Decimal("11.757000"),
        "n1_1": Decimal("9.194000"),
        "n1_2": Decimal("10.221000"),
    }
    assert parse_f806_balance(F806_XML) == {
        "total_assets_f806": Decimal("4393277758000.00"),
        "total_liabilities_f806": Decimal("3934170959000.00"),
        "equity_f806": Decimal("459106799000.00"),
    }
    assert parse_f807_profit(F807_XML) == Decimal("40864158000.00")
    assert parse_form_dates(DATES_XML) == (date(2026, 10, 1), date(2026, 11, 1))


def test_parse_full_co_list_and_fallback() -> None:
    html = """
    <table>
      <tr><td>963</td><td>ПАО "Совкомбанк"</td><td>4401116480</td><td>Действующая</td></tr>
      <tr><td>1000</td><td>Банк ВТБ (ПАО)</td><td>7702070139</td><td>Действующая</td></tr>
    </table>
    """
    mapping = parse_full_co_list(html)
    assert mapping == {"4401116480": 963, "7702070139": 1000}
    assert FALLBACK_BANK_REG_NUMBERS["7744001497"] == 354


async def test_cbr_client_uses_credprg_typo_for_get_dates() -> None:
    seen_bodies: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8")
        seen_bodies.append(body)
        if "GetDatesForF123" in body or "GetDatesForF135" in body:
            assert "<CredprgNumber>963</CredprgNumber>" in body
            return httpx.Response(200, text=DATES_XML)
        if "Data123FormFullXML" in body:
            return httpx.Response(200, text=F123_XML)
        if "Data135FormFullXML" in body:
            return httpx.Response(200, text=F135_XML)
        if "GetF806Xml" in body:
            return httpx.Response(200, text=F806_XML)
        if "GetF807Xml" in body:
            return httpx.Response(200, text=F807_XML)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with MarketHttpClient(HttpSettings(max_retries=1), transport=transport) as client:
        snap = await CbrBanksClient(client, pause_seconds=0.0).fetch_bank_snapshot(
            inn="4401116480", reg_number=963
        )
    assert snap is not None
    assert snap.report_date == date(2026, 11, 1)
    assert snap.capital_f123 == Decimal("503170184000.00")
    assert snap.n1_0 == Decimal("11.757000")
    assert snap.total_assets_f806 == Decimal("4393277758000.00")
    assert snap.net_profit_f807 == Decimal("40864158000.00")
    assert len(seen_bodies) == 6


def test_atomyze_and_atoken_extract_ogrn_from_alt_issuer_section() -> None:
    atomyze_doc = PdfDocument.from_text_pages(
        [
            "Оператор Платформы – ООО «Атомайз» (ОГРН 1207700427714). "
            "2. Сведения о лице, выпускающем цифровые финансовые активы: "
            "Полное наименование: Общество с ограниченной ответственностью «Цифровые активы». "
            "Сокращенное наименование: ООО «Цифровые активы». "
            "Сведения о государственной регистрации: ОГРН 1217700175197. "
            "Сведения о сайте: https://indigital.ru"
        ]
    )
    req = AtomyzeProfile().issuer_requisites(atomyze_doc)
    assert req["issuer_ogrn"] == "1217700175197"
    assert req["issuer_name"] == "Общество с ограниченной ответственностью «Цифровые активы»"

    atoken_doc = PdfDocument.from_text_pages(
        [
            "2.1. Сведения о лице, выпускающем ЦФА. "
            "Полное наименование Эмитента на русском языке: ООО «Тест Эмитент». "
            "ОГРН 1157746000001. "
            "2.2. Оператор информационной системы: АО «АЛЬФА-БАНК», ОГРН 1027700067328."
        ]
    )
    req_a = AtokenProfile().issuer_requisites(atoken_doc)
    assert req_a["issuer_ogrn"] == "1157746000001"


@pytest.mark.asyncio
async def test_raexpert_fetch_csrf_retries_transient_failure() -> None:
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(503, text="Service Unavailable")
        return httpx.Response(200, text='<input name="CSRFToken" value="TOK-123" />')

    transport = httpx.MockTransport(handler)
    async with MarketHttpClient(
        HttpSettings(max_retries=1, backoff_seconds=0.0), transport=transport
    ) as client:
        token, _html = await fetch_csrf_token(client, attempts=3, retry_delay_seconds=0.0)
    assert token == "TOK-123"
    assert attempts == 2
