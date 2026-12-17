"""Скоринг Блок Б: тип эмитента, баланс факторов, пробелы данных и флаги выпуска.

Проверяет: SPV/лизинг/банк не получают «промышленные» штрафы; один и тот же
риск не засчитывается дважды; инвестиционный рейтинг ограничивает один
косвенный фактор; отсутствие бенчмарка — явный ``data_gap``; параметры выпуска
(обеспечение, put/call, квалы) согласованы с Монте-Карло.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

from domain.debt_spiral import (
    DFA_VOLUME_CODE,
    FUNDING_COST_CODE,
    REFINANCING_CODE,
    SERIAL_CODE,
    DfaIssueSnapshot,
)
from domain.issuer_kind import IssuerKind
from domain.ratings import IssuerRatingSnapshot
from domain.ratios import FinancialYear
from domain.scoring import (
    DATA_GAP_CODE,
    ISSUER_KIND_CODE,
    IssueRiskInput,
    IssuerProfile,
    IssuerRiskInput,
    RiskFactor,
    assess_risk,
    score_issuer,
)
from domain.types import CouponType, RiskLevel, RiskSeverity

REFERENCE_DATE = date(2026, 12, 10)

#: Рефинансирование встык + серия + рост ставки 13% → 16% (+300 б.п.).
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

#: Только серийные выпуски без встык-рефинансирования и роста ставки.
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

STRONG_ISSUER = IssuerRiskInput(
    inn="8401005730",
    name="Норникель",
    credit_rating="ruAA+",
    revenue=Decimal("1180000000000"),
    net_profit=Decimal("178000000000"),
    total_debt=Decimal("640000000000"),
    equity=Decimal("780000000000"),
)


def _factor(profile: IssuerProfile, code: str) -> RiskFactor | None:
    """Фактор по коду (``None`` — фактора нет)."""
    for factor in score_issuer(profile).factors:
        if factor.code == code:
            return factor
    return None


def _codes(profile: IssuerProfile) -> set[str]:
    """Коды факторов скоринга."""
    return {factor.code for factor in score_issuer(profile).factors}


def test_spv_is_not_penalized_by_industrial_thresholds() -> None:
    """ГПБ Финанс: символический капитал и сотни выпусков — не признак дефолта."""
    profile = IssuerProfile(
        inn="9706046074",
        name='Общество с ограниченной ответственностью "ГПБ Финанс"',
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("3966872000"),
                net_profit=Decimal("160377000"),
                total_debt=Decimal("90845104000"),
                short_term_debt=Decimal("845104000"),
                equity=Decimal("270677000"),
                cash=Decimal("27760000"),
                receivables=Decimal("234479000"),
            ),
            FinancialYear(
                year=2024,
                revenue=Decimal("535661000"),
                net_profit=Decimal("20600000"),
                total_debt=Decimal("10503562000"),
                short_term_debt=Decimal("503562000"),
                equity=Decimal("120600000"),
                cash=Decimal("1148853000"),
                receivables=Decimal("30030000"),
            ),
        ),
        issues=BACK_TO_BACK_ISSUES,
        moex_gspread_bps=Decimal("150"),
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)
    codes = _codes(profile)

    assert scoring.issuer_kind is IssuerKind.SPV
    assert scoring.level is RiskLevel.LOW
    assert {"leverage_critical", "debt_to_revenue_critical", "receivables_high"} & codes == set()
    assert DFA_VOLUME_CODE not in codes
    serial = _factor(profile, SERIAL_CODE)
    assert serial is not None and serial.severity is RiskSeverity.INFO
    assert serial.detail and "SPV" in serial.detail
    assert "debt_spiral_combination" not in codes
    kind = _factor(profile, ISSUER_KIND_CODE)
    assert kind is not None and kind.params is not None
    assert kind.params["kind"] == "spv"


def test_leasing_uses_leasing_thresholds_not_factory_ones() -> None:
    """ИНТЕРЛИЗИНГ: долг/капитал 4.3 и дебиторка 2.4× выручки — норма для лизинга."""
    profile = IssuerProfile(
        inn="7802131219",
        name='ООО "ИНТЕРЛИЗИНГ"',
        ratings=(IssuerRatingSnapshot(agency="acra", rating="A(RU)", outlook="Стабильный"),),
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("13298365000"),
                net_profit=Decimal("2054964000"),
                total_debt=Decimal("62039148000"),
                short_term_debt=Decimal("31724431000"),
                equity=Decimal("14540434000"),
                cash=Decimal("2303549000"),
                interest_expense=Decimal("0"),
                profit_before_tax=Decimal("2078471000"),
                receivables=Decimal("31495400000"),
            ),
            FinancialYear(
                year=2024,
                revenue=Decimal("8726247000"),
                net_profit=Decimal("3462416000"),
                total_debt=Decimal("46525602000"),
                short_term_debt=Decimal("19646123000"),
                equity=Decimal("8645555000"),
                cash=Decimal("1928972000"),
                receivables=Decimal("22724187000"),
            ),
        ),
        issues=SERIAL_ONLY_ISSUES,
        moex_gspread_bps=Decimal("250"),
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)
    codes = _codes(profile)

    assert scoring.issuer_kind is IssuerKind.LEASING
    assert scoring.level is RiskLevel.LOW
    assert {"leverage_critical", "debt_to_revenue_critical", "receivables_high"} & codes == set()
    assert "rating_investment_grade" in codes
    kind = _factor(profile, ISSUER_KIND_CODE)
    assert kind is not None and kind.params is not None
    assert kind.params["kind"] == "leasing"


def test_bank_with_prime_rating_is_not_high_from_market_alone() -> None:
    """Сбербанк КИБ (ruAAA): рыночный спред — info, не high; БФО в ГИР БО не штраф."""
    profile = IssuerProfile(
        inn="7710048970",
        name='АО "СБЕРБАНК КИБ"',
        ratings=(IssuerRatingSnapshot(agency="raexpert", rating="ruAAA", outlook="Стабильный"),),
        issues=SERIAL_ONLY_ISSUES,
        moex_gspread_bps=Decimal("1200"),
        moex_bond_count=3,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)
    codes = _codes(profile)

    assert scoring.issuer_kind is IssuerKind.BANK
    assert scoring.level is RiskLevel.LOW
    assert "financials_not_disclosed_bank" in codes
    assert "financials_missing" not in codes
    market = _factor(profile, "market_gspread_stress")
    assert market is not None
    assert market.severity is RiskSeverity.INFO
    assert "первоклассного" in market.detail


def test_investment_mid_rating_caps_single_indirect_high_factor() -> None:
    """Эталон-Финанс (ruBBB+): рыночный стресс — medium, итог не high."""
    profile = IssuerProfile(
        inn="7705619586",
        name='Акционерное общество "Эталон-Финанс"',
        ratings=(IssuerRatingSnapshot(agency="raexpert", rating="ruBBB+", outlook="Стабильный"),),
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("29228000"),
                net_profit=Decimal("2745058000"),
                total_debt=Decimal("84443748000"),
                short_term_debt=Decimal("25203437000"),
                equity=Decimal("35229067000"),
                cash=Decimal("110385000"),
                interest_expense=Decimal("8929388000"),
                profit_before_tax=Decimal("2719686000"),
                receivables=Decimal("991914000"),
            ),
        ),
        moex_gspread_bps=Decimal("1200"),
        moex_bond_count=2,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)
    market = _factor(profile, "market_gspread_stress")

    assert scoring.issuer_kind is IssuerKind.SPV
    assert scoring.level is RiskLevel.MEDIUM
    assert market is not None
    assert market.severity is RiskSeverity.MEDIUM
    assert "ограничивает вклад" in market.detail
    # Фундаментальный фактор (покрытие процентов 1.30x) не снят контрбалансом.
    assert _factor(profile, "interest_coverage_low") is not None


def test_duplicate_leverage_is_counted_once_in_score() -> None:
    """Долг/капитал и долг/выручка — одна группа риска, а не два «тяжёлых» сигнала."""
    profile = IssuerProfile(
        inn="7701234999",
        name="ООО «Двойной долг»",
        financials=(
            FinancialYear(
                year=2025,
                revenue=Decimal("1000000000"),
                net_profit=Decimal("50000000"),
                total_debt=Decimal("5000000000"),
                equity=Decimal("1000000000"),
            ),
        ),
    )

    scoring = score_issuer(profile)
    codes = _codes(profile)

    assert {"leverage_critical", "debt_to_revenue_critical"} <= codes
    assert scoring.level is RiskLevel.HIGH
    assert scoring.score == 40


def test_missing_market_benchmark_is_data_gap_not_refinancing_pressure() -> None:
    """Нет бенчмарка → info ``data_gap``; серийные выпуски без давления — info."""
    profile = IssuerProfile(
        inn="7701234998",
        name="ООО «Без данных»",
        issues=SERIAL_ONLY_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)
    codes = _codes(profile)

    gap = _factor(profile, DATA_GAP_CODE)
    assert gap is not None and gap.params is not None
    assert gap.severity is RiskSeverity.INFO
    assert gap.params["gap"] == "missing_market_benchmark"
    serial = _factor(profile, SERIAL_CODE)
    assert serial is not None and serial.severity is RiskSeverity.INFO
    assert "бенчмарк" not in serial.detail
    assert "debt_spiral_combination" not in codes
    assert scoring.level is RiskLevel.MEDIUM
    assert "financials_missing" in codes


def test_independent_spiral_groups_still_escalate_to_high() -> None:
    """Рефинансирование + рост ставки — две независимые группы → combination high."""
    profile = IssuerProfile(
        inn="7701234997",
        name="ООО «Спираль»",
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
    codes = _codes(profile)

    assert {REFINANCING_CODE, SERIAL_CODE, FUNDING_COST_CODE} <= codes
    assert "debt_spiral_combination" in codes
    assert scoring.level is RiskLevel.HIGH


def test_issue_flags_are_consistent_with_monte_carlo() -> None:
    """Обеспечение и put-опцион снижают балл, call и квалы — повышают."""
    base_issue = IssueRiskInput(
        issue_volume=Decimal("500000000"),
        maturity_date=date(2028, 1, 1),
        has_collateral=False,
        spread_to_benchmark_bps=Decimal("100"),
    )
    plain = assess_risk(STRONG_ISSUER, base_issue, reference_date=date(2026, 1, 1))
    secured = assess_risk(
        STRONG_ISSUER, replace(base_issue, has_collateral=True), reference_date=date(2026, 1, 1)
    )
    with_put = assess_risk(
        STRONG_ISSUER, replace(base_issue, has_put_option=True), reference_date=date(2026, 1, 1)
    )
    with_call = assess_risk(
        STRONG_ISSUER, replace(base_issue, has_call_option=True), reference_date=date(2026, 1, 1)
    )
    qualified = assess_risk(
        STRONG_ISSUER, replace(base_issue, is_qualified_only=True), reference_date=date(2026, 1, 1)
    )

    assert secured.score < plain.score
    assert with_put.score < plain.score
    assert with_call.score > plain.score
    assert qualified.score > plain.score
    assert any("обеспечен" in reason.text for reason in secured.reasons)
    assert any("Put-опцион" in reason.text for reason in with_put.reasons)


def test_issue_data_gaps_add_no_points() -> None:
    """Не указано обеспечение и нет бенчмарка — пробелы данных с нулевым вкладом."""
    explicit = IssueRiskInput(
        issue_volume=Decimal("500000000"),
        maturity_date=date(2028, 1, 1),
        has_collateral=False,
        spread_to_benchmark_bps=Decimal("100"),
    )
    unspecified = replace(explicit, has_collateral=None, spread_to_benchmark_bps=None)
    with_gaps = assess_risk(STRONG_ISSUER, unspecified, reference_date=date(2026, 1, 1))
    without_gaps = assess_risk(STRONG_ISSUER, explicit, reference_date=date(2026, 1, 1))

    assert with_gaps.score == without_gaps.score
    gap_reasons = [
        reason
        for reason in with_gaps.reasons
        if reason.points == 0 and "Пробел данных" in reason.text
    ]
    assert len(gap_reasons) == 2
