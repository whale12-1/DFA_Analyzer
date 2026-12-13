"""Тесты скоринга рисков v2: серийность, покрытие долга и рыночный G-spread.

Проверяется главное изменение этапа 5.1: сам факт частых выпусков не наказывает
крупного регулярного эмитента с инвестиционным рейтингом или сильным покрытием
долга; штраф включается только в связке с давлением рефинансирования.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.debt_spiral import SERIAL_CODE, DfaIssueSnapshot
from domain.ratings import IssuerRatingSnapshot
from domain.ratios import FinancialYear
from domain.scoring import IssuerProfile, score_issuer
from domain.types import CouponType, RiskLevel, RiskSeverity

REFERENCE_DATE = date(2026, 12, 10)

#: Три выпуска за 12 месяцев без рефинансирования встык и без роста ставки.
SERIAL_ONLY_ISSUES = (
    DfaIssueSnapshot(
        external_id="SER-1",
        placement_date=date(2026, 1, 15),
        maturity_date=date(2027, 1, 15),
        issue_volume=Decimal("30000000"),
        coupon_rate=Decimal("16"),
        coupon_type=CouponType.FIXED,
    ),
    DfaIssueSnapshot(
        external_id="SER-2",
        placement_date=date(2026, 5, 15),
        maturity_date=date(2027, 5, 15),
        issue_volume=Decimal("30000000"),
        coupon_rate=Decimal("16"),
        coupon_type=CouponType.FIXED,
    ),
    DfaIssueSnapshot(
        external_id="SER-3",
        placement_date=date(2026, 9, 15),
        maturity_date=date(2027, 9, 15),
        issue_volume=Decimal("30000000"),
        coupon_rate=Decimal("16"),
        coupon_type=CouponType.FIXED,
    ),
)


def _severity(profile: IssuerProfile, code: str) -> RiskSeverity | None:
    """Серьёзность фактора по коду (``None`` — фактора нет)."""
    for factor in score_issuer(profile).factors:
        if factor.code == code:
            return factor.severity
    return None


def test_prime_rated_serial_issues_are_not_penalized() -> None:
    """ruAAA + частые выпуски: серийность — info, а не штраф."""
    profile = IssuerProfile(
        inn="7702070139",
        name="БАНК ВТБ (ПАО)",
        short_name="ВТБ",
        ratings=(IssuerRatingSnapshot(agency="raexpert", rating="ruAAA", outlook="Стабильный"),),
        issues=SERIAL_ONLY_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)

    assert _severity(profile, SERIAL_CODE) is RiskSeverity.INFO
    assert scoring.level is RiskLevel.LOW


def test_unrated_serial_issues_with_short_term_debt_are_penalized() -> None:
    """Без рейтинга + краткосрочный долг не покрыт деньгами → штраф medium."""
    profile = IssuerProfile(
        inn="7701234601",
        name="ООО «Короткое фондирование»",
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
        issues=SERIAL_ONLY_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)

    assert _severity(profile, SERIAL_CODE) is RiskSeverity.MEDIUM
    assert scoring.level is RiskLevel.MEDIUM
    serial = next(f for f in scoring.factors if f.code == SERIAL_CODE)
    assert "риск рефинансирования" in serial.detail
    assert "краткосрочного долга" in serial.detail


def test_serial_issues_without_pressure_are_informational() -> None:
    """Частые выпуски, ликвидный рынок и деньги > краткосрочный долг — без штрафа."""
    profile = IssuerProfile(
        inn="7701234602",
        name="ООО «Регулярный эмитент»",
        has_moex_bonds=True,
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("1000000000"),
                net_profit=Decimal("200000000"),
                total_debt=Decimal("100000000"),
                short_term_debt=Decimal("20000000"),
                equity=Decimal("2000000000"),
                cash=Decimal("100000000"),
            ),
        ),
        issues=SERIAL_ONLY_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)

    assert _severity(profile, SERIAL_CODE) is RiskSeverity.INFO
    assert scoring.level is RiskLevel.LOW


def test_strong_interest_coverage_protects_unrated_issuer() -> None:
    """Сильное покрытие процентов (6x) снимает штраф за серийность даже без рейтинга."""
    profile = IssuerProfile(
        inn="7701234603",
        name="ООО «Покрытый долг»",
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("2000000000"),
                net_profit=Decimal("400000000"),
                total_debt=Decimal("800000000"),
                short_term_debt=Decimal("100000000"),
                equity=Decimal("3000000000"),
                cash=Decimal("300000000"),
                interest_expense=Decimal("100000000"),
                profit_before_tax=Decimal("500000000"),
            ),
        ),
        issues=SERIAL_ONLY_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)

    assert scoring.ratios.interest_coverage == Decimal("6")
    assert _severity(profile, SERIAL_CODE) is RiskSeverity.INFO
    assert scoring.level is RiskLevel.LOW


def test_low_interest_coverage_is_medium_risk() -> None:
    """Покрытие процентов 1.2x (< 1.5) — повышенный риск."""
    profile = IssuerProfile(
        inn="7701234604",
        name="ООО «Тонкое покрытие»",
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("1000000000"),
                net_profit=Decimal("20000000"),
                total_debt=Decimal("900000000"),
                equity=Decimal("2000000000"),
                interest_expense=Decimal("100000000"),
                profit_before_tax=Decimal("20000000"),
            ),
        ),
    )

    scoring = score_issuer(profile)

    assert scoring.ratios.interest_coverage == Decimal("1.2")
    assert scoring.level is RiskLevel.MEDIUM
    assert _severity(profile, "interest_coverage_low") is RiskSeverity.MEDIUM


def test_critical_interest_coverage_is_high_risk() -> None:
    """Покрытие процентов 0.5x (< 1.0) — проценты не покрываются прибылью."""
    profile = IssuerProfile(
        inn="7701234605",
        name="ООО «Непокрытые проценты»",
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("1000000000"),
                net_profit=Decimal("-50000000"),
                total_debt=Decimal("900000000"),
                equity=Decimal("2000000000"),
                interest_expense=Decimal("100000000"),
                profit_before_tax=Decimal("-50000000"),
            ),
        ),
    )

    scoring = score_issuer(profile)

    assert scoring.ratios.interest_coverage == Decimal("0.5")
    assert scoring.level is RiskLevel.HIGH
    assert _severity(profile, "interest_coverage_critical") is RiskSeverity.HIGH


def _healthy_financials() -> tuple[FinancialYear, ...]:
    """Здоровый баланс: долг/капитал 0.1, деньги покрывают краткосрочный долг."""
    return (
        FinancialYear(
            year=2025,
            revenue=Decimal("1000000000"),
            net_profit=Decimal("200000000"),
            total_debt=Decimal("200000000"),
            short_term_debt=Decimal("50000000"),
            equity=Decimal("2000000000"),
            cash=Decimal("200000000"),
        ),
    )


def test_market_gspread_levels_drive_risk() -> None:
    """200 б.п. — без изменений, 750 — medium, 1200 — high."""

    def profile_with(spread: str) -> IssuerProfile:
        return IssuerProfile(
            inn="7701234606",
            name="ООО «Рыночный эмитент»",
            has_moex_bonds=True,
            financials=_healthy_financials(),
            moex_gspread_bps=Decimal(spread),
            moex_bond_count=2,
        )

    calm = score_issuer(profile_with("200"))
    elevated = score_issuer(profile_with("750"))
    stressed = score_issuer(profile_with("1200"))

    assert calm.level is RiskLevel.LOW
    assert _severity(profile_with("200"), "market_gspread_low") is RiskSeverity.INFO
    assert elevated.level is RiskLevel.MEDIUM
    assert _severity(profile_with("750"), "market_gspread_elevated") is RiskSeverity.MEDIUM
    assert stressed.level is RiskLevel.HIGH
    assert _severity(profile_with("1200"), "market_gspread_stress") is RiskSeverity.HIGH
