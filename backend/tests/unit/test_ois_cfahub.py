"""Тесты коннектора ОИС «ЦФА Хаб»: каталог эмиссий и статус needs_extraction.

Фикстура `cfahub_emission.json` — реальный ответ `https://cfahub.ru/api/Emission`,
урезанный до трёх эмиссий.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from domain.types import ExtractionStatus
from ingestion.http import MarketHttpClient
from ingestion.ois.cfahub import (
    CfahubConnector,
    emission_external_id,
    parse_caption_date,
)
from ingestion.ois.normalizer import (
    MISSING_COUPON,
    MISSING_DATES,
    MISSING_NOMINAL,
    normalize_raw_issue,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.fixture
def connector() -> CfahubConnector:
    """Коннектор без HTTP-клиента: тестируются только чистые парсеры."""
    return CfahubConnector(client=cast(MarketHttpClient, None))


def _fixture() -> object:
    return json.loads((FIXTURES / "cfahub_emission.json").read_text(encoding="utf-8"))


def test_parse_caption_date() -> None:
    assert parse_caption_date("Решение № 38 от 01.12.2026") == date(2026, 12, 1)
    assert parse_caption_date("Решение № 4 от 31.02.2026") is None
    assert parse_caption_date(None) is None


def test_emission_external_id_from_pdf_url() -> None:
    url = "https://img.cfahub.ru/files/emission/99641/IssueDecision_AFKS_38.pdf"

    assert emission_external_id(url) == "99641/IssueDecision_AFKS_38"
    assert emission_external_id("") is None


def test_parse_catalog_uses_pdf_links_and_issuer(connector: CfahubConnector) -> None:
    issues = connector.parse_catalog(_fixture())

    assert len(issues) == 2  # закрытая эмиссия отфильтрована
    first = issues[0]
    assert first.ois_name == "ЦФА Хаб"
    assert first.external_id.startswith("99")
    assert first.pdf_url is not None
    assert first.pdf_url.endswith(".pdf")
    assert first.issuer_name
    assert first.issuer_inn is None
    assert first.status == "active"
    assert first.nominal is None
    assert first.coupon_type is None


def test_normalize_cfahub_requires_extraction(connector: CfahubConnector) -> None:
    issue = connector.parse_catalog(_fixture())[0]

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=Decimal("16.50"))

    assert normalized.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
    assert normalized.cashflows == ()
    assert MISSING_NOMINAL in normalized.missing_fields
    assert MISSING_DATES in normalized.missing_fields
    assert MISSING_COUPON in normalized.missing_fields
    # Цена размещения обязательна в схеме: без данных считаем размещение по номиналу.
    assert normalized.placement_price_percent == Decimal("100")
