"""Тесты «светофора» эмитента на данных ГИР БО (домен, без I/O).

Кейсы взяты из живых данных: ООО «Тальвен» (долг кратно превышает капитал и
выручку → `high`), ООО «Технопром» (почти нет долга → `low`), банк без БФО в
ГИР БО (`info`, не `high`) и МСБ без отчётности (`medium`).
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

from domain.debt_spiral import (
    DFA_VOLUME_CODE,
    REFINANCING_CODE,
    SERIAL_CODE,
    DfaIssueSnapshot,
)
from domain.ratios import FinancialYear
from domain.scoring import IssuerProfile, looks_like_bank, score_issuer
from domain.types import CouponType, RiskLevel, RiskSeverity

TALVEN = IssuerProfile(
    inn="9715335241",
    name="ООО «ТАЛЬВЕН»",
    financials=(
        FinancialYear(
            year=2025,
            revenue=Decimal("897385000"),
            net_profit=Decimal("50793000"),
            total_debt=Decimal("6776421000"),
            short_term_debt=Decimal("528407000"),
            long_term_debt=Decimal("6248014000"),
            equity=Decimal("494985000"),
            cash=Decimal("10208000"),
        ),
    ),
)

TECHNOPROM = IssuerProfile(
    inn="7017461443",
    name="ООО «ТЕХНОПРОМ»",
    financials=(
        FinancialYear(
            year=2025,
            revenue=Decimal("2204754000"),
            net_profit=Decimal("192501000"),
            total_debt=Decimal("6995000"),
            short_term_debt=Decimal("6995000"),
            equity=Decimal("250413000"),
            cash=Decimal("9183000"),
        ),
    ),
)

BANK_WITHOUT_GIRBO = IssuerProfile(
    inn="7702045051",
    name="Публичное акционерное общество «МТС-Банк»",
    short_name="МТС Банк",
)

SME_WITHOUT_GIRBO = IssuerProfile(inn="5074092492", name="ООО «ВБ ИНВЕСТ»")


def _code_set(profile: IssuerProfile) -> set[str]:
    """Коды факторов скоринга (для компактных проверок)."""
    return {factor.code for factor in score_issuer(profile).factors}


def test_overleveraged_issuer_is_high_risk() -> None:
    scoring = score_issuer(TALVEN)

    assert scoring.level is RiskLevel.HIGH
    assert {"leverage_critical", "debt_to_revenue_critical"} <= _code_set(TALVEN)
    assert scoring.ratios.debt_to_equity == Decimal("13.6902")
    assert scoring.ratios.debt_to_revenue == Decimal("7.5513")
    assert any("долг/капитал" in text for text in scoring.reason_texts)
    assert scoring.score > 0


def test_low_leverage_issuer_is_low_risk() -> None:
    scoring = score_issuer(TECHNOPROM)

    assert scoring.level is RiskLevel.LOW
    assert scoring.ratios.debt_to_equity == Decimal("0.0279")
    assert scoring.ratios.short_term_debt_share == Decimal("1")
    # Краткосрочного долга много, но он полностью покрыт деньгами — это не риск.
    assert "short_term_debt_pressure" not in _code_set(TECHNOPROM)
    low_factors = [factor for factor in scoring.factors if factor.severity is RiskSeverity.LOW]
    assert low_factors and low_factors[0].code == "financial_health_ok"


def test_bank_without_girbo_is_not_high_risk() -> None:
    scoring = score_issuer(BANK_WITHOUT_GIRBO)

    assert scoring.level is not RiskLevel.HIGH
    bank_factors = [
        factor for factor in scoring.factors if factor.code == "financials_not_disclosed_bank"
    ]
    assert bank_factors
    assert bank_factors[0].severity is RiskSeverity.INFO
    assert "ГИР БО" in bank_factors[0].title


def test_sme_without_girbo_is_medium_risk() -> None:
    scoring = score_issuer(SME_WITHOUT_GIRBO)

    assert scoring.level is RiskLevel.MEDIUM
    assert "financials_missing" in _code_set(SME_WITHOUT_GIRBO)
    assert scoring.ratios.has_data is False


def test_public_issuer_without_girbo_gets_info_not_medium() -> None:
    public = IssuerProfile(
        inn="7703104630",
        name="ПАО АФК «Система»",
        has_moex_bonds=True,
    )

    scoring = score_issuer(public)

    assert scoring.level is RiskLevel.LOW
    assert "financials_not_disclosed_public" in _code_set(public)
    assert "financials_missing" not in _code_set(public)


def test_blank_reporting_row_is_not_negative_equity() -> None:
    """Пустая форма (все строки ``0``/``None``) — это «нет данных», а не ``high``."""
    blank = IssuerProfile(
        inn="1400053993",
        name="ООО «РТИ»",
        financials=(
            FinancialYear(
                year=2025,
                equity=Decimal("0"),
                cash=Decimal("0"),
                total_assets=Decimal("0"),
            ),
        ),
    )

    scoring = score_issuer(blank)

    assert scoring.level is RiskLevel.MEDIUM
    assert scoring.ratios.has_data is False
    assert "negative_equity" not in _code_set(blank)


def test_negative_equity_is_high_risk() -> None:
    profile = IssuerProfile(
        inn="7701234567",
        name="ООО «Минус»",
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("500000000"),
                net_profit=Decimal("10000000"),
                total_debt=Decimal("800000000"),
                equity=Decimal("-50000000"),
            ),
        ),
    )

    scoring = score_issuer(profile)

    assert scoring.level is RiskLevel.HIGH
    assert scoring.ratios.negative_equity is True
    assert scoring.ratios.debt_to_equity is None
    assert "negative_equity" in _code_set(profile)


def test_material_loss_with_high_debt_is_high_risk() -> None:
    profile = IssuerProfile(
        inn="7701234568",
        name="ООО «Убыточный»",
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("780000000"),
                net_profit=Decimal("-95000000"),
                total_debt=Decimal("1400000000"),
                equity=Decimal("3000000000"),
            ),
        ),
    )

    scoring = score_issuer(profile)

    assert scoring.level is RiskLevel.HIGH
    assert {"net_loss", "loss_with_high_debt"} <= _code_set(profile)
    assert any("Крупный убыток" in text for text in scoring.reason_texts)


def test_revenue_drop_is_medium_risk() -> None:
    profile = IssuerProfile(
        inn="7701234569",
        name="ООО «Падение»",
        financials=(
            FinancialYear(year=2024, revenue=Decimal("1000000000"), net_profit=Decimal("50000000")),
            FinancialYear(year=2025, revenue=Decimal("750000000"), net_profit=Decimal("40000000")),
        ),
    )

    scoring = score_issuer(profile)

    assert scoring.level is RiskLevel.MEDIUM
    assert scoring.ratios.revenue_yoy_percent == Decimal("-25")
    assert "revenue_drop" in _code_set(profile)


def test_short_term_debt_pressure_is_medium_risk() -> None:
    profile = IssuerProfile(
        inn="7701234570",
        name="ООО «Короткий долг»",
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("5000000000"),
                net_profit=Decimal("100000000"),
                total_debt=Decimal("1000000000"),
                short_term_debt=Decimal("900000000"),
                equity=Decimal("10000000000"),
                cash=Decimal("100000000"),
            ),
        ),
    )

    scoring = score_issuer(profile)

    assert scoring.level is RiskLevel.MEDIUM
    assert "short_term_debt_pressure" in _code_set(profile)


def test_related_refinancing_signals_are_not_double_counted() -> None:
    """Рефинансирование встык + серийность — один рисунок рефинансирования.

    Два связанных сигнала не превращаются в «сочетание спирали» (``high``):
    без подтверждённого давления рефинансирования они остаются ``info``.
    """
    profile = IssuerProfile(
        inn="7701234571",
        name="ООО «Спираль»",
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("1000000000"),
                net_profit=Decimal("100000000"),
                total_debt=Decimal("10000000"),
                equity=Decimal("1000000000"),
            ),
        ),
        issues=(
            DfaIssueSnapshot(
                external_id="A",
                placement_date=date(2026, 1, 10),
                maturity_date=date(2026, 2, 5),
                issue_volume=Decimal("10000000"),
                coupon_rate=Decimal("16"),
                coupon_type=CouponType.FIXED,
            ),
            DfaIssueSnapshot(
                external_id="B",
                placement_date=date(2026, 2, 20),
                maturity_date=date(2026, 6, 10),
                issue_volume=Decimal("10000000"),
                coupon_rate=Decimal("16"),
                coupon_type=CouponType.FIXED,
            ),
            DfaIssueSnapshot(
                external_id="C",
                placement_date=date(2026, 7, 5),
                maturity_date=date(2027, 7, 5),
                issue_volume=Decimal("10000000"),
                coupon_rate=Decimal("16"),
                coupon_type=CouponType.FIXED,
            ),
        ),
        reference_date=date(2026, 12, 10),
    )

    scoring = score_issuer(profile)
    codes = _code_set(profile)

    assert {REFINANCING_CODE, SERIAL_CODE} <= codes
    assert DFA_VOLUME_CODE not in codes
    # Один и тот же риск (рисунок рефинансирования) не засчитан дважды.
    assert "debt_spiral_combination" not in codes
    assert scoring.level is RiskLevel.LOW
    assert scoring.debt_spiral.signal_count >= 2


def test_credit_rating_is_informational_only() -> None:
    profile = IssuerProfile(
        inn="8401005730",
        name="ПАО «ГМК «Норильский никель»",
        credit_rating="ruAA+",
        financials=(
            FinancialYear(
                year=2024,
                revenue=Decimal("1180000000000"),
                net_profit=Decimal("178000000000"),
                total_debt=Decimal("640000000000"),
                equity=Decimal("780000000000"),
            ),
        ),
    )

    scoring = score_issuer(profile)

    assert scoring.level is RiskLevel.LOW
    rating_factors = [factor for factor in scoring.factors if factor.code == "credit_rating"]
    assert rating_factors
    assert rating_factors[0].severity is RiskSeverity.INFO


def test_payload_is_jsonb_ready() -> None:
    payload = score_issuer(TALVEN).as_payload()

    assert payload
    first = payload[0]
    assert {"code", "severity", "title", "detail", "text", "points"} <= set(first)
    assert first["severity"] == "high"
    assert isinstance(json.dumps(payload, ensure_ascii=False), str)


def test_scoring_is_deterministic() -> None:
    assert score_issuer(TALVEN) == score_issuer(TALVEN)


def test_looks_like_bank_recognises_credit_institutions() -> None:
    assert looks_like_bank("Публичное акционерное общество «МТС-Банк»", "МТС Банк") is True
    assert looks_like_bank("Акционерное общество «Акционерный Банк «РОССИЯ»»", "АО «АБ «РОССИЯ»»")
    assert looks_like_bank("ООО «ВБ ИНВЕСТ»") is False
    assert looks_like_bank("АО «МЕДБЭНК»") is False
