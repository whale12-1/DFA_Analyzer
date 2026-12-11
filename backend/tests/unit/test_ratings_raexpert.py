"""Тесты разбора реестра Эксперт РА (фикстуры — реальные ответы, урезанные)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from ingestion.ratings.base import RatingParseError
from ingestion.ratings.raexpert import (
    candidate_matches,
    extract_csrf_token,
    parse_company_candidates,
    parse_company_card,
    select_rating,
    to_record,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
SOVCOM_INN = "4401116480"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_extract_csrf_token_from_search_page() -> None:
    token = extract_csrf_token(_fixture("raex_companies_search_sovcom.html"))
    assert token is not None
    assert token.startswith("JDJ5JDEw")
    assert extract_csrf_token("<html></html>") is None


def test_parse_company_candidates_returns_absolute_links() -> None:
    companies = parse_company_candidates(_fixture("raex_companies_search_sovcom.html"))

    assert len(companies) == 6
    assert companies[0].title == 'ПАО "СОВКОМБАНК"'
    assert companies[0].url == "https://raexpert.ru/database/companies/sovkombank"


def test_candidate_matches_rejects_same_brand_other_entity() -> None:
    companies = parse_company_candidates(_fixture("raex_companies_search_sovcom.html"))
    bank = companies[0]
    leasing = companies[2]
    assert candidate_matches(bank, "Совкомбанк")
    # «Совкомбанк Лизинг» — другое юрлицо: одно короткое слово не признак связи.
    assert not candidate_matches(leasing, "Совкомбанк")


def test_parse_company_card_reads_inn_and_latest_rating() -> None:
    card = parse_company_card(
        _fixture("raex_company_card_sovcom.html"),
        url="https://raexpert.ru/database/companies/sovkombank",
    )

    assert card.inn == SOVCOM_INN
    latest = card.latest
    assert latest is not None
    assert latest.rating == "ruAA"
    assert latest.outlook == "Стабильный"
    assert latest.rating_date == date(2026, 6, 19)
    assert latest.is_withdrawn is False
    assert card.ratings[1].rating_date == date(2025, 6, 24)


def test_to_record_uses_card_url_as_source() -> None:
    card = parse_company_card(
        _fixture("raex_company_card_sovcom.html"),
        url="https://raexpert.ru/database/companies/sovkombank",
    )
    record = to_record(card, subject='ПАО "СОВКОМБАНК"')

    assert record is not None
    assert record.agency == "raexpert"
    assert record.rating == "ruAA"
    assert record.outlook == "Стабильный"
    assert record.source_url == card.url
    assert record.subject == 'ПАО "СОВКОМБАНК"'


def test_withdrawn_rating_keeps_last_assigned_code() -> None:
    html = """
    <html><body><table class="object-rating-table">
      <tr><th>Национальная шкала</th><th>Рейтинг под наблюдением</th><th>Дата</th></tr>
      <tr><td>отозван отозван, 09.02.2026</td><td>—</td><td>09.02.2026</td></tr>
      <tr><td>ruAA ruAA, Стабильный, 24.06.2025</td><td>—</td><td>24.06.2025</td></tr>
    </table></body></html>
    """
    card = parse_company_card(html, url="https://raexpert.ru/database/companies/x")
    latest = select_rating(card)

    assert latest is not None
    assert latest.rating == "ruAA"
    assert latest.is_withdrawn is True
    assert latest.outlook is None
    assert latest.rating_date == date(2026, 2, 9)


def test_esg_table_is_ignored() -> None:
    html = """
    <html><body>
      <table class="object-rating-table -rating-esg">
        <tr><th>Шкала Эксперт РА</th><th>Шкала Банка России</th><th>Прогноз</th><th>Дата</th></tr>
        <tr><td>ESG-II(b)</td><td>ESG-A</td><td>Позитивный</td><td>28.12.2024</td></tr>
      </table>
      <table class="object-rating-table">
        <tr><th>Национальная шкала</th><th>Прогноз</th><th>Дата</th></tr>
        <tr><td>ruA- ruA-, Стабильный, 07.04.2026</td><td>Стабильный</td><td>07.04.2026</td></tr>
      </table>
    </body></html>
    """
    card = parse_company_card(html)
    latest = card.latest

    assert latest is not None
    assert latest.rating == "ruA-"


def test_parse_company_card_without_rating_table_raises() -> None:
    with pytest.raises(RatingParseError):
        parse_company_card("<html><body>нет таблицы</body></html>")


def test_company_without_rating_is_not_an_error() -> None:
    # Компания есть в базе агентства, но рейтинга у неё нет: таблицы нет, ИНН есть.
    html = "<html><body><div>Реквизиты ИНН 7730176955</div></body></html>"
    card = parse_company_card(html, url="https://raexpert.ru/database/companies/1000044512")

    assert card.inn == "7730176955"
    assert card.ratings == ()
    assert card.latest is None
    assert to_record(card) is None
