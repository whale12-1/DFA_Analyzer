"""Тесты объяснимого риск-скоринга."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.scoring import (
    IssueRiskInput,
    IssuerRiskInput,
    assess_issuer_risk,
    assess_risk,
    normalize_rating,
    rating_base_score,
)
from domain.types import CouponType, RiskLevel, ValidationStatus

STRONG_ISSUER = IssuerRiskInput(
    inn="8401005730",
    name="Норникель",
    credit_rating="ruAA+",
    revenue=Decimal("1180000000000"),
    net_profit=Decimal("178000000000"),
    total_debt=Decimal("640000000000"),
    equity=Decimal("780000000000"),
    active_lawsuits_sum=Decimal("1450000000"),
)


def test_strong_issuer_is_low_risk() -> None:
    assessment = assess_issuer_risk(STRONG_ISSUER)
    assert assessment.level is RiskLevel.LOW
    assert assessment.score < 25


def test_issuer_without_rating_is_riskier() -> None:
    no_rating = IssuerRiskInput(inn="7701234560", credit_rating=None)
    assert assess_issuer_risk(no_rating).score > assess_issuer_risk(STRONG_ISSUER).score


def test_loss_making_small_company_is_high_risk() -> None:
    weak = IssuerRiskInput(
        inn="7701234560",
        credit_rating=None,
        revenue=Decimal("780000000"),
        net_profit=Decimal("-95000000"),
        total_debt=Decimal("1240000000"),
        equity=Decimal("140000000"),
        active_lawsuits_sum=Decimal("210000000"),
    )
    assessment = assess_issuer_risk(weak)
    assert assessment.level is RiskLevel.HIGH
    assert assessment.score >= 55


def test_issue_factors_increase_risk_and_are_explained() -> None:
    issue = IssueRiskInput(
        coupon_type=CouponType.FLOATER,
        issue_volume=Decimal("120000000"),
        maturity_date=date(2030, 1, 1),
        is_qualified_only=True,
        has_call_option=True,
        validation_status=ValidationStatus.REQUIRES_REVIEW,
        spread_to_benchmark_bps=None,
    )
    base = assess_risk(STRONG_ISSUER)
    with_issue = assess_risk(STRONG_ISSUER, issue, reference_date=date(2026, 1, 1))
    assert with_issue.score > base.score
    assert len(with_issue.reasons) > len(base.reasons)
    assert with_issue.reasons[0].points > 0
    assert all(reason.text for reason in with_issue.reasons)


def test_assessment_is_deterministic() -> None:
    first = assess_issuer_risk(STRONG_ISSUER)
    second = assess_issuer_risk(STRONG_ISSUER)
    assert first == second


def test_missing_financials_adds_reason() -> None:
    assessment = assess_issuer_risk(IssuerRiskInput(inn="8401005730", credit_rating="ruAA+"))
    assert any("ГИР БО" in reason.text for reason in assessment.reasons)


def test_rating_normalization_and_scoring() -> None:
    assert normalize_rating("ruAA+ (АКРА)") == "AA"
    assert rating_base_score("ruAA+") == 8
    assert rating_base_score("ruBBB-") == 32
    assert rating_base_score("AAA(RU)") == 0
    assert rating_base_score(None) is None
    assert rating_base_score("мусор") is None


def test_reason_texts_include_points() -> None:
    texts = assess_issuer_risk(STRONG_ISSUER).reason_texts
    assert all("(+" in text for text in texts)
