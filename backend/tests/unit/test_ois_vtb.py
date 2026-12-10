"""Тесты коннектора ОИС «ВТБ»: `.zip`-решения, код выпуска и дата решения.

Фикстура `vtb_disclosure_page.html` — реальная страница
`www.vtb.ru/ir/disclosure/dfa/` (161 КБ), урезанная до ссылок на документы:
16 архивов решений (`…vtb18.zip`, `…vtbfi9.zip`), служебный PDF о персональных
данных и дублирующийся текст ссылок (название выводится дважды перед датой).
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from domain.types import ExtractionStatus
from ingestion.html import ExtractedLink
from ingestion.http import MarketHttpClient
from ingestion.ois.normalizer import normalize_raw_issue
from ingestion.ois.vtb import (
    VTB_DISCLOSURE_URL,
    VtbConnector,
    collapse_duplicate_text,
    group_documents,
    is_decision_link,
    issue_code,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ASSUMED_KEY_RATE = Decimal("16.50")


@pytest.fixture
def connector() -> VtbConnector:
    """Коннектор без HTTP-клиента: тестируются только чистые парсеры."""
    return VtbConnector(client=cast(MarketHttpClient, None))


def _page() -> str:
    return (FIXTURES / "vtb_disclosure_page.html").read_text(encoding="utf-8")


def test_parse_catalog_finds_all_archive_decisions(connector: VtbConnector) -> None:
    issues = connector.parse_catalog(_page())

    assert len(issues) == 16
    assert [issue.external_id for issue in issues[:3]] == ["VTB18", "VTB17", "VTB16"]
    assert "VTBFI9" in {issue.external_id for issue in issues}
    first = issues[0]
    assert first.ois_name == "ВТБ"
    assert first.source_url == VTB_DISCLOSURE_URL
    assert first.pdf_url is not None
    assert first.pdf_url.endswith("reshenie_o_vypuske_cfa_banka_vtb_pao_vtb18.zip")
    assert first.payload["document_kind"] == "zip"
    # Номинал, ставка, ИНН и даты погашения на странице не публикуются.
    assert first.nominal is None
    assert first.coupon_type is None
    assert first.issuer_inn is None
    assert first.placement_date is not None
    assert first.placement_date.isoformat() == "2026-04-17"


def test_parse_catalog_collapses_duplicated_link_text(connector: VtbConnector) -> None:
    first = connector.parse_catalog(_page())[0]

    assert first.title == "Решение о выпуске ЦФА Банка ВТБ (ПАО) VTB18 (17.04.2026)"
    assert first.title.count("Решение о выпуске") == 1


def test_parse_catalog_ignores_service_documents(connector: VtbConnector) -> None:
    issues = connector.parse_catalog(_page())

    assert not any("Polozhenie" in (issue.pdf_url or "") for issue in issues)
    assert not any(issue.pdf_url and issue.pdf_url.endswith(".pdf") for issue in issues)


def test_limit_keeps_freshest_decisions(connector: VtbConnector) -> None:
    issues = connector.parse_catalog(_page())

    assert [issue.external_id for issue in issues[:2]] == ["VTB18", "VTB17"]


@pytest.mark.parametrize(
    ("file_name", "expected"),
    [
        ("reshenie_o_vypuske_cfa_banka_vtb_pao_vtb18.zip", "VTB18"),
        ("reshenie_o_vypuske_cfa_banka_vtb_pao_vtbfi9.zip", "VTBFI9"),
        ("reshenie_o_vypuske_vtbfi7.zip", "VTBFI7"),
        ("Reshenie_o_vypuske_CFA_VTBFI3.zip", "VTBFI3"),
        ("document.pdf", "DOCUMENT"),
    ],
)
def test_issue_code_from_file_name(file_name: str, expected: str) -> None:
    assert issue_code(file_name) == expected


def test_collapse_duplicate_text_keeps_single_title() -> None:
    doubled = (
        "Решение о выпуске ЦФА Банка ВТБ (ПАО) VTB18 "
        "Решение о выпуске ЦФА Банка ВТБ (ПАО) VTB18 (17.04.2026)"
    )

    assert collapse_duplicate_text(doubled) == (
        "Решение о выпуске ЦФА Банка ВТБ (ПАО) VTB18 (17.04.2026)"
    )
    assert collapse_duplicate_text("Одно название") == "Одно название"


def test_is_decision_link_filters_positions() -> None:
    decision = ExtractedLink(
        url="https://www.vtb.ru/a/reshenie_o_vypuske_cfa_banka_vtb_pao_vtb18.zip",
        text="Решение о выпуске ЦФА Банка ВТБ (ПАО) VTB18",
        is_pdf=False,
        is_archive=True,
    )
    position = ExtractedLink(
        url="https://www.vtb.ru/a/Polozhenie_ob_obrabotke.pdf",
        text="Положение об организации обработки персональных данных",
        is_pdf=True,
        is_archive=False,
    )

    assert is_decision_link(decision) is True
    assert is_decision_link(position) is False


def test_vtb_duplicate_code_keeps_single_issue() -> None:
    page = """
    <html><body>
      <a href="/d/reshenie_o_vypuske_vtb05.zip">Решение о выпуске ЦФА Банка ВТБ (ПАО) VTB05</a>
      <a href="/d/reshenie_o_vypuske_vtb05.pdf">Решение о выпуске ЦФА ВТБ VTB05 (10.01.2025)</a>
    </body></html>
    """

    documents = group_documents(page, VTB_DISCLOSURE_URL)

    assert len(documents) == 1
    assert documents[0].code == "VTB05"
    # Прямой PDF предпочтительнее архива.
    assert documents[0].kind == "pdf"


def test_vtb_issue_requires_extraction(connector: VtbConnector) -> None:
    issue = connector.parse_catalog(_page())[0]

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
    assert normalized.cashflows == ()
    assert normalized.coupon_type is None
    assert normalized.maturity_date is None
