"""Тесты разбора ответов ГИР БО (фикстуры — реальные ответы ФНС, урезанные)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from ingestion.girbo import (
    GirboFinancials,
    GirboParseError,
    bfo_url,
    find_organization,
    parse_bfo_reports,
    parse_search_results,
    recent_financials,
    search_url,
    strip_highlight,
    thousands_to_rub,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _json_fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _report(*, period: str, balance: dict[str, Any], income: dict[str, Any]) -> dict[str, Any]:
    """Синтетический отчёт ГИР БО (структура повторяет реальный ответ)."""
    return {
        "id": int(period) * 100,
        "period": period,
        "typeCorrections": [
            {
                "type": 12,
                "correction": {
                    "id": int(period) * 100,
                    "periodType": 12,
                    "balance": balance,
                    "financialResult": income,
                },
            }
        ],
    }


def test_strip_highlight_removes_search_markup() -> None:
    assert strip_highlight("<strong>9704168849</strong>") == "9704168849"
    assert strip_highlight('ПАО "<strong>СТГ</strong>"') == 'ПАО "СТГ"'


def test_thousands_to_rub_converts_units() -> None:
    assert thousands_to_rub(310000) == Decimal("310000000.00")
    assert thousands_to_rub(2814100.0) == Decimal("2814100000.00")
    assert thousands_to_rub(Decimal("-39672")) == Decimal("-39672000.00")
    assert thousands_to_rub(None) is None


def test_parse_search_results_reads_inn_and_ogrn_from_live_fixture() -> None:
    organizations = parse_search_results(_json_fixture("girbo_search_stg.json"))

    assert len(organizations) == 1
    organization = organizations[0]
    assert organization.organization_id == 11958267
    assert organization.inn == "9704168849"
    assert organization.ogrn == "1227700632752"
    assert organization.short_name == 'ПАО "СТГ"'
    assert organization.status_code == "ACTIVE"


def test_parse_search_results_tolerates_empty_content() -> None:
    assert parse_search_results(_json_fixture("girbo_search_wbi.json")) == ()


def test_parse_search_results_rejects_foreign_payload() -> None:
    with pytest.raises(GirboParseError):
        parse_search_results({"items": []})


def test_find_organization_requires_exact_ogrn_or_inn() -> None:
    organizations = parse_search_results(_json_fixture("girbo_search_stg.json"))

    found = find_organization(organizations, ogrn="1227700632752")
    assert found is not None and found.inn == "9704168849"
    assert find_organization(organizations, ogrn="1227700630000") is None
    assert find_organization(organizations, inn="3666141120") is None


def test_parse_bfo_reports_converts_thousands_to_rubles() -> None:
    reports = parse_bfo_reports(_json_fixture("girbo_bfo_stg.json"))

    assert {report.year for report in reports} == {2024, 2025}
    latest = next(report for report in reports if report.year == 2025)
    assert latest.revenue == Decimal("310000000.00")
    assert latest.net_profit == Decimal("291146000.00")
    assert latest.equity == Decimal("4171131000.00")
    assert latest.cash == Decimal("12781000.00")
    assert latest.current_assets == Decimal("73006000.00")
    assert latest.total_assets == Decimal("4173977000.00")
    # 1410 пуст, 1510 = 0 → совокупный долг ровно ноль, а не None.
    assert latest.long_term_debt is None
    assert latest.short_term_debt == Decimal("0.00")
    assert latest.total_debt == Decimal("0.00")
    assert latest.bfo_id == 56989986


def test_parse_bfo_reports_keeps_missing_rows_as_none() -> None:
    """В отчёте за 2024 год нет строки 2110 — выручка не подменяется нулём."""
    reports = parse_bfo_reports(_json_fixture("girbo_bfo_stg.json"))
    year_2024 = next(report for report in reports if report.year == 2024)

    assert year_2024.revenue is None
    assert year_2024.net_profit == Decimal("-39672000.00")
    assert year_2024.total_debt == Decimal("46000000.00")
    assert year_2024.equity == Decimal("2763394000.00")


def test_parse_bfo_reports_handles_negative_equity() -> None:
    payload = [
        _report(
            period="2023",
            balance={"current1300": -134579.0, "current1600": 2814100.0, "current1510": 46000.0},
            income={"current2110": 100.0, "current2400": -39672.0},
        )
    ]

    report = parse_bfo_reports(payload)[0]

    assert report.equity == Decimal("-134579000.00")
    assert report.total_debt == Decimal("46000000.00")
    assert report.total_assets == Decimal("2814100000.00")


def test_parse_bfo_reports_prefers_latest_correction() -> None:
    payload = [
        {
            "id": 1,
            "period": "2025",
            "typeCorrections": [
                {
                    "type": 12,
                    "correction": {
                        "id": 10,
                        "balance": {"current1300": 1000.0},
                        "financialResult": {"current2110": 500.0},
                    },
                },
                {
                    "type": 12,
                    "correction": {
                        "id": 11,
                        "balance": {"current1300": 2000.0},
                        "financialResult": {"current2110": 700.0},
                    },
                },
            ],
        }
    ]

    report = parse_bfo_reports(payload)[0]

    assert report.revenue == Decimal("700000.00")
    assert report.equity == Decimal("2000000.00")


def test_parse_bfo_reports_skips_entries_without_period() -> None:
    reports = parse_bfo_reports([{"id": 1, "published": True}, {"period": None}])

    assert reports == ()


def test_parse_bfo_reports_rejects_non_list_payload() -> None:
    with pytest.raises(GirboParseError):
        parse_bfo_reports({"content": []})


def test_recent_financials_takes_latest_years() -> None:
    reports = parse_bfo_reports(_json_fixture("girbo_bfo_stg.json"))

    latest = recent_financials(reports, limit=1)

    assert len(latest) == 1
    assert latest[0].year == 2025
    assert recent_financials(reports, limit=0)[0].year == 2025


def test_recent_financials_drops_empty_reports() -> None:
    empty = GirboFinancials(year=2026)

    latest = recent_financials([GirboFinancials(year=2024, revenue=Decimal("1")), empty], limit=3)

    assert [report.year for report in latest] == [2024]


def test_urls_point_to_girbo_endpoints() -> None:
    url, params = search_url(query="9704168849")
    assert url == "https://bo.nalog.gov.ru/advanced-search/organizations/search"
    assert params == {"query": "9704168849", "page": "0", "size": "20"}

    assert bfo_url(organization_id=11958267) == (
        "https://bo.nalog.gov.ru/nbo/organizations/11958267/bfo/"
    )
