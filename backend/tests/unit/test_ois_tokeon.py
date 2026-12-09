"""Тесты коннектора ОИС «Токеон»: разбор каталога, ставок и PDF-ссылки.

Фикстуры (`tokeon_dfa_list.json`, `tokeon_dfa_detail.json`) — реальные ответы
публичного API площадки, урезанные до нескольких выпусков.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from domain.types import CouponType, ExtractionStatus
from ingestion.http import MarketHttpClient
from ingestion.ois.normalizer import normalize_raw_issue
from ingestion.ois.tokeon import (
    TokeonConnector,
    parse_profit_percent,
    parse_schedule_dates,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ASSUMED_KEY_RATE = Decimal("16.50")


def _json_fixture(name: str) -> object:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def connector() -> TokeonConnector:
    """Коннектор без HTTP-клиента: тестируются только чистые парсеры."""
    return TokeonConnector(client=cast(MarketHttpClient, None))


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("23%", (CouponType.FIXED, Decimal("23"), None)),
        ("16.5%", (CouponType.FIXED, Decimal("16.5"), None)),
        ("КС+3.5%", (CouponType.FLOATER, None, Decimal("3.5"))),
        ("КС-0.7%", (CouponType.FLOATER, None, Decimal("-0.7"))),
        ("ключевая ставка + 2%", (CouponType.FLOATER, None, Decimal("2"))),
        (1600, (CouponType.FIXED, Decimal("16"), None)),
        (None, (None, None, None)),
        ("без ставки", (None, None, None)),
    ],
)
def test_parse_profit_percent(
    value: object,
    expected: tuple[CouponType | None, Decimal | None, Decimal | None],
) -> None:
    assert parse_profit_percent(value) == expected


def test_parse_schedule_dates_sorts_and_deduplicates() -> None:
    dates = parse_schedule_dates(
        [
            "2027-02-11T13:15:00+03:00",
            "2027-01-11T13:15:00+03:00",
            "2027-02-11T13:15:00+03:00",
            "мусор",
        ]
    )

    assert dates == (date(2027, 1, 11), date(2027, 2, 11))


def test_parse_catalog_filters_non_debt_and_inactive(connector: TokeonConnector) -> None:
    issues = connector.parse_catalog(_json_fixture("tokeon_dfa_list.json"))

    assert issues, "каталог должен содержать отобранные выпуски"
    assert all(issue.status == "issued" for issue in issues)
    assert all(str(issue.payload.get("kind")) != "gcp" for issue in issues)


def test_parse_catalog_benchmark_floater_fields(connector: TokeonConnector) -> None:
    issues = connector.parse_catalog(_json_fixture("tokeon_dfa_list.json"))
    abross = next(issue for issue in issues if issue.external_id == "ABROSS1")

    assert abross.coupon_type is CouponType.FLOATER
    assert abross.floater_spread == Decimal("-0.7")
    assert abross.coupon_rate is None
    assert abross.nominal == Decimal("100000")
    assert abross.placement_price_percent == Decimal("100")
    assert abross.placement_date == date(2026, 12, 9)
    assert abross.maturity_date == date(2027, 3, 11)
    assert len(abross.payment_dates) == 3
    assert abross.is_qualified_only is True
    assert abross.source_url == "https://tokeon.ru/vypuski/dfa/ABROSS1"
    # ИНН в публичном каталоге нет — фейковые значения запрещены.
    assert abross.issuer_inn is None
    assert abross.issuer_name


def test_parse_detail_builds_pdf_url(connector: TokeonConnector) -> None:
    issues = connector.parse_catalog(_json_fixture("tokeon_dfa_list.json"))
    issue = next(item for item in issues if item.external_id == "ABROSS1")
    detail = _json_fixture("tokeon_dfa_detail.json")

    enriched = connector.parse_detail(detail, issue=issue)

    assert enriched.pdf_url is not None
    assert enriched.pdf_url.startswith("https://userapi.tokeon.ru/files/shared/")
    assert enriched.pdf_url.endswith(".pdf")


def test_normalize_tokeon_floater_is_complete(connector: TokeonConnector) -> None:
    issues = connector.parse_catalog(_json_fixture("tokeon_dfa_list.json"))
    issue = next(item for item in issues if item.external_id == "ABROSS1")

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.COMPLETE
    assert normalized.missing_fields == ()
    assert normalized.is_complete is True
    assert normalized.assumed_key_rate == ASSUMED_KEY_RATE
    # 3 купона по календарю + погашение в последнюю дату.
    assert len(normalized.cashflows) == 4
    assert normalized.cashflows[-1].amount == Decimal("100000.00")


def test_normalize_tokeon_fixed_issue_complete(connector: TokeonConnector) -> None:
    issues = connector.parse_catalog(_json_fixture("tokeon_dfa_list.json"))
    fixed = next(issue for issue in issues if issue.coupon_type is CouponType.FIXED)

    normalized = normalize_raw_issue(fixed, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.COMPLETE
    assert normalized.coupon_rate is not None
    assert normalized.coupon_rate > 0
    assert len(normalized.cashflows) == len(fixed.payment_dates) + 1
