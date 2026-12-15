"""Тесты коннектора ОИС «РО «СТАТУС»» (этап 7.2).

Фикстуры повторяют публичный JSON витрины `dfa.rostatus.ru`: оффер с
просроченным статусом ``3`` (сбор заявок прошёл весной 2026, погашение ещё
впереди), просроченный ``2``, активный ``3`` и запланированный ``2``.
Главная проверка — просроченные статусы ``2``/``3`` **не** становятся ``open``.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from domain.types import CouponType, ExtractionStatus
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.ois.base import OisParseError
from ingestion.ois.normalizer import normalize_raw_issue
from ingestion.ois.rostatus import (
    ROSTATUS_LAYOUT_URL,
    ROSTATUS_PUBLIC_OFFERS_URL,
    RostatusConnector,
    map_offer_status,
    parse_public_offers,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
ASSUMED_KEY_RATE = Decimal("16.50")


def _load(name: str) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((FIXTURES / name).read_text(encoding="utf-8")))


def _labels() -> dict[str, str]:
    layout = _load("rostatus_layout.json")
    return dict(layout["statuses"])


def _issues() -> dict[str, Any]:
    issues = parse_public_offers(
        _load("rostatus_public_offers.json"),
        now=NOW,
        layout_labels=_labels(),
    )
    return {issue.external_id: issue for issue in issues}


def test_expired_status_2_and_3_never_become_open() -> None:
    issues = _issues()

    expired_spring = issues["OEH-2-MC-032027-0005"]
    expired_autumn = issues["OLD-2-MC-092026-0001"]
    active = issues["ACTIVE-3-MC-122026-0001"]
    planned = issues["PLANNED-2-MC-012027-0001"]

    assert expired_spring.status == "released"
    assert expired_autumn.status == "released"
    assert expired_spring.status != "open"
    assert expired_autumn.status != "open"
    assert active.status == "open"
    assert planned.status == "created"


def test_map_offer_status_burned_and_future() -> None:
    stale_end = datetime(2026, 3, 30, 13, 0, tzinfo=UTC)
    past_maturity = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)

    assert (
        map_offer_status(
            status_code="3",
            status_label="Сбор заявок",
            start_of_collection=datetime(2026, 3, 16, 9, 0, tzinfo=UTC),
            end_of_collection=stale_end,
            maturity=past_maturity,
            now=NOW,
        )
        == "burned"
    )
    assert (
        map_offer_status(
            status_code="2",
            status_label="Ожидание размещения",
            start_of_collection=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
            end_of_collection=datetime(2026, 12, 25, 9, 0, tzinfo=UTC),
            maturity=datetime(2027, 12, 25, 9, 0, tzinfo=UTC),
            now=NOW,
        )
        == "created"
    )


def test_offer_fields_mapped_from_public_json() -> None:
    issue = _issues()["OEH-2-MC-032027-0005"]

    assert issue.ois_name == "СТАТУС"
    assert 'ООО "ЭНЕРГОТЕХ"' in issue.title
    assert "OEH-2-MC-032027-0005" in issue.title
    assert issue.issuer_name == 'ООО "ЭНЕРГОТЕХ"'
    assert issue.issuer_inn == "7701234560"
    assert issue.nominal == Decimal("1000.00")
    assert issue.issue_volume == Decimal("50000000.00")
    assert issue.coupon_type is CouponType.FIXED
    assert issue.coupon_rate == Decimal("25.00")
    assert issue.placement_date == date(2026, 3, 16)
    assert issue.maturity_date == date(2027, 3, 30)
    assert issue.subscription_end_date == datetime(2026, 3, 30, 13, 0, tzinfo=UTC)
    assert issue.payment_dates[-1] == date(2027, 3, 30)
    assert issue.is_qualified_only is True
    assert issue.pdf_url is not None and issue.pdf_url.endswith("decision.pdf")


def test_normalize_rostatus_issue_is_complete() -> None:
    issue = _issues()["ACTIVE-3-MC-122026-0001"]

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.COMPLETE
    assert normalized.coupon_type is CouponType.FIXED
    assert normalized.coupon_rate == Decimal("20.00")
    assert normalized.cashflows[-1].payment_date == date(2027, 12, 20)


def test_parse_public_offers_requires_offers_array() -> None:
    with pytest.raises(OisParseError):
        parse_public_offers({"total": 0}, now=NOW)


class _FakeClient:
    """Заглушка HTTP-клиента для `_get_json` (возвращает JSON или ошибку)."""

    def __init__(self, responses: dict[str, Any]) -> None:
        self._responses = responses
        self.urls: list[str] = []

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        _ = (params, headers)
        self.urls.append(url)
        value = self._responses[url]
        if isinstance(value, Exception):
            raise value
        return json.dumps(value, ensure_ascii=False)


async def test_fetch_catalog_uses_layout_and_respects_limit() -> None:
    fake = _FakeClient(
        {
            ROSTATUS_PUBLIC_OFFERS_URL: _load("rostatus_public_offers.json"),
            ROSTATUS_LAYOUT_URL: _load("rostatus_layout.json"),
        }
    )
    connector = RostatusConnector(
        client=cast(MarketHttpClient, fake),
        request_pause_seconds=0,
        now=NOW,
    )

    catalog = await connector.fetch_catalog(limit=2)

    assert fake.urls == [ROSTATUS_PUBLIC_OFFERS_URL, ROSTATUS_LAYOUT_URL]
    assert len(catalog.issues) == 2
    assert catalog.payload["issues_total"] == 4
    assert catalog.payload["offers_total"] == 4
    assert catalog.payload["status_labels"]["3"] == "Сбор заявок"
    assert all(
        issue.status != "open" or issue.external_id == "ACTIVE-3-MC-122026-0001"
        for issue in catalog.issues
    )


async def test_fetch_catalog_survives_layout_failure() -> None:
    fake = _FakeClient(
        {
            ROSTATUS_PUBLIC_OFFERS_URL: _load("rostatus_public_offers.json"),
            ROSTATUS_LAYOUT_URL: MarketHttpError("HTTP 503"),
        }
    )
    connector = RostatusConnector(
        client=cast(MarketHttpClient, fake),
        request_pause_seconds=0,
        now=NOW,
    )

    catalog = await connector.fetch_catalog(limit=0)

    assert len(catalog.issues) == 4
    issues = {issue.external_id: issue for issue in catalog.issues}
    assert issues["OEH-2-MC-032027-0005"].status != "open"
