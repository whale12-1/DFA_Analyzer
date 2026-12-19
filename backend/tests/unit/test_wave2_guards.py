"""Регрессионные юнит-тесты Волны 2: калибровка скоринга, валидация и спираль."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from domain.arbitration import BankCapitalSnapshot, LitigationSnapshot, evaluate_arbitration_risk
from domain.debt_spiral import DfaIssueSnapshot, detect_debt_spiral
from domain.extraction import ExtractedIssueTerms, validate_extracted_terms
from domain.issuer_kind import IssuerKind
from domain.ratings import IssuerRatingSnapshot
from domain.scoring import IssuerProfile, score_issuer
from domain.types import CouponType, ExtractionStatus, RiskLevel, RiskSeverity

TODAY = date(2026, 12, 19)


def test_single_fedresurs_intention_downgraded_for_healthy_bank() -> None:
    snap = LitigationSnapshot(
        as_of_date=TODAY,
        source="fedresurs",
        fedresurs_is_bankrupt=False,
        bankruptcy_cases_active=0,
        fedresurs_debtor_intentions_90d=1,
        fedresurs_last_debtor_intention_date=TODAY - timedelta(days=30),
    )
    sigs = evaluate_arbitration_risk(
        snap,
        kind=IssuerKind.BANK,
        reference_date=TODAY,
        is_healthy_bank=True,
    )
    assert len(sigs) == 1
    assert sigs[0].code == "bankruptcy_intention_recent"
    assert sigs[0].severity is RiskSeverity.MEDIUM


def test_single_fedresurs_intention_stays_high_when_bankrupt_or_multiple() -> None:
    bankrupt = LitigationSnapshot(
        as_of_date=TODAY,
        source="fedresurs",
        fedresurs_is_bankrupt=True,
        fedresurs_status_code="114",
        fedresurs_debtor_intentions_90d=3,
        fedresurs_last_debtor_intention_date=TODAY - timedelta(days=10),
    )
    sigs = evaluate_arbitration_risk(
        bankrupt,
        kind=IssuerKind.CORPORATE,
        reference_date=TODAY,
        has_investment_grade=True,
    )
    assert any(
        s.code == "bankruptcy_status_fedresurs" and s.severity is RiskSeverity.HIGH for s in sigs
    )
    assert any(
        s.code == "bankruptcy_intention_recent" and s.severity is RiskSeverity.HIGH for s in sigs
    )


def test_healthy_bank_cbr_metrics_suppress_routine_spiral() -> None:
    issues = tuple(
        DfaIssueSnapshot(
            external_id=f"GPB-{i}",
            placement_date=date(2026, 1, 1) + timedelta(days=i * 20),
            maturity_date=date(2026, 2, 1) + timedelta(days=i * 20),
            coupon_rate=Decimal("18.0") + Decimal(i),
            coupon_type=CouponType.FIXED,
            is_verified=True,
        )
        for i in range(5)
    )
    profile = IssuerProfile(
        inn="7744001497",
        name='"Газпромбанк" (Акционерное общество)',
        issues=issues,
        bank_metrics=BankCapitalSnapshot(
            report_date=date(2026, 11, 1),
            capital_f123=Decimal("1738300000000"),
            n1_0=Decimal("11.81"),
            total_assets_f806=Decimal("17536200000000"),
        ),
        reference_date=TODAY,
    )
    scoring = score_issuer(profile)
    assert scoring.level is RiskLevel.LOW
    assert any(f.code == "debt_spiral_routine_funding" for f in scoring.factors)


def test_unverified_cfarf_issues_skip_funding_cost_growth() -> None:
    issues = (
        DfaIssueSnapshot(
            external_id="CFARF-1",
            placement_date=date(2024, 10, 2),
            coupon_rate=Decimal("19.00"),
            coupon_type=CouponType.FIXED,
            is_verified=False,
        ),
        DfaIssueSnapshot(
            external_id="CFARF-2",
            placement_date=date(2024, 10, 29),
            coupon_rate=Decimal("21.75"),
            coupon_type=CouponType.FIXED,
            is_verified=False,
        ),
    )
    assessment = detect_debt_spiral(issues, reference_date=TODAY)
    assert "funding_cost_growth" not in assessment.codes


def test_ig_rating_with_single_intention_is_medium_not_high() -> None:
    profile = IssuerProfile(
        inn="0274062111",
        name='ПАО "БАНК УРАЛСИБ"',
        ratings=(
            IssuerRatingSnapshot(
                agency="acra",
                rating="A(RU)",
                outlook="Стабильный",
                rating_date=TODAY,
                is_withdrawn=False,
            ),
        ),
        bank_metrics=BankCapitalSnapshot(
            report_date=date(2026, 11, 1),
            capital_f123=Decimal("113500000000"),
            n1_0=Decimal("14.43"),
        ),
        litigation=LitigationSnapshot(
            as_of_date=TODAY,
            source="fedresurs",
            fedresurs_is_bankrupt=False,
            bankruptcy_cases_active=0,
            fedresurs_debtor_intentions_90d=1,
            fedresurs_last_debtor_intention_date=TODAY - timedelta(days=88),
        ),
        reference_date=TODAY,
    )
    scoring = score_issuer(profile)
    assert scoring.level is RiskLevel.MEDIUM


def test_extraction_rejects_implausible_placement_price() -> None:
    terms = ExtractedIssueTerms(
        document_pages=5,
        document_chars=5000,
        nominal=Decimal("1000"),
        placement_price_percent=Decimal("909.09"),
        coupon_type=CouponType.FIXED,
        coupon_rate=Decimal("20"),
        placement_date=date(2026, 1, 1),
        maturity_date=date(2027, 1, 1),
        payment_dates=(date(2026, 7, 1), date(2027, 1, 1)),
    )
    verdict = validate_extracted_terms(terms)
    assert verdict.status is ExtractionStatus.NEEDS_REVIEW
    assert "placement_price_out_of_range" in verdict.note_codes()
