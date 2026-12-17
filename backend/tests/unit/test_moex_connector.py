"""Тесты разбора ответов MOEX ISS и оценки ликвидности (фикстуры — реальные)."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from db.models.issuer import Issuer
from domain.types import LiquidityTier
from ingestion.moex import (
    MoexParseError,
    bond_detail_url,
    is_plausible_ytm,
    issuer_search_queries,
    liquidity_tier,
    parse_bond_detail,
    parse_securities_search,
    parse_zcyc,
    securities_search_url,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _json_fixture(name: str) -> dict[str, object]:
    payload = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    return payload


def test_parse_securities_search_extracts_issuer_inn() -> None:
    refs = parse_securities_search(_json_fixture("moex_securities_search.json"))

    assert len(refs) == 7
    own = [ref for ref in refs if ref.emitent_inn == "3528000597"]
    assert len(own) == 6
    assert any(ref.is_traded for ref in own)
    traded = next(ref for ref in own if ref.is_traded)
    assert traded.secid == "RU000A10FPA5"
    assert traded.primary_boardid == "TQCB"


def test_parse_securities_search_rejects_payload_without_block() -> None:
    with pytest.raises(MoexParseError):
        parse_securities_search({"foo": {"columns": [], "data": []}})


def test_parse_bond_detail_prefers_market_yield() -> None:
    """`YIELD` приоритетнее `marketdata_yields.effectiveyield` (тот бывает мусорным)."""
    quote = parse_bond_detail(_json_fixture("moex_bond_detail.json"))

    assert quote is not None
    assert quote.secid == "RU000A10FPA5"
    assert quote.ytm_percent == Decimal("16.2")
    assert quote.maturity_date == date(2028, 7, 6)
    assert quote.num_trades == 16
    assert quote.turnover_rub == Decimal("72173")
    assert quote.is_traded is True
    assert quote.board_id == "TQCB"


def test_parse_bond_detail_returns_none_without_securities_block() -> None:
    assert parse_bond_detail({"marketdata": {"columns": [], "data": []}}) is None


def test_parse_zcyc_reads_all_tenors() -> None:
    points = parse_zcyc(_json_fixture("moex_zcyc.json"))

    assert len(points) == 11
    assert points[0].curve_date == date(2026, 12, 9)
    assert points[0].tenor_years == Decimal("0.25")
    assert points[-1].tenor_years == Decimal("20")
    assert all(point.ytm_percent > Decimal("10") for point in points)


def test_parse_zcyc_rejects_empty_curve() -> None:
    with pytest.raises(MoexParseError):
        parse_zcyc({"yearyields": {"columns": ["tradedate"], "data": []}})


@pytest.mark.parametrize(
    ("turnover", "trades", "expected"),
    [
        (Decimal("48200000"), 312, LiquidityTier.HIGH),
        (Decimal("50000"), 150, LiquidityTier.HIGH),
        (Decimal("4300000"), 42, LiquidityTier.MEDIUM),
        (Decimal("100000"), 12, LiquidityTier.MEDIUM),
        (Decimal("72173"), 16, LiquidityTier.MEDIUM),
        (Decimal("1000"), 1, LiquidityTier.LOW),
        (None, None, LiquidityTier.LOW),
    ],
)
def test_liquidity_tier_thresholds(
    turnover: Decimal | None, trades: int | None, expected: LiquidityTier
) -> None:
    assert liquidity_tier(turnover_rub=turnover, num_trades=trades) is expected


def test_issuer_search_queries_deduplicates_names() -> None:
    issuer = Issuer(inn="3528000597", name="ПАО «Северсталь»", short_name="Северсталь")

    assert issuer_search_queries(issuer) == ("Северсталь", "ПАО «Северсталь»")


def test_issuer_search_queries_without_short_name() -> None:
    issuer = Issuer(inn="3528000597", name="ПАО «Северсталь»", short_name=None)

    # Последний вариант — нормализованное название (fallback для аббревиатур).
    assert issuer_search_queries(issuer) == ("ПАО «Северсталь»", "северсталь")


def test_issuer_search_queries_adds_normalized_acronym() -> None:
    issuer = Issuer(
        inn="7831000122",
        name="Акционерное общество «Акционерный Банк «РОССИЯ»",
        short_name="АО «АБ «РОССИЯ»",
    )

    assert issuer_search_queries(issuer) == (
        "АО «АБ «РОССИЯ»",
        "Акционерное общество «Акционерный Банк «РОССИЯ»",
        "аб россия",
    )


def test_urls_point_to_iss_endpoints() -> None:
    url, params = securities_search_url(issuer_query="Северсталь", limit=10)
    assert url.endswith("/securities.json")
    assert params["group_by_filter"] == "stock_bonds"
    assert params["limit"] == "10"

    url, params = bond_detail_url(secid="RU000A10FPA5")
    assert url.endswith("/engines/stock/markets/bonds/securities/RU000A10FPA5.json")
    assert params["iss.meta"] == "off"


def test_ytm_plausibility_guard_rejects_garbage_ytm() -> None:
    # MOEX ISS отдаёт 200–1000%+ у амортизируемых/структурных бумаг — это
    # «мусор», а не доходность, и в бенчмарки/спреды он попадать не должен.
    assert is_plausible_ytm(Decimal("14.5")) is True
    assert is_plausible_ytm(Decimal("819.32")) is False
    assert is_plausible_ytm(Decimal("10343.1055")) is False
    assert is_plausible_ytm(Decimal("0")) is False
    assert is_plausible_ytm(Decimal("-5")) is False
    assert is_plausible_ytm(None) is False


def test_ytm_plausibility_uses_key_rate_corridor() -> None:
    """Верхний порог — ключевая ставка + 30 п.п. (не ниже 40%), без КС — 50%."""
    key_rate = Decimal("14")
    assert is_plausible_ytm(Decimal("43.09"), key_rate_percent=key_rate) is True
    assert is_plausible_ytm(Decimal("44"), key_rate_percent=key_rate) is True
    assert is_plausible_ytm(Decimal("45"), key_rate_percent=key_rate) is False
    assert is_plausible_ytm(Decimal("75.83"), key_rate_percent=key_rate) is False
    # Без известной ключевой ставки действует резервный предел 50%.
    assert is_plausible_ytm(Decimal("45")) is True
    assert is_plausible_ytm(Decimal("55")) is False
