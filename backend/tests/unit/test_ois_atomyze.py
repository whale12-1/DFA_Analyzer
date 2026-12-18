"""Тесты коннектора ОИС «Атомайз»: JSON-каталог, тикер и подписанные ссылки.

Фикстура `atomyze_emissions.json` — реальный ответ
`https://gw.atomyze.ru/bff-platform/v1/emissions/public`, урезанный до трёх
выпусков (Эмитент, Тикер ЦФА, документ решения, `issuedAt`). Ссылки сохраняют
настоящую структуру: одноразовая подпись `h`, `docType`, `ukeps`. Третий выпуск
несёт два документа (`ISSUE_PROGRAM` + `UNITED_EMISSION_DOCUMENT`) — проверяется
приоритет выбора «Решения о выпуске».
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from domain.types import ExtractionStatus
from ingestion.http import MarketHttpClient
from ingestion.ois.atomyze import (
    ATOMYZE_SITE,
    EMISSION_STATUSES,
    AtomyzeConnector,
    catalog_url,
    page_count,
    page_items_total,
    page_size_for,
    parse_emissions,
    parse_issued_at,
    stable_document_url,
)
from ingestion.ois.base import OisParseError
from ingestion.ois.documents import is_zip_payload
from ingestion.ois.normalizer import (
    MISSING_COUPON,
    MISSING_DATES,
    MISSING_NOMINAL,
    normalize_raw_issue,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ASSUMED_KEY_RATE = Decimal("16.50")


@pytest.fixture
def connector() -> AtomyzeConnector:
    """Коннектор без HTTP-клиента: тестируются только чистые парсеры."""
    return AtomyzeConnector(client=cast(MarketHttpClient, None))


def _payload() -> dict[str, Any]:
    raw = (FIXTURES / "atomyze_emissions.json").read_text(encoding="utf-8")
    payload: dict[str, Any] = json.loads(raw)
    return payload


def _item(ticker: str, *, documents: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Минимальный элемент каталога для проверок граничных случаев."""
    return {
        "company": {"name": {"full": "АО «ТЕСТ»", "short": "АО «ТЕСТ»"}},
        "ticker": ticker,
        "documents": documents if documents is not None else [],
        "issuedAt": "2026-12-14T21:00:00.000Z",
    }


class StubClient:
    """HTTP-клиент без сети: отдаёт заранее заданные страницы каталога."""

    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self._pages = pages
        self.calls: list[str] = []

    async def get_text(self, url: str, **_: object) -> str:
        self.calls.append(url)
        index = len(self.calls) - 1
        payload = self._pages[index] if index < len(self._pages) else {"list": []}
        return json.dumps(payload, ensure_ascii=False)


def _connector(client: StubClient) -> AtomyzeConnector:
    return AtomyzeConnector(client=cast(MarketHttpClient, client), request_pause_seconds=0.0)


def test_catalog_url_repeats_statuses_and_sorts_fresh_first() -> None:
    url = catalog_url(page_index=1, page_size=15)

    assert url.startswith("https://gw.atomyze.ru/bff-platform/v1/emissions/public?")
    assert url.count("status=") == len(EMISSION_STATUSES)
    # По умолчанию dfaType не передаётся, чтобы получать все типы ЦФА (включая гибриды).
    assert "dfaType=" not in url
    assert "pageIndex=1" in url
    assert "pageSize=15" in url
    assert "sortBy=issuedAt" in url
    assert "sortOrder=DESC" in url

    filtered = catalog_url(page_index=0, page_size=15, dfa_type="DFA1")
    assert "dfaType=DFA1" in filtered


def test_parse_catalog_reads_ticker_issuer_and_document(connector: AtomyzeConnector) -> None:
    issues = connector.parse_catalog(_payload())

    assert [issue.external_id for issue in issues] == [
        "NDM_TBNK-PP-FIXPRCNT-12.26-55",
        "NDM_TRTD-PP-FIXPRCNT-03.27",
        "NDM_TBNK-PP-FIXPRCNT-12.26-69",
    ]
    first = issues[0]
    assert first.ois_name == "Атомайз"
    assert first.issuer_name == 'АО "ТБАНК"'
    assert first.source_url == ATOMYZE_SITE
    assert first.title == (
        "Решение о выпуске цифровых финансовых активов №858 (NDM_TBNK-PP-FIXPRCNT-12.26-55)"
    )
    # issuedAt = 2026-12-14T21:00Z → в Москве это уже 15 декабря.
    assert first.placement_date == date(2026, 12, 15)
    assert first.pdf_url is not None
    assert "?h=" in first.pdf_url  # подписанная ссылка нужна для скачивания
    # В Raw попадает стабильный адрес без одноразового токена.
    assert first.payload["document_url"] == (
        "https://gw.atomyze.ru/bff-platform/v1/files/b4264a5a-2fca-4ef1-9219-9e7fd6790389/stream"
    )
    assert first.payload["document_id"] == "b4264a5a-2fca-4ef1-9219-9e7fd6790389"
    assert first.payload["document_type"] == "UNITED_EMISSION_DOCUMENT"
    assert first.payload["issued_at"] == "2026-12-14T21:00:00+00:00"
    # Номинал, ставка, ИНН и даты погашения в каталоге не публикуются.
    assert first.nominal is None
    assert first.coupon_type is None
    assert first.issuer_inn is None
    assert first.maturity_date is None


