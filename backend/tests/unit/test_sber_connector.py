"""Тесты коннектора ОИС «Сбер (Цифровые активы)» (этап 4А).

Фикстуры — обезличенные ответы внутреннего API `dfa.sber.ru`: элемент каталога
(``smartContract`` + ``tokenType.meta``), карточка выпуска и
``multipart/form-data`` с PDF решения. Проверяются: валидные query-параметры
list-эндпоинта, разбор реквизитов эмитента и атрибутов, маппинг статусов,
устойчивость к отсутствующим полям, разбор multipart и пропуск нераскрытых
решений (400 ``SCIDS_BCH_0002``).
"""

from __future__ import annotations

import base64
import json
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from domain.types import CouponType
from ingestion.http import MarketHttpClient
from ingestion.ois.base import OisParseError, RawOisIssue
from ingestion.ois.sber import (
    DECISION_URL,
    ISSUE_PAGE_URL,
    SBER_STATUS_MAP,
    UNKNOWN_STATUS,
    SberConnector,
    SberMultipartError,
    decision_error_code,
    list_url,
    normalize_status,
    parse_contract,
    parse_multipart,
    parse_repayment_conditions,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _entry(index: int) -> dict[str, Any]:
    """Элемент каталога из фикстуры (``data[i]``)."""
    payload: dict[str, Any] = json.loads(
        (FIXTURES / "sber_contract_list.json").read_text(encoding="utf-8")
    )
    data: list[dict[str, Any]] = payload["data"]
    return data[index]


def _card_payload() -> dict[str, Any]:
    """Карточка выпуска из фикстуры (``/smart-contract?smartContractId=…``)."""
    payload: dict[str, Any] = json.loads(
        (FIXTURES / "sber_contract_card.json").read_text(encoding="utf-8")
    )
    return payload


class StubClient:
    """HTTP-клиент без сети: страницы каталога по статусам, карточка и decision."""

    def __init__(
        self,
        *,
        pages: dict[str, list[dict[str, Any]]],
        card: dict[str, Any] | None = None,
        decision: httpx.Response | None = None,
    ) -> None:
        self._pages = {status: list(items) for status, items in pages.items()}
        self._card = card
        self._decision = decision
        self.list_calls: list[dict[str, str]] = []
        self.card_calls: list[dict[str, str]] = []
        self.decision_calls: int = 0

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        values = dict(params or {})
        query = parse_qs(urlsplit(url).query)
        values.update({key: items[0] for key, items in query.items() if items})
        if "/smart-contract/list" in url:
            self.list_calls.append(values)
            status = values.get("status", "")
            page = int(values.get("page", "0"))
            items = self._pages.get(status, [])
            payload: dict[str, Any] = items[page] if page < len(items) else {"data": []}
            return json.dumps(payload, ensure_ascii=False)
        if "/smart-contract?" in url or url.endswith("/smart-contract"):
            self.card_calls.append(values)
            return json.dumps(self._card, ensure_ascii=False)
        raise AssertionError(f"неожиданный URL: {url}")

    async def get_response(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        raise_for_status: bool = True,
    ) -> httpx.Response:
        self.decision_calls += 1
        assert self._decision is not None, "decision-ответ не задан"
        return self._decision


def _connector(client: StubClient, **kwargs: Any) -> SberConnector:
    return SberConnector(
        client=cast(MarketHttpClient, client),
        request_pause_seconds=0.0,
        **kwargs,
    )


def _multipart(parts: list[tuple[str, bytes, str | None]]) -> tuple[str, bytes]:
    """Собрать ``multipart/form-data`` с заданными частями."""
    boundary = "SberBoundary123456"
    body = BytesIO()
    for name, data, file_name in parts:
        body.write(f"--{boundary}\r\n".encode())
        disposition = f'form-data; name="{name}"'
        if file_name:
            disposition += f'; filename="{file_name}"'
        body.write(f"Content-Disposition: {disposition}\r\n".encode())
        body.write(b"Content-Type: application/octet-stream\r\n\r\n")
        body.write(data)
        body.write(b"\r\n")
    body.write(f"--{boundary}--\r\n".encode())
    return f"multipart/form-data; boundary={boundary}", body.getvalue()


def test_list_url_keeps_only_supported_params() -> None:
    url = list_url(page=2, size=15, status="OPEN", template_id="AddressedICO")
    query = parse_qs(urlsplit(url).query)

    assert set(query) == {"page", "size", "status", "templateIds", "sortBy", "order"}
    assert query["page"] == ["2"]
    assert query["size"] == ["15"]
    assert query["status"] == ["OPEN"]
    assert query["templateIds"] == ["AddressedICO"]
    assert query["sortBy"] == ["SUBSCRIPTION_START_DATE"]
    assert query["order"] == ["DESC"]
    assert url.startswith("https://dfa.sber.ru/api/sccs/ext/v1/smart-contract/list?")


def test_parse_catalog_entry_maps_issuer_and_attributes() -> None:
    contract = parse_contract(_entry(0))

    assert contract is not None
    assert contract.external_id == "2Xxh1a1C5mY31NKhV3ggkCrCSkv6piY4qaQmTsMmmkGPgS3Ais"
    assert contract.short_id == "036FBB6D"
    assert contract.sber_status == "OPEN"
    assert contract.status == "open"
    assert contract.contract_type == "CouponEarlyRepaymentFixedRate"
    assert contract.coupon_type is CouponType.FIXED
    assert contract.is_qualified_only is False
    # Реквизиты эмитента — из extra.endorsement.organization.
    assert contract.issuer_name == "АО «ТЕСТ-КИБ»"
    assert contract.issuer_full_name == "АКЦИОНЕРНОЕ ОБЩЕСТВО «ТЕСТ-КИБ»"
    assert contract.issuer_inn == "7701234560"
    assert contract.issuer_kpp == "773601001"
    assert contract.issuer_ogrn == "1157746000004"
    # Атрибуты витрины: номинал/цена и максимальный объём.
    assert contract.nominal == Decimal("1000")
    assert contract.issue_volume == Decimal("300000000")
    # 11.12.2026T12:30Z — в Москве всё ещё 11 декабря.
    assert contract.placement_date == date(2026, 12, 11)
    assert contract.maturity_date == date(2027, 6, 18)
    assert contract.source_url == ISSUE_PAGE_URL.format(contract_id=contract.external_id)
    assert contract.pdf_url.startswith(DECISION_URL)
    assert contract.external_id in contract.pdf_url
    assert "036FBB6D" in contract.title

    raw = contract.to_raw_issue("Сбер (Цифровые активы)")
    assert isinstance(raw, RawOisIssue)
    assert raw.ois_name == "Сбер (Цифровые активы)"
    assert raw.nominal == Decimal("1000")
    assert raw.status == "open"
    assert raw.is_qualified_only is False
    assert raw.payload["contract_id"] == contract.external_id


def test_status_mapping_covers_known_values_and_unknown() -> None:
    for sber_status, expected in SBER_STATUS_MAP.items():
        assert normalize_status(sber_status.lower()) == expected
    assert normalize_status("WEIRD") == UNKNOWN_STATUS
    assert normalize_status("") == UNKNOWN_STATUS


def test_parse_contract_tolerates_missing_fields_and_bad_numbers() -> None:
    assert parse_contract({}) is None
    assert parse_contract("мусор") is None

    contract = parse_contract(
        {
            "smartContract": {
                "id": "AB123",
                "attributes": [
                    {"name": "investmentCoefficient", "value": "не число"},
                    {"name": "hardcapSum", "value": ""},
                ],
                "extra": {"status": "?????", "type": "Unknown"},
            }
        }
    )

    assert contract is not None
    assert contract.external_id == "AB123"
    assert contract.nominal is None
    assert contract.issue_volume is None
    assert contract.coupon_type is None
    assert contract.issuer_inn is None
    assert contract.placement_date is None
    assert contract.maturity_date is None
    assert contract.status == UNKNOWN_STATUS
    assert contract.short_id == "AB123"[:8]


def test_parse_repayment_conditions_decodes_base64_and_raw_json() -> None:
    encoded = base64.b64encode(b'["2027-06-18T08:00:00Z","1000"]').decode()

    decoded = parse_repayment_conditions(encoded)
    assert decoded is not None
    assert decoded.maturity_date == date(2027, 6, 18)
    assert decoded.amount == Decimal("1000")

    raw = parse_repayment_conditions('["2027-06-11T08:00:00Z","100000"]')
    assert raw is not None
    assert raw.maturity_date == date(2027, 6, 11)
    assert raw.amount == Decimal("100000")

    assert parse_repayment_conditions("не json") is None
    assert parse_repayment_conditions(None) is None


def test_parse_multipart_extracts_pdf_signature_and_response() -> None:
    content_type, body = _multipart(
        [
            ("smartContractDecisionpdf", b"%PDF-1.7 test", "Решение о выпуске 036FBB6D"),
            ("smartContractDecisionsig", b"signature-bytes", None),
            ("response", b'{"decisionDocuments":[]}', None),
        ]
    )

    parts = parse_multipart(content_type, body)

    assert set(parts) == {"smartContractDecisionpdf", "smartContractDecisionsig", "response"}
    assert parts["smartContractDecisionpdf"].data == b"%PDF-1.7 test"
    assert parts["smartContractDecisionpdf"].file_name == "Решение о выпуске 036FBB6D"
    assert parts["smartContractDecisionsig"].data == b"signature-bytes"
    assert parts["response"].data == b'{"decisionDocuments":[]}'


def test_parse_multipart_rejects_non_multipart_and_empty_body() -> None:
    with pytest.raises(SberMultipartError):
        parse_multipart("application/json", b'{"data": []}')
    with pytest.raises(SberMultipartError):
        parse_multipart(None, b"")
    with pytest.raises(SberMultipartError):
        parse_multipart("multipart/form-data; boundary=abc", b"--abc--\r\n")


def test_decision_error_code_reads_json_error() -> None:
    body = b'{"errorCode":"SCIDS_BCH_0002","errorName":"..."}'

    assert decision_error_code(body) == "SCIDS_BCH_0002"
    assert decision_error_code("не json".encode()) is None
    assert decision_error_code(b"{}") is None


async def test_fetch_card_reads_requisites_from_card_endpoint() -> None:
    client = StubClient(pages={}, card=_card_payload())
    connector = _connector(client)

    card = await connector.fetch_card("2BEDAoibpbvChqXyZ")

    assert card is not None
    assert card.issuer_inn == "7701234560"
    assert card.coupon_type is CouponType.FLOATER
    assert card.is_qualified_only is True
    assert client.card_calls == [{"smartContractId": "2BEDAoibpbvChqXyZ"}]


async def test_fetch_catalog_uses_card_for_entries_without_issuer() -> None:
    payload: dict[str, Any] = json.loads(
        (FIXTURES / "sber_contract_list.json").read_text(encoding="utf-8")
    )
    client = StubClient(pages={"OPEN": [payload]}, card=_card_payload())
    connector = _connector(client, statuses=("OPEN",))

    catalog = await connector.fetch_catalog(limit=0)

    assert len(catalog.issues) == 2
    # Второй выпуск без endorsement: реквизиты добраны карточкой.
    assert catalog.issues[1].issuer_name == "ООО «ТЕСТ-ЭМИТЕНТ»"
    assert catalog.issues[1].issuer_inn == "7701234560"
    assert client.card_calls == [{"smartContractId": "2BEDAoibpbvChqXyZ"}]
    assert catalog.payload["issues_total"] == 2
    assert catalog.payload["statuses"] == ["OPEN"]


async def test_fetch_catalog_paginates_and_deduplicates() -> None:
    page_one: dict[str, Any] = {
        "data": [_entry(0), _entry(1)],
        "metadata": {"totalPages": 2, "totalElements": 3},
    }
    page_two: dict[str, Any] = {
        "data": [_entry(1)],
        "metadata": {"totalPages": 2, "totalElements": 3},
    }
    client = StubClient(pages={"OPEN": [page_one, page_two]}, card=_card_payload())
    connector = _connector(client, statuses=("OPEN",))

    catalog = await connector.fetch_catalog(limit=0)

    assert [issue.external_id for issue in catalog.issues] == [
        _entry(0)["smartContract"]["id"],
        _entry(1)["smartContract"]["id"],
    ]
    assert [call["page"] for call in client.list_calls] == ["0", "1"]


async def test_fetch_catalog_normalizes_status_list_argument() -> None:
    client = StubClient(pages={})
    connector = _connector(client, statuses=("open", "burned", "OPEN"))

    catalog = await connector.fetch_catalog(limit=5)

    assert [call["status"] for call in client.list_calls] == ["OPEN", "BURNED"]
    assert all(call["templateIds"] == "AddressedICO" for call in client.list_calls)
    assert catalog.issues == ()


async def test_fetch_catalog_rejects_unexpected_payload() -> None:
    client = StubClient(pages={"OPEN": [{"data": {"bad": True}}]})
    connector = _connector(client, statuses=("OPEN",))

    with pytest.raises(OisParseError):
        await connector.fetch_catalog(limit=1)


class _EmptySession:
    """Сессия без БД: сохранённого PDF у выпуска нет."""

    async def scalar(self, *args: object, **kwargs: object) -> None:
        return None


def _raw_issue() -> RawOisIssue:
    return RawOisIssue(
        ois_name="Сбер (Цифровые активы)",
        external_id="CONTRACT-1",
        title="Тестовый выпуск",
        pdf_url=f"{DECISION_URL}?smartContractId=CONTRACT-1",
    )


async def test_fetch_document_skips_unavailable_decision() -> None:
    body = json.dumps({"errorCode": "SCIDS_BCH_0002"}).encode()
    response = httpx.Response(400, headers={"content-type": "application/json"}, content=body)
    client = StubClient(pages={}, decision=response)
    connector = _connector(client)

    result = await connector.fetch_document(
        cast(AsyncSession, _EmptySession()),
        cast(FileStorage, None),
        issue=_raw_issue(),
    )

    assert result is None
    assert client.decision_calls == 1


async def test_fetch_document_skips_broken_multipart() -> None:
    response = httpx.Response(200, headers={"content-type": "application/json"}, content=b"{}")
    client = StubClient(pages={}, decision=response)
    connector = _connector(client)

    result = await connector.fetch_document(
        cast(AsyncSession, _EmptySession()),
        cast(FileStorage, None),
        issue=_raw_issue(),
    )

    assert result is None


async def test_fetch_document_skips_multipart_without_pdf_part() -> None:
    content_type, body = _multipart([("response", b'{"decisionDocuments":[]}', None)])
    response = httpx.Response(200, headers={"content-type": content_type}, content=body)
    client = StubClient(pages={}, decision=response)
    connector = _connector(client)

    result = await connector.fetch_document(
        cast(AsyncSession, _EmptySession()),
        cast(FileStorage, None),
        issue=_raw_issue(),
    )

    assert result is None


# ---------------------------------------------------------------------------
# Отсечка `--since` (этап 4В)
# ---------------------------------------------------------------------------
def _catalog_item(
    contract_id: str,
    *,
    status: str = "RELEASED",
    start: str | None = None,
    maturity: str | None = None,
) -> dict[str, Any]:
    """Элемент каталога с заданными датой размещения/погашения и статусом."""
    attributes: list[dict[str, str]] = []
    if start is not None:
        attributes.append({"name": "subscriptionStartDate", "value": start})
    description: list[dict[str, str]] = []
    if maturity is not None:
        encoded = base64.b64encode(json.dumps([maturity, "1000"]).encode()).decode()
        description.append({"name": "repaymentConditions", "value": encoded})
    return {
        "smartContract": {
            "id": contract_id,
            "attributes": attributes,
            "extra": {
                "status": status,
                "type": "AddressedICO",
                "qualifiedFlag": "UNQUALIFIED",
                "endorsement": {"organization": {"name": "АО «ТЕСТ»", "inn": "7701234560"}},
            },
        },
        "tokenType": {"meta": {"description": description, "id": contract_id[:8]}},
    }


async def test_fetch_catalog_released_stops_pagination_at_since() -> None:
    page_one = {
        "data": [
            _catalog_item("REL-SEP", status="RELEASED", start="2026-09-01T00:00:00Z"),
            _catalog_item("REL-JUL", status="RELEASED", start="2026-07-01T00:00:00Z"),
        ],
        "metadata": {"totalPages": 2},
    }
    page_two = {
        "data": [
            _catalog_item("REL-MAY", status="RELEASED", start="2026-05-01T00:00:00Z"),
            _catalog_item("REL-APR", status="RELEASED", start="2026-04-01T00:00:00Z"),
        ],
        "metadata": {"totalPages": 2},
    }
    client = StubClient(pages={"RELEASED": [page_one, page_two]})
    connector = _connector(client, statuses=("RELEASED",), since=date(2026, 6, 1))

    catalog = await connector.fetch_catalog(limit=0)

    # Каталог отсортирован по дате размещения DESC: как только встретили выпуск
    # старше since, пагинация останавливается, а старые выпуски не собираются.
    assert [issue.external_id for issue in catalog.issues] == ["REL-SEP", "REL-JUL"]
    assert [call["page"] for call in client.list_calls] == ["0", "1"]


async def test_fetch_catalog_open_ignores_since() -> None:
    page = {
        "data": [_catalog_item("OPEN-OLD", status="OPEN", start="2026-01-10T00:00:00Z")],
        "metadata": {"totalPages": 1},
    }
    client = StubClient(pages={"OPEN": [page]})
    connector = _connector(client, statuses=("OPEN",), since=date(2026, 6, 1))

    catalog = await connector.fetch_catalog(limit=0)

    # Открытые/созданные размещения забираются целиком независимо от отсечки.
    assert [issue.external_id for issue in catalog.issues] == ["OPEN-OLD"]


async def test_fetch_document_skips_matured_before_since() -> None:
    client = StubClient(pages={})
    connector = _connector(client, since=date(2026, 6, 1))
    issue = RawOisIssue(
        ois_name="Сбер (Цифровые активы)",
        external_id="OLD-MATURED",
        title="Погашенный выпуск",
        pdf_url=f"{DECISION_URL}?smartContractId=OLD-MATURED",
        maturity_date=date(2025, 1, 1),
    )

    result = await connector.fetch_document(
        cast(AsyncSession, _EmptySession()),
        cast(FileStorage, None),
        issue=issue,
    )

    # Погашенный до отсечки выпуск не тянет PDF вовсе.
    assert result is None
    assert client.decision_calls == 0


async def test_fetch_document_without_since_still_downloads_matured() -> None:
    body = json.dumps({"errorCode": "SCIDS_BCH_0002"}).encode()
    response = httpx.Response(400, headers={"content-type": "application/json"}, content=body)
    client = StubClient(pages={}, decision=response)
    connector = _connector(client)  # since=None
    issue = RawOisIssue(
        ois_name="Сбер (Цифровые активы)",
        external_id="OLD-MATURED",
        title="Погашенный выпуск",
        pdf_url=f"{DECISION_URL}?smartContractId=OLD-MATURED",
        maturity_date=date(2025, 1, 1),
    )

    result = await connector.fetch_document(
        cast(AsyncSession, _EmptySession()),
        cast(FileStorage, None),
        issue=issue,
    )

    # Без отсечки поведение прежнее: документ запрашивается (здесь — недоступен).
    assert result is None
    assert client.decision_calls == 1


async def test_fetch_catalog_include_closed_fetches_finished_and_burned_only_addressed_ico() -> (
    None
):
    pages: dict[str, list[dict[str, Any]]] = {
        "OPEN": [{"data": [_catalog_item("C-OPEN", status="OPEN")], "metadata": {"totalPages": 1}}],
        "CREATED": [{"data": [], "metadata": {"totalPages": 1}}],
        "RELEASED": [{"data": [], "metadata": {"totalPages": 1}}],
        "FINISHED": [
            {
                "data": [
                    _catalog_item("C-FIN-NEW", status="FINISHED", start="2026-09-01T00:00:00Z"),
                    _catalog_item("C-FIN-OLD", status="FINISHED", start="2025-01-01T00:00:00Z"),
                ],
                "metadata": {"totalPages": 1},
            }
        ],
        "BURNED": [
            {
                "data": [_catalog_item("C-BURN", status="BURNED", start="2026-08-01T00:00:00Z")],
                "metadata": {"totalPages": 1},
            }
        ],
    }
    client = StubClient(pages=pages)
    connector = _connector(client, include_closed=True, since=date(2026, 6, 1))

    catalog = await connector.fetch_catalog(limit=0)

    requested_statuses = [call["status"] for call in client.list_calls]
    assert requested_statuses == ["OPEN", "CREATED", "RELEASED", "FINISHED", "BURNED"]
    assert all(call["templateIds"] == "AddressedICO" for call in client.list_calls)
    assert [issue.external_id for issue in catalog.issues] == ["C-OPEN", "C-FIN-NEW", "C-BURN"]
    assert catalog.payload["statuses"] == ["OPEN", "CREATED", "RELEASED", "FINISHED", "BURNED"]
