"""Тесты коннектора ОИС «МРЦ»: таблица раскрытия и решения в `.zip`.

Фикстура `mrz_disclosure_page.html` — реальная страница
`mrz.ru/company/raskrytie-informatsii-o-platforme-tsfa/` (48 КБ), урезанная до
нужных разбору строк: два выпуска (`Элемент Лизинг №1` и «Спитзмар Лимитед
выпуск №1») и строки тарифов/правил — это не выпуски.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast
from urllib.parse import unquote

import pytest

from domain.types import ExtractionStatus
from ingestion.html import extract_table_rows
from ingestion.http import MarketHttpClient
from ingestion.ois.mrz import (
    MRZ_DISCLOSURE_URL,
    MrzConnector,
    cfa_document,
    group_documents,
    issue_code,
    transliterate,
)
from ingestion.ois.normalizer import normalize_raw_issue

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ASSUMED_KEY_RATE = Decimal("16.50")


@pytest.fixture
def connector() -> MrzConnector:
    """Коннектор без HTTP-клиента: тестируются только чистые парсеры."""
    return MrzConnector(client=cast(MarketHttpClient, None))


def _page() -> str:
    return (FIXTURES / "mrz_disclosure_page.html").read_text(encoding="utf-8")


def test_parse_catalog_reads_issue_rows(connector: MrzConnector) -> None:
    issues = connector.parse_catalog(_page())

    assert [issue.external_id for issue in issues] == [
        "MRZ-ELEMENT-LIZING",  # 17.11.2026 — свежее решение
        "MRZ-SPITZMAR",  # 29.08.2025 — в архиве Word, PDF нет
    ]
    by_id = {issue.external_id: issue for issue in issues}
    element = by_id["MRZ-ELEMENT-LIZING"]
    assert element.ois_name == "МРЦ"
    assert element.source_url == MRZ_DISCLOSURE_URL
    assert element.issuer_name == "ООО «Элемент Лизинг»"
    assert element.payload["document_kind"] == "zip"
    assert element.payload["status"] == "В обороте"
    assert element.placement_date is not None
    assert element.placement_date.isoformat() == "2026-11-17"
    assert unquote(element.pdf_url or "").endswith("/upload/cfa/Элемент_Лизинг.zip")
    # Числа и ИНН в HTML не публикуются — не выдумываем.
    assert element.nominal is None
    assert element.issuer_inn is None
    assert element.coupon_rate is None


def test_signature_and_service_documents_are_not_issues(connector: MrzConnector) -> None:
    issues = connector.parse_catalog(_page())
    haystack = " ".join(unquote(issue.pdf_url or "") for issue in issues)

    assert ".sig" not in haystack
    assert "Тарифы" not in haystack
    assert "Правила" not in haystack
    assert len(issues) == 2


def test_title_contains_code_and_row_title(connector: MrzConnector) -> None:
    issue = connector.parse_catalog(_page())[0]

    assert issue.title.startswith("Элемент Лизинг №1")
    assert "MRZ-ELEMENT-LIZING" in issue.title
    assert issue.payload["row_title"] == "Элемент Лизинг №1"


def test_transliteration_and_issue_code() -> None:
    assert transliterate("Элемент Лизинг") == "element lizing"
    assert transliterate("Спитзмар") == "spitzmar"
    assert (
        issue_code(
            "https://mrz.ru/upload/cfa/%D0%AD%D0%BB%D0%B5%D0%BC%D0%B5%D0%BD%D1%82_"
            "%D0%9B%D0%B8%D0%B7%D0%B8%D0%BD%D0%B3.zip"
        )
        == "MRZ-ELEMENT-LIZING"
    )
    # Адрес без осмысленного имени — стабильный хэш вместо пустого кода.
    assert issue_code("https://mrz.ru/upload/cfa/123.zip").startswith("MRZ-")


def test_cfa_document_ignores_non_cfa_paths() -> None:
    rows = extract_table_rows(_page(), MRZ_DISCLOSURE_URL)
    pairs = [(link, cfa_document(link)) for row in rows for link in row.links]

    service = [kind for link, kind in pairs if "upload/files" in link.url]
    assert service and all(kind is None for kind in service)
    archives = [kind for link, kind in pairs if link.url.endswith(".zip")]
    assert archives == ["zip", "zip"]


def test_mrz_issue_requires_extraction(connector: MrzConnector) -> None:
    issue = connector.parse_catalog(_page())[0]

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
    assert normalized.cashflows == ()
    assert normalized.coupon_type is None
    assert normalized.maturity_date is None


def test_group_documents_prefers_direct_pdf() -> None:
    page = """
    <table><tbody><tr>
      <td>Тестовый выпуск</td>
      <td>ООО «Тест»</td>
      <td>
        <a href="/upload/cfa/test.zip">Скачать</a>
        <a href="/upload/cfa/test.pdf">Скачать</a>
      </td>
      <td>01.12.2026г.</td>
      <td>В обороте</td>
    </tr></tbody></table>
    """

    documents = group_documents(page, MRZ_DISCLOSURE_URL)

    assert len(documents) == 1
    assert documents[0].kind == "pdf"
    assert documents[0].code == "MRZ-TEST"
