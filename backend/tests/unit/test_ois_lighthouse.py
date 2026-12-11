"""Тесты коннектора ОИС «Лайтхаус»: блоки раскрытия, PDF и `.zip` решения.

Фикстура `lighthouse_disclosure_page.html` — реальная страница
`cfa.digital/disclosure` (16 КБ, 35 ссылок), урезанная до нужных разбору блоков:
решения № 10 (`.zip`), № 9 и № 2 (`.pdf`), а также «Правила ОИС» и «Регламент
признания квалифицированными инвесторами» — это не выпуски.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast
from urllib.parse import unquote

import pytest

from domain.types import ExtractionStatus
from ingestion.http import MarketHttpClient
from ingestion.ois.lighthouse import (
    LIGHTHOUSE_DISCLOSURE_URL,
    LighthouseConnector,
    decision_headings,
    group_documents,
    issue_number,
    parse_ru_month_date,
)
from ingestion.ois.normalizer import normalize_raw_issue

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ASSUMED_KEY_RATE = Decimal("16.50")


@pytest.fixture
def connector() -> LighthouseConnector:
    """Коннектор без HTTP-клиента: тестируются только чистые парсеры."""
    return LighthouseConnector(client=cast(MarketHttpClient, None))


def _page() -> str:
    return (FIXTURES / "lighthouse_disclosure_page.html").read_text(encoding="utf-8")


def test_parse_catalog_pairs_headings_with_documents(connector: LighthouseConnector) -> None:
    issues = connector.parse_catalog(_page())

    assert [issue.external_id for issue in issues] == [
        "LIGHTHOUSE-10",  # 25.02.2026 — решение в .zip
        "LIGHTHOUSE-9",  # 26.12.2023
        "LIGHTHOUSE-2",  # 20.10.2022
    ]
    by_id = {issue.external_id: issue for issue in issues}
    assert by_id["LIGHTHOUSE-10"].payload["document_kind"] == "zip"
    assert by_id["LIGHTHOUSE-9"].payload["document_kind"] == "pdf"
    assert unquote(by_id["LIGHTHOUSE-9"].pdf_url or "").endswith("Решение о выпуске №9.pdf")
    assert by_id["LIGHTHOUSE-9"].ois_name == "Лайтхаус"
    assert by_id["LIGHTHOUSE-9"].source_url == LIGHTHOUSE_DISCLOSURE_URL
    assert by_id["LIGHTHOUSE-9"].placement_date is not None
    assert by_id["LIGHTHOUSE-9"].placement_date.isoformat() == "2023-12-26"
    # Числа и ИНН в HTML не публикуются — не выдумываем.
    assert by_id["LIGHTHOUSE-9"].nominal is None
    assert by_id["LIGHTHOUSE-9"].issuer_inn is None


def test_title_comes_from_block_heading(connector: LighthouseConnector) -> None:
    issue = connector.parse_catalog(_page())[1]

    # Текст ссылки у всех документов — «Скачать», поэтому название из заголовка.
    assert issue.title.startswith("Решение № 9 о выпуске цифровых финансовых активов")
    assert "Скачать" not in issue.title


def test_service_documents_are_not_issues(connector: LighthouseConnector) -> None:
    issues = connector.parse_catalog(_page())
    haystack = " ".join(unquote(issue.pdf_url or "") for issue in issues)

    assert "Правила ОИС" not in haystack
    assert "Регламент" not in haystack
    assert len(issues) == 3


def test_decision_headings_filters_service_blocks() -> None:
    headings = decision_headings(_page())

    assert sorted(headings) == [2, 9, 10]
    assert headings[10].startswith("Решение № 10 о выпуске")


def test_parse_ru_month_date() -> None:
    assert parse_ru_month_date("Решение № 10 о выпуске от «25» февраля 2026 г.") is not None
    parsed = parse_ru_month_date("Решение № 10 от «25» февраля 2026 г.")
    assert parsed is not None and parsed.isoformat() == "2026-02-25"
    # Числовой формат даты — не этот помощник (его разбирает `parse_ru_date`).
    assert parse_ru_month_date("Регламент от 02.09.2026") is None
    assert parse_ru_month_date("Решение № 1 от «31» февраля 2026 г.") is None  # несуществующая дата
    assert parse_ru_month_date(None) is None


def test_issue_number_from_heading_and_file_name() -> None:
    assert issue_number("Решение № 10 о выпуске") == 10
    assert issue_number("/Решение о выпуске №9.pdf") == 9
    assert issue_number("/Правила ОИС.pdf") is None


def test_duplicate_number_prefers_pdf_over_archive() -> None:
    page = """
    <html><body>
      <div class="documents-item">
        <h2 class="documents-item__heading">Решение № 7 о выпуске<br>от «31» октября 2023 г.</h2>
        <a href="/Решение о выпуске №7.zip">Скачать</a>
      </div>
      <div class="documents-item">
        <h2 class="documents-item__heading">Решение № 7 о выпуске<br>от «31» октября 2023 г.</h2>
        <a href="/Решение о выпуске №7.pdf">Скачать</a>
      </div>
    </body></html>
    """

    documents = group_documents(page, LIGHTHOUSE_DISCLOSURE_URL)

    assert len(documents) == 1
    assert documents[0].kind == "pdf"
    assert documents[0].code == "LIGHTHOUSE-7"


def test_lighthouse_issue_requires_extraction(connector: LighthouseConnector) -> None:
    issue = connector.parse_catalog(_page())[0]

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
    assert normalized.cashflows == ()
    assert normalized.coupon_type is None
    assert normalized.maturity_date is None
