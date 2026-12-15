"""Юнит-тесты источника Cbonds для радара `/upcoming` (этап 7.2).

Фикстура `cbonds_cfa_assets.json` — реальный ответ
`GET https://cbonds.ru/api/get-cfa-assets/` (17 записей: 11 «Размещается» +
6 «В обращении»). Проверяются маппинг полей в `ParsedAnnouncement`, стадии,
лимит и честная обработка ошибок сети/TLS/формата.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from domain.types import AnnouncementCouponKind, AnnouncementSourceKind, AnnouncementStage
from ingestion.announcements.cbonds import (
    CBONDS_DFA_PAGE_URL,
    CBONDS_SOURCE_NAME,
    fetch_cbonds,
    parse_cbonds_assets,
    source_name,
)
from ingestion.announcements.models import AnnouncementSourceError
from ingestion.http import MarketHttpClient, MarketHttpError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)


def _payload() -> dict[str, object]:
    return cast(
        dict[str, object],
        json.loads((FIXTURES / "cbonds_cfa_assets.json").read_text(encoding="utf-8")),
    )


def test_source_name_is_web_cbonds() -> None:
    assert source_name() == "web:cbonds"
    assert CBONDS_SOURCE_NAME == "web:cbonds"


def test_parse_cbonds_assets_maps_structured_fields() -> None:
    posts = parse_cbonds_assets(_payload(), now=NOW)

    assert len(posts) == 17
    first = posts[0]
    assert first.source_kind is AnnouncementSourceKind.WEB
    assert first.source_name == "web:cbonds"
    assert first.external_id == "2935621"
    assert first.source_url == CBONDS_DFA_PAGE_URL
    parsed = first.parsed
    assert parsed is not None
    assert parsed.title == "ВБ Инвест, 16% 22mar2027, RUB (ЦФА, 48)"
    assert parsed.issuer_name_raw == "ВБ Инвест"
    assert parsed.ois_slug == "cfahub"
    assert parsed.coupon_kind is AnnouncementCouponKind.FIXED
    assert parsed.expected_rate_pct == Decimal("16")
    assert parsed.rate_text == "16% годовых"
    assert parsed.volume_rub == Decimal("100000000.00")
    # 21.12.2026 23:59 МСК = 20:59 UTC.
    assert parsed.book_start_at is None
    assert parsed.book_end_at == datetime(2026, 12, 21, 20, 59, tzinfo=UTC)
    assert parsed.maturity_date == date(2027, 3, 22)
    assert parsed.stage is AnnouncementStage.OPEN_BOOK


def test_parse_cbonds_assets_stages_and_missing_rate() -> None:
    posts = {post.external_id: post for post in parse_cbonds_assets(_payload(), now=NOW)}

    placed = posts["2935599"]
    assert placed.parsed is not None
    assert placed.parsed.stage is AnnouncementStage.EXPIRED
    assert placed.parsed.ois_slug == "atomyze"

    no_rate = posts["2935611"]
    assert no_rate.parsed is not None
    assert no_rate.parsed.issuer_name_raw == "Холдинг Аква"
    assert no_rate.parsed.coupon_kind is AnnouncementCouponKind.UNKNOWN
    assert no_rate.parsed.expected_rate_pct is None
    assert no_rate.parsed.stage is AnnouncementStage.EXPIRED

    termoland = next(
        post
        for post in parse_cbonds_assets(_payload(), now=NOW)
        if post.parsed is not None and post.parsed.expected_rate_pct == Decimal("14.75")
    )
    assert termoland.parsed is not None
    assert termoland.parsed.issuer_name_raw == "Т-Проекты"
    assert termoland.parsed.ois_slug == "atomyze"
    assert termoland.parsed.stage is AnnouncementStage.OPEN_BOOK


def test_parse_cbonds_assets_respects_limit() -> None:
    posts = parse_cbonds_assets(_payload(), now=NOW, limit=5)

    assert len(posts) == 5


def test_parse_cbonds_assets_rejects_broken_payload() -> None:
    with pytest.raises(AnnouncementSourceError) as error:
        parse_cbonds_assets({"heading": []}, now=NOW)
    assert error.value.status == "parse_error"
    with pytest.raises(AnnouncementSourceError):
        parse_cbonds_assets([], now=NOW)


@dataclass(frozen=True)
class _FakeResponse:
    status_code: int
    text: str
    headers: Mapping[str, str]


class _FakeClient:
    def __init__(self, response: _FakeResponse | Exception) -> None:
        self._response = response
        self.urls: list[str] = []

    async def get_response(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        raise_for_status: bool = True,
    ) -> _FakeResponse:
        _ = (params, headers, raise_for_status)
        self.urls.append(url)
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _client(response: _FakeResponse | Exception) -> MarketHttpClient:
    return cast(MarketHttpClient, _FakeClient(response))


async def test_fetch_cbonds_returns_posts() -> None:
    client = _client(_FakeResponse(200, json.dumps(_payload(), ensure_ascii=False), {}))

    posts = await fetch_cbonds(client, limit=3, now=NOW)

    assert len(posts) == 3


async def test_fetch_cbonds_reports_http_error() -> None:
    client = _client(_FakeResponse(500, "Internal Server Error", {}))

    with pytest.raises(AnnouncementSourceError) as error:
        await fetch_cbonds(client, limit=10, now=NOW)

    assert error.value.status == "http_error"
    assert error.value.code == 500


async def test_fetch_cbonds_reports_network_and_tls_errors() -> None:
    client = _client(MarketHttpError("CERTIFICATE_VERIFY_FAILED"))

    with pytest.raises(AnnouncementSourceError) as error:
        await fetch_cbonds(client, limit=10, now=NOW)

    assert error.value.status == "unavailable"


async def test_fetch_cbonds_reports_non_json_body() -> None:
    client = _client(_FakeResponse(200, "<html>not json</html>", {}))

    with pytest.raises(AnnouncementSourceError) as error:
        await fetch_cbonds(client, limit=10, now=NOW)

    assert error.value.status == "parse_error"