def test_parse_catalog_prefers_united_emission_document(connector: AtomyzeConnector) -> None:
    third = connector.parse_catalog(_payload())[2]

    # Первым в списке идёт ISSUE_PROGRAM — выбран всё равно UNITED_EMISSION_DOCUMENT.
    assert third.payload["document_type"] == "UNITED_EMISSION_DOCUMENT"
    assert third.payload["document_file_name"].endswith("№860")
    assert third.payload["document_id"] == "ea61ad90-022c-48af-8513-ac57394f6339"
    assert third.pdf_url is not None
    assert "ea61ad90-022c-48af-8513-ac57394f6339" in third.pdf_url
    assert "4b0f3f0a" not in (third.pdf_url or "")


def test_stable_document_url_strips_signature_token() -> None:
    link = (
        "https://gw.atomyze.ru/bff-platform/v1/files/b4264a5a/stream"
        "?h=UyIGwlTs8isNTXEaZkbdONQJwR71G5EJB6gpKwA10OA%3D&docType=ISSUER&ukeps=%5B%5D"
    )

    assert (
        stable_document_url(link) == "https://gw.atomyze.ru/bff-platform/v1/files/b4264a5a/stream"
    )
    assert stable_document_url("") == ""


def test_parse_issued_at_handles_broken_values() -> None:
    assert parse_issued_at("2026-12-14T21:00:00.000Z") == datetime(2026, 12, 14, 21, tzinfo=UTC)
    assert parse_issued_at("") is None
    assert parse_issued_at("не дата") is None
    assert parse_issued_at(None) is None


def test_page_helpers_and_size_for_limit() -> None:
    payload = _payload()

    assert page_count(payload) == 1
    assert page_items_total(payload) == 363
    assert page_count({"list": []}) == 0
    assert page_items_total("не объект") == 0
    assert page_size_for(0) == 100
    assert page_size_for(15) == 15
    assert page_size_for(250) == 100


def test_emission_without_document_keeps_issue_without_pdf(connector: AtomyzeConnector) -> None:
    payload = {"list": [_item("NDM_TEST-01"), _item(""), "мусор"], "total": 1}

    issues = connector.parse_catalog(payload)

    assert [issue.external_id for issue in issues] == ["NDM_TEST-01"]
    assert issues[0].pdf_url is None
    assert issues[0].payload["document_url"] is None
    assert issues[0].issuer_name == "АО «ТЕСТ»"


def test_parse_emissions_rejects_unexpected_payload() -> None:
    with pytest.raises(OisParseError):
        parse_emissions([])


async def test_fetch_catalog_respects_limit() -> None:
    client = StubClient([_payload()])
    connector = _connector(client)

    catalog = await connector.fetch_catalog(limit=2)

    assert len(client.calls) == 1
    assert "pageSize=2" in client.calls[0]
    assert [issue.external_id for issue in catalog.issues] == [
        "NDM_TBNK-PP-FIXPRCNT-12.26-55",
        "NDM_TRTD-PP-FIXPRCNT-03.27",
    ]
    assert catalog.payload["issues_total"] == 363
    assert catalog.payload["pages_fetched"] == 1
    assert catalog.raw_bytes is None


async def test_fetch_catalog_paginates_all_and_deduplicates() -> None:
    page_one = {
        "list": [_item("NDM_A-01"), _item("NDM_B-02")],
        "total": 3,
        "page": {"index": 0, "size": 100, "total": 2},
    }
    page_two = {
        "list": [_item("NDM_B-02"), _item("NDM_C-03")],
        "total": 3,
        "page": {"index": 1, "size": 100, "total": 2},
    }
    client = StubClient([page_one, page_two])
    connector = _connector(client)

    catalog = await connector.fetch_catalog(limit=0)

    assert len(client.calls) == 2
    assert "pageIndex=0" in client.calls[0]
    assert "pageIndex=1" in client.calls[1]
    # Пересечение страниц схлопывается: один тикер = один выпуск.
    assert [issue.external_id for issue in catalog.issues] == [
        "NDM_A-01",
        "NDM_B-02",
        "NDM_C-03",
    ]


def test_is_zip_payload_detects_archive_by_signature() -> None:
    assert is_zip_payload(b"PK\x03\x04rest") is True
    assert is_zip_payload(b"%PDF-1.7") is False


def test_atomyze_issue_requires_extraction(connector: AtomyzeConnector) -> None:
    issue = connector.parse_catalog(_payload())[0]

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
    assert normalized.cashflows == ()
    assert normalized.coupon_type is None
    assert normalized.maturity_date is None
    assert MISSING_NOMINAL in normalized.missing_fields
    assert MISSING_DATES in normalized.missing_fields
    assert MISSING_COUPON in normalized.missing_fields
