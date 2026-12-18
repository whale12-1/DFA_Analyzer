"""Тесты агрегатора `цфа.рф` (этап 7.3): разбор, сверка, 403 и пагинация."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from typing import Any, cast

import pytest

from domain.types import CouponType
from ingestion.aggregators.cfarf import (
    CFARF_API_URL,
    CfarfClient,
    CfarfError,
    ExistingDocumentLink,
    ExistingIssue,
    normalize_url,
    parse_baza_payload,
    parse_rate,
    platform_ois_name,
    raw_issue_from_record,
    reconcile_records,
)
from ingestion.http import MarketHttpClient, MarketHttpError


def _row(ordinal: str, platform: str, **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "порядковый номер": ordinal,
        "платформа ЦФА": platform,
        "Дата": "15.12.2026",
        "Эмитент": "ПАО «Тест»",
        "Softcap": "1000000",
        "Hardcap": "100000000",
        "%": "18%",
        "дата начала размещения": "15.12.2026",
        "дата завершения размещения": "18.12.2026",
        "дата погашения": "18.03.2027",
        "тип ЦФА": "Денежное требование",
        "доп условия": "Выплата купона",
        "ссылка на решение": "https://example.org/decision.pdf",
        "собрано": None,
        "доля": None,
        "состояние": None,
    }
    row.update(overrides)
    return row


def _payload(rows: list[dict[str, Any]]) -> dict[str, Any]:
    items: list[dict[str, Any]] = [{"row": rows[0]}] if rows else []
    if len(rows) > 1:
        items.append({"group": True, "rows": rows[1:]})
    return {
        "всего": len(rows),
        "найдено": len(rows),
        "страница": 1,
        "страниц": 1,
        "элементов": len(rows),
        "площадки": ["ЦФА ХАБ", "Мастерчейн"],
        "items": items,
    }


def test_parse_rate_fixed_floater_and_garbage() -> None:
    assert parse_rate("18%") == (Decimal("18"), None)
    assert parse_rate("14,35 %") == (Decimal("14.35"), None)
    assert parse_rate("КС + 3%") == (None, Decimal("3"))
    assert parse_rate("ключевая ставка − 0,75") == (None, Decimal("-0.75"))
    assert parse_rate("") == (None, None)
    assert parse_rate("нет ставки") == (None, None)


def test_platform_mapping() -> None:
    assert platform_ois_name("ЦФА ХАБ") == "ЦФА Хаб"
    assert platform_ois_name("Статус") == "СТАТУС"
    assert platform_ois_name("Сбербанк") == "Сбер (Цифровые активы)"
    assert platform_ois_name("Новая площадка") == "Новая площадка"


def test_parse_baza_payload_flattens_groups_and_dedupes() -> None:
    rows = [
        _row("10", "ЦФА ХАБ"),
        _row("11", "Мастерчейн", **{"%": "КС + 3%", "Эмитент": "ПАО Банк ВТБ"}),
        _row("10", "ЦФА ХАБ"),
    ]
    page = parse_baza_payload(_payload(rows))

    assert page.total == 3
    assert page.pages == 1
    assert page.platforms == ("ЦФА ХАБ", "Мастерчейн")
    assert [record.ordinal for record in page.records] == ["10", "11"]
    first, second = page.records
    assert first.ois_name == "ЦФА Хаб"
    assert first.record_date == date(2026, 12, 15)
    assert first.rate == Decimal("18")
    assert first.floater_spread is None
    assert first.maturity == date(2027, 3, 18)
    assert first.decision_url == "https://example.org/decision.pdf"
    assert second.ois_name == "Мастерчейн"
    assert second.rate is None
    assert second.floater_spread == Decimal("3")


def test_parse_row_strips_trailing_issue_number_suffix() -> None:
    rows = [
        _row("10", "А-Токен", **{"Эмитент": 'АО "АЛЬФА-БАНК" №353'}),
        _row("11", "ЦФА ХАБ", **{"Эмитент": 'АО "Банк ДОМ.РФ"№1'}),
        _row("12", "Токеон", **{"Эмитент": 'ООО "ДМК № 1"'}),
    ]
    records = parse_baza_payload(_payload(rows)).records
    assert [r.issuer for r in records] == [
        'АО "АЛЬФА-БАНК"',
        'АО "Банк ДОМ.РФ"',
        'ООО "ДМК № 1"',
    ]


def test_parse_baza_payload_errors() -> None:
    with pytest.raises(CfarfError):
        parse_baza_payload({"items": "no"})
    with pytest.raises(CfarfError):
        parse_baza_payload([])
    assert parse_baza_payload({"items": []}).records == ()


def test_normalize_url_strips_query_and_case() -> None:
    assert (
        normalize_url("HTTPS://IMG.CFAHUB.RU/files/emission/99624/IssueDecision_AFKS_43.pdf?x=1")
        == "https://img.cfahub.ru/files/emission/99624/IssueDecision_AFKS_43.pdf"
    )
    assert normalize_url(" https://example.org/decision.pdf/ ") == (
        "https://example.org/decision.pdf"
    )
    assert normalize_url("") is None


def test_reconcile_matches_by_link_date_issuer_and_maturity() -> None:
    rows = [
        _row(
            "1",
            "ЦФА ХАБ",
            **{
                "Эмитент": "ПАО «Система»",
                "ссылка на решение": "https://img.cfahub.ru/dec/1.pdf?token=abc",
                "дата начала размещения": "01.12.2026",
            },
        ),
        _row(
            "2",
            "Мастерчейн",
            **{
                "Эмитент": "ПАО Банк ВТБ",
                "дата начала размещения": "24.12.2024",
                "дата погашения": "26.03.2025",
            },
        ),
        _row(
            "3",
            "Статус",
            **{
                "Эмитент": 'ООО "Х КРИПТО"',
                "дата начала размещения": "12.11.2026",
                "дата погашения": "12.11.2027",
            },
        ),
        _row("404", "ЦФА ХАБ", **{"Эмитент": "ООО «Неизвестный»"}),
    ]
    records = parse_baza_payload(_payload(rows)).records
    issues = [
        ExistingIssue(1, "ЦФА Хаб", "AFKS-43", "Другое имя", date(2026, 12, 15), None),
        ExistingIssue(2, "Мастерчейн", "MCH-1", "ПАО Банк ВТБ", date(2024, 12, 24), None),
        ExistingIssue(3, "СТАТУС", "OEH-1", 'ООО "Х КРИПТО"', date(2021, 1, 1), date(2027, 11, 12)),
    ]
    links = [
        ExistingDocumentLink("ЦФА Хаб", "AFKS-43", "https://IMG.CFAHUB.RU/dec/1.pdf"),
        ExistingDocumentLink("Мастерчейн", "MCH-1", "https://www.masterchain.ru/a.pdf"),
    ]

    report = reconcile_records(records, issues, links)

    assert report.records_total == 4
    assert report.matched_total == 3
    assert report.missing_total == 1
    assert [record.ordinal for record in report.missing_records] == ["404"]
    stats = {stat.ois_name: stat for stat in report.platforms}
    assert stats["ЦФА Хаб"].cfarf_total == 2
    assert stats["ЦФА Хаб"].matched == 1
    assert stats["ЦФА Хаб"].missing == 1
    assert stats["ЦФА Хаб"].db_total == 1
    assert stats["Мастерчейн"].matched == 1
    assert stats["СТАТУС"].matched == 1
    assert any("пробелы" in line for line in report.as_lines())


def test_reconcile_window_matches_date_shift_and_empty_issuer() -> None:
    rows = [
        _row(
            "1",
            "Мастерчейн",
            **{
                "Дата": "25.12.2024",
                "Эмитент": "ПАО Банк ВТБ",
                "дата начала размещения": "",
                "дата погашения": "",
            },
        ),
        _row(
            "2",
            "Еврофинанс Моснарбанк",
            **{
                "Дата": "20.12.2024",
                "Эмитент": 'АО АКБ "Новикомбанк"',
                "дата начала размещения": "",
                "дата погашения": "",
            },
        ),
        _row(
            "3",
            "ЦФА ХАБ",
            **{
                "Дата": "15.12.2026",
                "Эмитент": "ООО «Чужой»",
                "ссылка на решение": "https://example.org/lost.pdf",
            },
        ),
    ]
    records = parse_baza_payload(_payload(rows)).records
    issues = [
        ExistingIssue(1, "Мастерчейн", "MCH-1", "ПАО Банк ВТБ", date(2024, 12, 24), None),
        ExistingIssue(2, "Еврофинанс Моснарбанк", "EF-1", None, date(2024, 12, 19), None),
        ExistingIssue(3, "Еврофинанс Моснарбанк", "EF-2", None, date(2024, 12, 21), None),
    ]

    report = reconcile_records(records, issues)

    assert report.matched_total == 1
    assert report.missing_total == 2
    # запись 2 неоднозначна (два кандидата без имени), запись 3 не из нашей БД
    assert [record.ordinal for record in report.missing_records] == ["2", "3"]


def test_raw_issue_from_record_does_not_invent_volume() -> None:
    rows = [
        _row(
            "77",
            "Статус",
            **{
                "%": "КС + 2%",
                "дата начала размещения": "12.11.2026",
                "дата погашения": "12.11.2027",
            },
        )
    ]
    record = parse_baza_payload(_payload(rows)).records[0]

    issue = raw_issue_from_record(record)

    assert issue.ois_name == "СТАТУС"
    assert issue.external_id == "CFARF-77"
    assert issue.coupon_type is CouponType.FLOATER
    assert issue.floater_spread == Decimal("2")
    assert issue.coupon_rate is None
    assert issue.nominal is None
    assert issue.issue_volume is None
    assert issue.placement_date == date(2026, 11, 12)
    assert issue.maturity_date == date(2027, 11, 12)
    assert issue.payload["cfarf_hardcap"] == "100000000"
    assert issue.payload["cfarf_platform"] == "Статус"


class _FakeClient:
    def __init__(self, pages: dict[str, Any]) -> None:
        self._pages = pages
        self.params: list[dict[str, str]] = []

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        _ = headers
        assert url == CFARF_API_URL
        assert params is not None
        self.params.append(dict(params))
        payload = self._pages[params["page"]]
        if isinstance(payload, Exception):
            raise payload
        return json.dumps(payload, ensure_ascii=False)


async def test_client_paginates_and_returns_snapshot() -> None:
    rows1 = [_row("1", "ЦФА ХАБ")]
    rows2 = [_row("2", "Мастерчейн", **{"Эмитент": "ПАО Банк ВТБ"})]
    fake = _FakeClient(
        {
            "1": {**_payload(rows1), "страниц": 2, "найдено": 2},
            "2": {"items": [{"row": rows2[0]}], "страница": 2, "страниц": 2, "найдено": 2},
        }
    )
    client = CfarfClient(cast(MarketHttpClient, fake), per_page=500, pause_seconds=0)

    snapshot = await client.fetch_all()

    assert [record.ordinal for record in snapshot.records] == ["1", "2"]
    assert snapshot.pages == 2
    assert snapshot.total == 2
    assert [params["page"] for params in fake.params] == ["1", "2"]
    assert fake.params[0].get("filters") == "1"
    assert "filters" not in fake.params[1]


async def test_client_wraps_403_and_broken_json() -> None:
    forbidden = _FakeClient({"1": MarketHttpError("GET https://... -> HTTP 403")})
    client = CfarfClient(cast(MarketHttpClient, forbidden), pause_seconds=0)
    with pytest.raises(CfarfError) as exc_info:
        await client.fetch_all()
    assert "403" in str(exc_info.value)
    assert "User-Agent" in str(exc_info.value)

    class _BrokenClient:
        async def get_text(self, url: str, **kwargs: Any) -> str:
            _ = (url, kwargs)
            return "not json"

    client_broken = CfarfClient(cast(MarketHttpClient, _BrokenClient()), pause_seconds=0)
    with pytest.raises(CfarfError):
        await client_broken.fetch_all()
