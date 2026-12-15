"""Тесты коннектора ОИС «Спутник ЦФА» (этап 7.3).

Живой API на 15.12.2026 отдаёт пустой реестр (`data: [], totalCount: 0`) —
коннектор обязан чисто завершаться с 0 выпусков и быть готовым подхватить
первые размещения. Непустой ответ проверяется на синтетическом payload.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import cast

import pytest

from domain.types import CouponType
from ingestion.http import MarketHttpClient
from ingestion.ois.base import OisParseError
from ingestion.ois.sputnik import (
    SPUTNIK_LIST_URL,
    SputnikConnector,
    list_request_body,
    parse_financial_assets,
)


def test_empty_registry_returns_zero_issues() -> None:
    issues = parse_financial_assets({"data": [], "totalCount": 0})
    assert issues == ()


def test_missing_data_array_raises_parse_error() -> None:
    with pytest.raises(OisParseError):
        parse_financial_assets({"items": [], "totalCount": 0})
    with pytest.raises(OisParseError):
        parse_financial_assets({"data": "nope"})


def test_non_empty_payload_is_mapped_tolerantly() -> None:
    payload = {
        "totalCount": 1,
        "data": [
            {
                "ticker": "SPK-01-2027",
                "issuer": {"name": "ООО «Тестовый эмитент»"},
                "nominal": "1000",
                "issueVolume": "5000000",
                "couponRate": "18,5",
                "startPlacementDate": "2026-12-20",
                "maturityDate": "2027-06-20",
                "paymentDates": ["2027-06-20"],
                "statusName": "Размещен",
                "documents": [{"fileUrl": "https://ui.sputnik-cfa.ru/files/decision.pdf"}],
            }
        ],
    }

    issues = parse_financial_assets(payload)

    assert len(issues) == 1
    issue = issues[0]
    assert issue.ois_name == "Спутник ЦФА"
    assert issue.external_id == "SPK-01-2027"
    assert issue.issuer_name == "ООО «Тестовый эмитент»"
    assert issue.nominal == Decimal("1000")
    assert issue.issue_volume == Decimal("5000000")
    assert issue.coupon_type is CouponType.FIXED
    assert issue.coupon_rate == Decimal("18.5")
    assert issue.placement_date == date(2026, 12, 20)
    assert issue.maturity_date == date(2027, 6, 20)
    assert issue.payment_dates == (date(2027, 6, 20),)
    assert issue.status == "released"
    assert issue.pdf_url == "https://ui.sputnik-cfa.ru/files/decision.pdf"


def test_floater_spread_maps_to_floater_type() -> None:
    payload = {
        "data": [
            {
                "id": "42",
                "issuerName": "ПАО «Банк»",
                "floaterSpread": "2,5",
                "price": "1000",
            }
        ],
        "totalCount": 1,
    }
    issues = parse_financial_assets(payload)
    assert issues[0].coupon_type is CouponType.FLOATER
    assert issues[0].floater_spread == Decimal("2.5")
    assert issues[0].external_id == "42"


def test_request_body_matches_ui_contract() -> None:
    body = list_request_body(page=2, size=20)
    assert body["page"] == 2
    assert body["size"] == 20
    assert body["sort"] == [{"direction": 2, "fieldName": "issueRequestApproveDate"}]
    assert body["qualifiedInvestorsOnly"] is False
    assert body["states"] == []


class _FakeClient:
    def __init__(self, responses: list[dict[str, object]]) -> None:
        self._responses = responses
        self.bodies: list[dict[str, object]] = []

    async def post_text(
        self,
        url: str,
        *,
        content: str,
        headers: dict[str, str] | None = None,
    ) -> str:
        _ = headers
        assert url == SPUTNIK_LIST_URL
        self.bodies.append(json.loads(content))
        response = self._responses[min(len(self.bodies) - 1, len(self._responses) - 1)]
        return json.dumps(response, ensure_ascii=False)


async def test_fetch_catalog_empty_registry_is_clean() -> None:
    fake = _FakeClient([{"data": [], "totalCount": 0}])
    connector = SputnikConnector(
        client=cast(MarketHttpClient, fake),
        request_pause_seconds=0,
    )

    catalog = await connector.fetch_catalog(limit=15)

    assert catalog.issues == ()
    assert catalog.payload["issues_total"] == 0
    assert catalog.payload["total_count"] == 0
    assert len(fake.bodies) == 1
    assert fake.bodies[0]["page"] == 1


async def test_fetch_catalog_non_empty_and_schema_error() -> None:
    item = {"ticker": "SPK-1", "issuerName": "ООО «Тест»", "nominal": "1000"}
    fake = _FakeClient([{"data": [item], "totalCount": 1}])
    connector = SputnikConnector(
        client=cast(MarketHttpClient, fake),
        request_pause_seconds=0,
    )

    catalog = await connector.fetch_catalog(limit=0)
    assert len(catalog.issues) == 1
    assert catalog.issues[0].external_id == "SPK-1"

    broken = _FakeClient([{"items": []}])
    connector_broken = SputnikConnector(
        client=cast(MarketHttpClient, broken),
        request_pause_seconds=0,
    )
    with pytest.raises(OisParseError):
        await connector_broken.fetch_catalog(limit=15)
