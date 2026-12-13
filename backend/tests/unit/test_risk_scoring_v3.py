"""Скоринг v3: рисунок фондирования не повышает риск сильному эмитенту.

Проверяется главное требование этапа: рефинансирование встык, серийные займы и
рост стоимости фондирования фиксируются как наблюдаемые факты с параметрами,
но не поднимают «светофор» эмитенту с инвестиционным рейтингом, сильным
покрытием долга или крупным здоровым бизнесом. Штраф остаётся для эмитента
без рейтинга и с подтверждённым давлением рефинансирования.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.debt_spiral import (
    FUNDING_COST_CODE,
    REFINANCING_CODE,
    SERIAL_CODE,
    DfaIssueSnapshot,
)
from domain.ratings import IssuerRatingSnapshot
from domain.ratios import FinancialYear
from domain.scoring import IssuerProfile, RiskFactor, score_issuer
from domain.types import CouponType, RiskLevel, RiskSeverity

REFERENCE_DATE = date(2026, 12, 10)

#: Рефинансирование встык + серия + рост ставки: OLD погашается 15.01.2026,
#: NEW размещается 20.01.2026 (разрыв 5 дней), ставка +300 б.п.
BACK_TO_BACK_ISSUES = (
    DfaIssueSnapshot(
        external_id="OLD",
        placement_date=date(2025, 1, 15),
        maturity_date=date(2026, 1, 15),
        issue_volume=Decimal("30000000"),
        coupon_rate=Decimal("13"),
        coupon_type=CouponType.FIXED,
    ),
    DfaIssueSnapshot(
        external_id="NEW",
        placement_date=date(2026, 1, 20),
        maturity_date=date(2027, 1, 20),
        issue_volume=Decimal("30000000"),
        coupon_rate=Decimal("16"),
        coupon_type=CouponType.FIXED,
    ),
    DfaIssueSnapshot(
        external_id="NEW-2",
        placement_date=date(2026, 5, 20),
        maturity_date=date(2027, 5, 20),
        issue_volume=Decimal("30000000"),
        coupon_rate=Decimal("16"),
        coupon_type=CouponType.FIXED,
    ),
    DfaIssueSnapshot(
        external_id="NEW-3",
        placement_date=date(2026, 9, 20),
        maturity_date=date(2027, 9, 20),
        issue_volume=Decimal("30000000"),
        coupon_rate=Decimal("16"),
        coupon_type=CouponType.FIXED,
    ),
)


def _factor(profile: IssuerProfile, code: str) -> RiskFactor | None:
    """Фактор по коду (``None`` — фактора нет)."""
    for factor in score_issuer(profile).factors:
        if factor.code == code:
            return factor
    return None


def test_investment_grade_back_to_back_is_observation_not_risk() -> None:
    """AAA + рефинансирование встык + рост ставки: всё info, уровень low."""
    profile = IssuerProfile(
        inn="7710140679",
        name='АО "ТБАНК"',
        short_name="Т-Банк",
        ratings=(IssuerRatingSnapshot(agency="raexpert", rating="ruAAA", outlook="Стабильный"),),
        issues=BACK_TO_BACK_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)

    refinancing = _factor(profile, REFINANCING_CODE)
    assert refinancing is not None
    assert refinancing.severity is RiskSeverity.INFO
    assert refinancing.params is not None
    assert refinancing.params["gap_days"] == 5
    funding = _factor(profile, FUNDING_COST_CODE)
    assert funding is not None
    assert funding.severity is RiskSeverity.INFO
    serial = _factor(profile, SERIAL_CODE)
    assert serial is not None
    assert serial.severity is RiskSeverity.INFO
    assert scoring.level is RiskLevel.LOW
    assert scoring.score == 0


def test_large_healthy_unrated_issuer_is_not_penalized_for_frequency() -> None:
    """Выручка 50 млрд, умеренный долг и прибыль: регулярные выпуски — info."""
    profile = IssuerProfile(
        inn="7707083893",
        name="ПАО «Крупный эмитент»",
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("50000000000"),
                net_profit=Decimal("5000000000"),
                total_debt=Decimal("10000000000"),
                short_term_debt=Decimal("1000000000"),
                equity=Decimal("50000000000"),
                cash=Decimal("5000000000"),
            ),
        ),
        issues=BACK_TO_BACK_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)

    refinancing = _factor(profile, REFINANCING_CODE)
    assert refinancing is not None
    assert refinancing.severity is RiskSeverity.INFO
    serial = _factor(profile, SERIAL_CODE)
    assert serial is not None
    assert serial.severity is RiskSeverity.INFO
    assert scoring.level is RiskLevel.LOW


def test_unrated_back_to_back_with_short_term_pressure_is_penalized() -> None:
    """Без рейтинга + краткосрочный долг не покрыт: рефинансирование — medium+."""
    profile = IssuerProfile(
        inn="7701234609",
        name="ООО «Стыковое фондирование»",
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("1000000000"),
                net_profit=Decimal("100000000"),
                total_debt=Decimal("1000000000"),
                short_term_debt=Decimal("900000000"),
                equity=Decimal("2000000000"),
                cash=Decimal("100000000"),
            ),
        ),
        issues=BACK_TO_BACK_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)

    refinancing = _factor(profile, REFINANCING_CODE)
    assert refinancing is not None
    assert refinancing.severity is RiskSeverity.MEDIUM
    assert "риск рефинансирования" in refinancing.detail
    assert scoring.level in {RiskLevel.MEDIUM, RiskLevel.HIGH}


def test_signal_params_are_json_friendly() -> None:
    """Параметры факта содержат выпуски, даты и разрыв — без доменных объектов."""
    profile = IssuerProfile(
        inn="7701234610",
        name="ООО «Параметры»",
        issues=BACK_TO_BACK_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    factor = _factor(profile, REFINANCING_CODE)

    assert factor is not None and factor.params is not None
    assert factor.params["current_issue"] == "NEW"
    assert factor.params["previous_issue"] == "OLD"
    assert isinstance(factor.params["gap_days"], int)
    assert isinstance(factor.params["current_placement_date"], str)
