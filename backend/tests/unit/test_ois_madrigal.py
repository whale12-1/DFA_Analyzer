"""Тесты коннектора ОИС «Мадригал ОИС»: таблица раскрытия и прямые PDF решений.

Фикстура `madrigal_disclosure_page.html` — реальная страница
`цфа-мадригал.рф/disclosure` (211 КБ), урезанная до таблицы выпусков (заголовок
и единственный выпуск `msb-ML-052026-00001`) и блока служебных документов
(правила, тарифы) — это не выпуски.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast
from urllib.parse import unquote

import pytest

from domain.types import ExtractionStatus
from ingestion.html import ExtractedLink, TableRow
from ingestion.http import MarketHttpClient
from ingestion.ois.madrigal import (
    MADRIGAL_DISCLOSURE_URL,
    MadrigalConnector,
    decision_document,
    group_documents,
    issuer_name,
)
from ingestion.ois.normalizer import normalize_raw_issue

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ASSUMED_KEY_RATE = Decimal("16.50")


@pytest.fixture
def connector() -> MadrigalConnector:
    """Коннектор без HTTP-клиента: тестируются только чистые парсеры."""
    return MadrigalConnector(client=cast(MarketHttpClient, None))


def _page() -> str:
    return (FIXTURES / "madrigal_disclosure_page.html").read_text(encoding="utf-8")


def test_parse_catalog_reads_single_issue(connector: MadrigalConnector) -> None:
    issues = connector.parse_catalog(_page())

    assert [issue.external_id for issue in issues] == ["MSB-ML-052026-00001"]
    issue = issues[0]
    assert issue.ois_name == "Мадригал ОИС"
    assert issue.source_url == MADRIGAL_DISCLOSURE_URL
    assert issue.issuer_name == "ООО МСБ-Лизинг"
    assert issue.payload["document_kind"] == "pdf"
    assert issue.payload["status"] == "Погашен"
    assert issue.placement_date is not None
    assert issue.placement_date.isoformat() == "2026-02-02"
    # Номинал/ставка/ИНН публикуются только в PDF — не выдумываем.
    assert issue.nominal is None
    assert issue.issuer_inn is None
    assert issue.coupon_rate is None


def test_decision_link_preferred_over_signature(connector: MadrigalConnector) -> None:
    issue = connector.parse_catalog(_page())[0]

    assert unquote(issue.pdf_url or "").endswith(".pdf")
    assert ".sig" not in (issue.pdf_url or "")
    assert issue.title.startswith("Выпуск ООО МСБ-Лизинг msb-ML-052026-00001")


def test_service_documents_outside_table_are_not_issues(connector: MadrigalConnector) -> None:
    issues = connector.parse_catalog(_page())
    haystack = " ".join(unquote(issue.pdf_url or "") for issue in issues)

    assert "Правила" not in haystack
    assert "Тарифы" not in haystack
    assert len(issues) == 1


def test_header_row_without_documents_is_skipped() -> None:
    page = """
    <table>
      <tr><th>Информация о выпуске</th><th>Статус выпуска</th></tr>
      <tr>
        <td>Выпуск ООО «Тест» test-T-01-2027-00002</td>
        <td>2.000.000</td>
        <td>2.000.000</td>
        <td>В обороте</td>
        <td>10.01.2027 12.01.2027</td>
        <td>30 дней</td>
        <td><a href="/upload/iblock/abc/test.pdf">Решение о выпуске</a></td>
      </tr>
    </table>
    """

    documents = group_documents(page, MADRIGAL_DISCLOSURE_URL)

    assert len(documents) == 1
    assert documents[0].code == "TEST-T-01-2027-00002"
    assert documents[0].issuer_name == "ООО «Тест»"
    assert documents[0].placement_date is not None
    assert documents[0].placement_date.isoformat() == "2027-01-10"


def test_single_document_row_counts_as_decision() -> None:
    row = TableRow(
        cells=(
            "Выпуск ООО «Тест» test-T-01-2027-00003",
            "1",
            "1",
            "В обороте",
            "01.02.2027",
        ),
        links=(
            ExtractedLink(
                url=f"{MADRIGAL_DISCLOSURE_URL}/upload/iblock/x/y.pdf",
                text="Скачать",
                is_pdf=True,
                is_archive=False,
            ),
        ),
    )

    document = decision_document(row)

    assert document is not None
    assert document[1] == "pdf"


def test_issuer_name_strips_title_prefix_and_code() -> None:
    assert (
        issuer_name("Выпуск ООО МСБ-Лизинг msb-ML-052026-00001", "MSB-ML-052026-00001")
        == "ООО МСБ-Лизинг"
    )
    assert issuer_name("Без префикса", "NONE") == "Без префикса"
    assert issuer_name("Выпуск MSB-ML-052026-00001", "MSB-ML-052026-00001") is None


def test_madrigal_issue_requires_extraction(connector: MadrigalConnector) -> None:
    issue = connector.parse_catalog(_page())[0]

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
    assert normalized.cashflows == ()
    assert normalized.coupon_type is None
    assert normalized.maturity_date is None
