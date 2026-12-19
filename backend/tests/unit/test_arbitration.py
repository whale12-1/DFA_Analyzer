"""Юнит-тесты мониторинга арбитражных исков, банкротств, Федресурса и Checko."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest

from domain.arbitration import (
    BankCapitalSnapshot,
    LitigationSnapshot,
    evaluate_arbitration_risk,
)
from domain.issuer_kind import IssuerKind
from domain.ratings import IssuerRatingSnapshot
from domain.scoring import IssuerProfile, score_issuer
from domain.types import RiskLevel, RiskSeverity
from ingestion.checko import CheckoClient, parse_legal_cases_aggregate
from ingestion.fedresurs import (
    is_bankrupt_status,
    is_debtor_intention_message,
    parse_company_search_guid,
)
from ingestion.http import HttpSettings, MarketHttpClient, MarketHttpError, redact_url
from scripts.sync_arbitration import issuer_priority_tier

TODAY = date(2026, 12, 18)


def test_small_base_and_zero_baseline_do_not_false_positive() -> None:
    snap = LitigationSnapshot(
        as_of_date=TODAY,
        source="checko",
        def_count_90d=1,
        def_sum_90d=Decimal("50000"),
        def_count_prev_365d=0,
        def_sum_prev_365d=Decimal("0"),
        def_active_count=1,
        def_active_sum=Decimal("50000"),
    )
    signals = evaluate_arbitration_risk(
        snap,
        kind=IssuerKind.CORPORATE,
        reference_date=TODAY,
        revenue=Decimal("500000000"),
        equity=Decimal("100000000"),
    )
    assert signals == []


def test_corporate_active_lawsuit_materiality_floor() -> None:
    # Реальный кейс ООО «ВПЕРЕД» (1655476635): иск 67 969 ₽ при тонком капитале 520 тыс. ₽
    # давал 13.1% капитала — не должен триггерить arbitration_active_medium ниже 1 млн ₽.
    small_claim = LitigationSnapshot(
        as_of_date=TODAY,
        source="merged",
        def_active_count=1,
        def_active_sum=Decimal("67969"),
    )
    assert (
        evaluate_arbitration_risk(
            small_claim,
            kind=IssuerKind.CORPORATE,
            reference_date=TODAY,
            revenue=Decimal("30000000"),
            equity=Decimal("520000"),
        )
        == []
    )

    # От 1 млн ₽ при доле > 10% капитала сигнал срабатывает штатно.
    material_claim = LitigationSnapshot(
        as_of_date=TODAY,
        source="merged",
        def_active_count=1,
        def_active_sum=Decimal("1000000"),
    )
    sigs = evaluate_arbitration_risk(
        material_claim,
        kind=IssuerKind.CORPORATE,
        reference_date=TODAY,
        revenue=Decimal("100000000"),
        equity=Decimal("5000000"),
    )
    assert any(
        s.code == "arbitration_active_medium" and s.severity is RiskSeverity.MEDIUM for s in sigs
    )


def test_corporate_acceleration_and_zero_baseline_material() -> None:
    # Ускорение >= 3x при доле >= 5% выручки → HIGH
    accel = LitigationSnapshot(
        as_of_date=TODAY,
        source="checko",
        def_count_90d=5,
        def_sum_90d=Decimal("60000000"),
        def_count_prev_365d=4,
        def_sum_prev_365d=Decimal("60000000"),  # квартальная база 15 млн → 4x!
    )
    sig_accel = evaluate_arbitration_risk(
        accel,
        kind=IssuerKind.CORPORATE,
        reference_date=TODAY,
        revenue=Decimal("1000000000"),
        equity=Decimal("300000000"),
    )
    assert any(
        s.code == "arbitration_acceleration_high" and s.severity is RiskSeverity.HIGH
        for s in sig_accel
    )

    # Нулевая база + материальный всплеск → MEDIUM (без деления на ноль)
    zero_base = LitigationSnapshot(
        as_of_date=TODAY,
        source="checko",
        def_count_90d=4,
        def_sum_90d=Decimal("60000000"),
        def_count_prev_365d=0,
        def_sum_prev_365d=Decimal("0"),
    )
    sig_zero = evaluate_arbitration_risk(
        zero_base,
        kind=IssuerKind.CORPORATE,
        reference_date=TODAY,
        revenue=Decimal("1000000000"),
        equity=Decimal("300000000"),
    )
    assert any(
        s.code == "arbitration_acceleration_medium" and s.severity is RiskSeverity.MEDIUM
        for s in sig_zero
    )


def test_large_bank_ignores_routine_retail_lawsuits() -> None:
    bank_metrics = BankCapitalSnapshot(
        report_date=date(2026, 11, 1),
        capital_f123=Decimal("500000000000"),  # 500 млрд ₽ капитала
        n1_0=Decimal("12.50"),
    )
    # 500 розничных исков на 200 млн ₽ = 0.04% капитала → нет тревоги!
    snap = LitigationSnapshot(
        as_of_date=TODAY,
        source="checko",
        def_count_90d=500,
        def_sum_90d=Decimal("200000000"),
        def_count_prev_365d=1600,
        def_sum_prev_365d=Decimal("700000000"),
    )
    assert (
        evaluate_arbitration_risk(
            snap,
            kind=IssuerKind.BANK,
            reference_date=TODAY,
            bank_metrics=bank_metrics,
        )
        == []
    )
    # Без капитала ЦБ РФ → честный data_gap (INFO)
    gap = evaluate_arbitration_risk(
        snap,
        kind=IssuerKind.BANK,
        reference_date=TODAY,
        bank_metrics=None,
    )
    assert len(gap) == 1
    assert gap[0].severity is RiskSeverity.INFO
    assert gap[0].code == "arbitration_bank_data_gap"


def test_bankruptcy_stop_factor_is_not_suppressed_by_aaa_rating() -> None:
    profile = IssuerProfile(
        inn="7707083893",
        name="ПАО Тест Банк",
        ratings=(
            IssuerRatingSnapshot(
                agency="acra",
                rating="AAA(RU)",
                outlook="Стабильный",
                rating_date=TODAY,
                is_withdrawn=False,
            ),
        ),
        litigation=LitigationSnapshot(
            as_of_date=TODAY,
            source="fedresurs",
            fedresurs_status_code="117",
            fedresurs_is_bankrupt=True,
        ),
        reference_date=TODAY,
    )
    scoring = score_issuer(profile)
    assert scoring.level is RiskLevel.HIGH
    assert any(
        f.code == "bankruptcy_status_fedresurs" and f.severity is RiskSeverity.HIGH
        for f in scoring.factors
    )


def test_fedresurs_intention_recency_buckets() -> None:
    # 30 дней → HIGH, 200 дней → MEDIUM, 675 дней (кейс ИП Фадеева от 2025-02-11) → INFO
    for days_ago, expected in [
        (30, RiskSeverity.HIGH),
        (200, RiskSeverity.MEDIUM),
        (675, RiskSeverity.INFO),
    ]:
        from datetime import timedelta

        snap = LitigationSnapshot(
            as_of_date=TODAY,
            source="fedresurs",
            fedresurs_last_debtor_intention_date=TODAY - timedelta(days=days_ago),
        )
        sigs = evaluate_arbitration_risk(snap, kind=IssuerKind.CORPORATE, reference_date=TODAY)
        assert len(sigs) == 1
        assert sigs[0].severity is expected


def test_fedresurs_rejects_creditor_role_false_positive() -> None:
    # Реальный паттерн: ПАО Сбербанк (7707083893) публикует намерение против ИП (633007517889).
    msg = {
        "messageType": "CreditorIntentionGoToCourt",
        "datePublish": "2025-02-11T12:00:00",
        "publisher": {"inn": "7707083893", "name": "ПАО СБЕРБАНК"},
        "content": {"debtor": {"inn": "633007517889", "fio": "ФАДЕЕВ ЛЕОНИД АНАТОЛЬЕВИЧ"}},
    }
    # Для Сбербанка (кредитор) → None!
    assert is_debtor_intention_message(msg, issuer_inn="7707083893") is None
    # Для ИП Фадеева (должник) → дата публикации!
    assert is_debtor_intention_message(msg, issuer_inn="633007517889") == date(2025, 2, 11)

    assert is_bankrupt_status("117", "Конкурсное производство") is True
    assert is_bankrupt_status("101", "Действующее") is False
    assert (
        parse_company_search_guid(
            {"pageData": [{"inn": "7707083893", "guid": "abc-123"}]},
            inn="7707083893",
        )
        == "abc-123"
    )


async def test_checko_client_aggregates_and_skips_without_key() -> None:
    assert parse_legal_cases_aggregate(
        {
            "company": {"ИНН": "7700000001"},
            "data": {"ЗапВсего": 12, "ОбщСуммИск": 15450000.500004, "Записи": []},
            "meta": {"status": "ok", "today_request_count": 7, "balance": 0.0},
        }
    ) == parse_legal_cases_aggregate(
        {
            "ЗапВсего": "12",
            "ОбщСуммИск": "15450000.50",
            "meta": {"status": "ok", "today_request_count": 7},
        }
    )
    calls = 0
    bankruptcy_roles: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.params.get("key") == "SECRET"
        if request.url.params.get("type") == "Б":
            bankruptcy_roles.append(request.url.params.get("role"))
            return httpx.Response(
                200,
                json={
                    "company": {"ИНН": "7707083893"},
                    "data": {"ЗапВсего": 0, "ОбщСуммИск": 0.0, "Записи": []},
                    "meta": {"status": "ok", "today_request_count": calls, "balance": 0.0},
                },
            )
        return httpx.Response(
            200,
            json={
                "company": {"ИНН": "7707083893"},
                "data": {"ЗапВсего": 4, "ОбщСуммИск": 25000000.000002, "Записи": []},
                "meta": {"status": "ok", "today_request_count": calls, "balance": 0.0},
            },
        )

    transport = httpx.MockTransport(handler)
    async with MarketHttpClient(HttpSettings(max_retries=1), transport=transport) as http:
        no_key = CheckoClient(http, api_key=None, daily_budget=90)
        assert no_key.enabled is False
        assert await no_key.fetch_issuer_litigation(inn="7707083893", as_of=TODAY) is None
        assert calls == 0

        with_key = CheckoClient(http, api_key="SECRET", daily_budget=90, pause_seconds=0.0)
        res = await with_key.fetch_issuer_litigation(
            inn="7707083893",
            as_of=TODAY,
            claim_amount_from=Decimal("50000000"),
        )
        assert res is not None
        assert res.requests_used == 5
        assert res.def_count_90d == 4
        assert res.def_sum_90d == Decimal("25000000.00")
        assert res.bankruptcy_cases_active == 0
        assert bankruptcy_roles == ["defendant"]
        assert with_key.server_today_request_count == 5
        assert with_key.remaining_budget == 85


async def test_checko_meta_error_and_server_budget_cap() -> None:
    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"data": {}, "meta": {"status": "error", "message": "limit exceeded"}},
        )

    async with MarketHttpClient(
        HttpSettings(max_retries=1), transport=httpx.MockTransport(error_handler)
    ) as http:
        client = CheckoClient(http, api_key="SECRET", daily_budget=90, pause_seconds=0.0)
        assert await client.fetch_issuer_litigation(inn="7707083893", as_of=TODAY) is None
        assert client.requests_used == 1

    def high_count_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {"ЗапВсего": 0, "ОбщСуммИск": 0.0},
                "meta": {"status": "ok", "today_request_count": 88, "balance": 0.0},
            },
        )

    async with MarketHttpClient(
        HttpSettings(max_retries=1), transport=httpx.MockTransport(high_count_handler)
    ) as http:
        client = CheckoClient(http, api_key="SECRET", daily_budget=90, pause_seconds=0.0)
        # Серверный счётчик 88 -> остаток 2 < 4 -> обрыв после 1 пробного запроса.
        assert await client.fetch_issuer_litigation(inn="7707083893", as_of=TODAY) is None
        assert client.requests_used == 1
        assert client.remaining_budget == 2
        assert await client.fetch_issuer_litigation(inn="7707083893", as_of=TODAY) is None
        assert client.requests_used == 1


async def test_market_http_redacts_api_keys_in_errors() -> None:
    raw = "https://api.checko.ru/v2/legal-cases?key=TOPSECRET123&inn=7707083893&role=defendant"
    redacted = redact_url(raw)
    assert "TOPSECRET123" not in redacted
    assert "key=%2A%2A%2A" in redacted or "key=***" in redacted
    assert "inn=7707083893" in redacted

    def unauthorized(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="denied")

    async with MarketHttpClient(
        HttpSettings(max_retries=1), transport=httpx.MockTransport(unauthorized)
    ) as http:
        with pytest.raises(MarketHttpError) as exc_info:
            await http.get_text(raw)
        assert "TOPSECRET123" not in str(exc_info.value)


def test_sync_arbitration_priority_tiers() -> None:
    active_non_ig = issuer_priority_tier(
        kind=IssuerKind.CORPORATE, active_issues=2, has_investment_grade=False
    )
    active_ig = issuer_priority_tier(
        kind=IssuerKind.CORPORATE, active_issues=2, has_investment_grade=True
    )
    inactive_non_ig = issuer_priority_tier(
        kind=IssuerKind.CORPORATE, active_issues=0, has_investment_grade=False
    )
    bank = issuer_priority_tier(kind=IssuerKind.BANK, active_issues=50, has_investment_grade=False)
    assert active_non_ig < active_ig < inactive_non_ig < bank
