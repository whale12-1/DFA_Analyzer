"""Тесты коннектора ОИС «ВТБ Капитал Трейдинг»: PDF, `.zip` и пропуск `.rar`.

Фикстура `vtbcapital_dfa_page.html` — реальная страница раскрытия
`vtbcapital.ru/about/information-disclosure/dfa/` (150 КБ, 69 ссылок), урезанная
до нужных разбору ссылок: два прямых PDF решения, один `.zip`, два решения в
`.rar` (распаковка не поддерживается), «Правила ИС» и подписи `.sig`.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast
from urllib.parse import unquote

import pytest

from domain.types import ExtractionStatus
from ingestion.http import MarketHttpClient
from ingestion.ois.normalizer import normalize_raw_issue
from ingestion.ois.vtbcapital import (
    VTBCAPITAL_DFA_URL,
    VtbCapitalConnector,
    clean_caption,
    group_documents,
    issue_code,
    unsupported_documents,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ASSUMED_KEY_RATE = Decimal("16.50")


@pytest.fixture
def connector() -> VtbCapitalConnector:
    """Коннектор без HTTP-клиента: тестируются только чистые парсеры."""
    return VtbCapitalConnector(client=cast(MarketHttpClient, None))


def _page() -> str:
    return (FIXTURES / "vtbcapital_dfa_page.html").read_text(encoding="utf-8")


def test_parse_catalog_keeps_pdf_zip_and_rar_decisions(connector: VtbCapitalConnector) -> None:
    issues = connector.parse_catalog(_page())

    assert [issue.external_id for issue in issues] == [
        "VTBF6",  # 07.12.2026 — .rar решения теперь поддерживаются
        "DP10",  # 24.09.2026 — .rar
        "VTB11",  # 19.05.2025 — единственный .zip решения
        "VTBFI9",  # прямые PDF
        "VTBFI8",
    ]
    by_id = {issue.external_id: issue for issue in issues}
    assert unquote(by_id["VTBF6"].pdf_url or "").endswith(".rar")
    assert by_id["VTBF6"].payload["document_kind"] == "rar"
    assert unquote(by_id["VTB11"].pdf_url or "").endswith(".zip")
    assert by_id["VTB11"].payload["document_kind"] == "zip"
    assert by_id["VTBFI9"].payload["document_kind"] == "pdf"
    assert by_id["VTBFI9"].ois_name == "ВТБ Капитал Трейдинг"
    assert by_id["VTBFI9"].source_url == VTBCAPITAL_DFA_URL
    assert by_id["VTBFI9"].placement_date is not None
    assert by_id["VTBFI9"].placement_date.isoformat() == "2025-04-24"
    # Числа и ИНН на странице раскрытия не публикуются — не выдумываем.
    assert by_id["VTBFI9"].nominal is None
    assert by_id["VTBFI9"].issuer_inn is None


def test_rar_decisions_are_no_longer_skipped(connector: VtbCapitalConnector) -> None:
    skipped = unsupported_documents(_page())
    issues = connector.parse_catalog(_page())

    assert skipped == ()
    assert {"VTBF6", "DP10"}.issubset({issue.external_id for issue in issues})


def test_rules_and_signatures_are_not_issues(connector: VtbCapitalConnector) -> None:
    issues = connector.parse_catalog(_page())
    haystack = " ".join(issue.pdf_url or "" for issue in issues).lower()

    assert "pravila-informatsionnoy" not in haystack
    assert ".sig" not in haystack


def test_title_has_no_size_tail(connector: VtbCapitalConnector) -> None:
    by_id = {issue.external_id: issue for issue in connector.parse_catalog(_page())}

    assert by_id["VTBFI9"].title == "Решение о выпуске ЦФА VTBFI9 от 24.04.2025 Банк ВТБ (ПАО)"
    assert "мб" not in by_id["VTBFI9"].title


def test_issue_code_comes_from_caption_or_file_name() -> None:
    assert issue_code("/u/Reshenie-o-vypuske-TSFA-VTBF6-ot-07.12.2026.rar") == "VTBF6"
    assert issue_code("/u/reshenie-o-vypuske-dp09.rar", "Решение о выпуске ЦФА DP10") == "DP10"
    assert issue_code("/u/2026_10_12-reshenie-o-vypuske-tsfa-vtbf2.rar") == "VTBF2"
    assert issue_code("/u/no-code-here.pdf") == "NO-CODE-HERE"


def test_clean_caption_drops_service_tail() -> None:
    caption = (
        "Решение о выпуске ЦФА VTBF6 от 07.12.2026 ООО ВТБ Факторинг 0.52 мб. rar 07.12.2026 11:18"
    )

    assert clean_caption(caption) == ("Решение о выпуске ЦФА VTBF6 от 07.12.2026 ООО ВТБ Факторинг")


def test_duplicate_code_prefers_pdf_over_archive_and_rar() -> None:
    page = """
    <html><body>
      <a href="/u/reshenie-o-vypuske-tsfa-dp11.rar">Решение о выпуске ЦФА DP11 от 01.02.2026</a>
      <a href="/u/reshenie-o-vypuske-tsfa-dp11.zip">Решение о выпуске ЦФА DP11 от 01.02.2026</a>
      <a href="/u/reshenie-o-vypuske-tsfa-dp11.pdf">Решение о выпуске ЦФА DP11 от 01.02.2026</a>
    </body></html>
    """

    documents = group_documents(page, VTBCAPITAL_DFA_URL)

    assert len(documents) == 1
    assert documents[0].kind == "pdf"
    assert documents[0].code == "DP11"


def test_vtbcapital_issue_requires_extraction(connector: VtbCapitalConnector) -> None:
    issue = connector.parse_catalog(_page())[0]

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
    assert normalized.cashflows == ()
    assert normalized.coupon_type is None
    assert normalized.maturity_date is None
