"""Тесты коннектора ОИС «СПБ Биржа»: группировка решений и выбор документа.

Фикстура `spbexchange_ois_page.html` — реальная страница `ois.spbexchange.ru`
(2.7 МБ), урезанная до ссылок, которые нужны разбору: три решения в `.zip`,
одно прямое `.pdf`, отсоединённая подпись `.sign` того же решения, `.7z`
(распаковка не поддерживается) и служебные документы без кода решения.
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
from ingestion.ois.spbexchange import (
    SPB_OIS_SITE,
    SpbExchangeConnector,
    decision_code,
    group_decision_documents,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ASSUMED_KEY_RATE = Decimal("16.50")


@pytest.fixture
def connector() -> SpbExchangeConnector:
    """Коннектор без HTTP-клиента: тестируются только чистые парсеры."""
    return SpbExchangeConnector(client=cast(MarketHttpClient, None))


def _page() -> str:
    return (FIXTURES / "spbexchange_ois_page.html").read_text(encoding="utf-8")


def test_parse_catalog_groups_links_by_decision_code(connector: SpbExchangeConnector) -> None:
    issues = connector.parse_catalog(_page())

    assert [issue.external_id for issue in issues] == [
        "SPD100000153",  # 05.06.2026 — свежее решение
        "SPD100000128",
        "SPD100000120",
        "SPH100000002",  # 19.08.2024 — единственное прямое PDF
    ]
    first = issues[0]
    assert first.ois_name == "СПБ Биржа"
    assert first.source_url == SPB_OIS_SITE
    assert first.pdf_url is not None
    assert unquote(first.pdf_url).endswith("SPD100000153.zip")
    # Числа и ИНН на странице не публикуются — не выдумываем.
    assert first.nominal is None
    assert first.issuer_inn is None
    assert first.coupon_type is None
    assert first.placement_date is not None
    assert first.placement_date.isoformat() == "2026-06-05"
    assert first.payload["document_kind"] == "zip"


def test_parse_catalog_uses_direct_pdf_and_skips_7z_and_docx(
    connector: SpbExchangeConnector,
) -> None:
    issues = connector.parse_catalog(_page())
    by_id = {issue.external_id: issue for issue in issues}

    direct_pdf = by_id["SPH100000002"]
    assert direct_pdf.payload["document_kind"] == "pdf"
    assert unquote(direct_pdf.pdf_url or "").endswith("SPH100000002_от_19_08_2024.pdf")
    # Распаковать .7z мы не умеем: решения по SPD100000149 в каталоге нет.
    assert "SPD100000149" not in by_id
    assert not any(".docx" in (issue.pdf_url or "") for issue in issues)
    assert not any(".sign" in (issue.pdf_url or "") for issue in issues)


def test_limit_keeps_freshest_decisions(connector: SpbExchangeConnector) -> None:
    issues = connector.parse_catalog(_page())

    assert [issue.external_id for issue in issues[:2]] == ["SPD100000153", "SPD100000128"]


def test_decision_code_comes_from_url_or_text() -> None:
    assert decision_code("/static/Решение о выпуске ... SPD100000120.zip") == "SPD100000120"
    assert decision_code("/static/no-code.pdf", "Решение о выпуске №SPH100000002") == "SPH100000002"
    assert decision_code("/static/правила.pdf", "Правила системы") is None


def test_secondary_document_loses_to_main_archive() -> None:
    page = """
    <html><body>
      <a href="/d/Изменения в решение SPD100000150.pdf">Изменения в решение SPD100000150</a>
      <a href="/d/Решение о выпуске SPD100000150.zip">Решение о выпуске 01.04.2026 SPD100000150</a>
    </body></html>
    """

    documents = group_decision_documents(page, SPB_OIS_SITE)

    assert len(documents) == 1
    assert documents[0].kind == "zip"
    assert documents[0].file_name.endswith("SPD100000150.zip")


def test_spb_issue_requires_extraction(connector: SpbExchangeConnector) -> None:
    issue = connector.parse_catalog(_page())[0]

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
    assert normalized.cashflows == ()
    assert normalized.coupon_type is None
    assert normalized.maturity_date is None


def test_docx_decision_is_included_while_onboarding_docx_is_ignored() -> None:
    page = """
    <html><body>
      <a href="/static/Onboarding/anketa.docx">Перечень документов</a>
      <a href="/static/decisions/SPD100000999.docx">Решение о выпуске от 28.08.2026 SPD100000999</a>
      <a href="/static/decisions/SPD100000998.docx">Решение о выпуске от 27.08.2026 SPD100000998</a>
      <a href="/static/decisions/SPD100000998.pdf">Решение о выпуске от 27.08.2026 SPD100000998</a>
    </body></html>
    """

    documents = group_decision_documents(page, SPB_OIS_SITE)
    by_code = {doc.code: doc for doc in documents}

    assert set(by_code) == {"SPD100000999", "SPD100000998"}
    assert by_code["SPD100000999"].kind == "docx"
    assert by_code["SPD100000999"].file_name == "SPD100000999.docx"
    # Если есть и PDF, и DOCX одного выпуска — PDF побеждает.
    assert by_code["SPD100000998"].kind == "pdf"
