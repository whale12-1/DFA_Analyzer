"""Скоринг эмитента с кредитными рейтингами (этап 3Б-2): калибровка «светофора».

Кейсы повторяют живые данные: БАНК ВТБ (`AAA(RU)` / `ruAAA`) и АО «ТБАНК»
(`AA(RU)` / `ruAA`) выпускают ЦФА серийно и рефинансируют выпуски встык, но с
таким рейтингом это рутинное фондирование, а не долговая спираль. ПАО АФК
«Система» (`A+(RU)` с негативным прогнозом) получает отдельный фактор прогноза,
а ООО «Тальвен» без рейтинга остаётся честным `high`.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.debt_spiral import SERIAL_CODE, DfaIssueSnapshot
from domain.ratings import IssuerRatingSnapshot
from domain.ratios import FinancialYear
from domain.scoring import IssuerProfile, score_issuer
from domain.types import CouponType, RiskLevel, RiskSeverity

#: Рейтинги БАНК ВТБ (ПАО): АКРА и Эксперт РА подтверждают AAA.
VTBR_RATINGS = (
    IssuerRatingSnapshot(
        agency="acra",
        rating="AAA(RU)",
        outlook="Стабильный",
        rating_date=date(2026, 6, 1),
    ),
    IssuerRatingSnapshot(
        agency="raexpert",
        rating="ruAAA",
        outlook="Стабильный",
        rating_date=date(2026, 5, 20),
    ),
)

#: Серийные размещения с рефинансированием встык и ростом ставки.
SERIAL_DFA_ISSUES = (
    DfaIssueSnapshot(
        external_id="VTBR-1",
        placement_date=date(2026, 1, 10),
        maturity_date=date(2026, 2, 5),
        issue_volume=Decimal("30000000"),
        coupon_rate=Decimal("14"),
        coupon_type=CouponType.FIXED,
    ),
    DfaIssueSnapshot(
        external_id="VTBR-2",
        placement_date=date(2026, 2, 20),
        maturity_date=date(2026, 6, 10),
        issue_volume=Decimal("30000000"),
        coupon_rate=Decimal("16"),
        coupon_type=CouponType.FIXED,
    ),
    DfaIssueSnapshot(
        external_id="VTBR-3",
        placement_date=date(2026, 7, 5),
        maturity_date=date(2027, 7, 5),
        issue_volume=Decimal("30000000"),
        coupon_rate=Decimal("16"),
        coupon_type=CouponType.FIXED,
    ),
)

REFERENCE_DATE = date(2026, 12, 10)

#: Только серийность: 3 выпуска за 12 месяцев, без встык-рефинансирования и
#: роста ставки (одинаковый купон 16%).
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


def _codes(profile: IssuerProfile) -> set[str]:
    """Коды факторов скоринга."""
    return {factor.code for factor in score_issuer(profile).factors}


def _severity(profile: IssuerProfile, code: str) -> RiskSeverity | None:
    """Серьёзность фактора по коду (``None`` — фактора нет)."""
    for factor in score_issuer(profile).factors:
        if factor.code == code:
            return factor.severity
    return None


def test_prime_rated_bank_is_not_high_despite_serial_issues() -> None:
    """ВТБ: AAA, серийные выпуски и рефинансирование встык — рутина, не риск."""
    profile = IssuerProfile(
        inn="7702070139",
        name="БАНК ВТБ (ПАО)",
        short_name="ВТБ",
        ratings=VTBR_RATINGS,
        issues=SERIAL_DFA_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)
    codes = _codes(profile)

    assert scoring.level is RiskLevel.LOW
    # Серийные займы и рефинансирование встык понижены до info.
    assert _severity(profile, SERIAL_CODE) is RiskSeverity.INFO
    assert "debt_spiral_combination" not in codes
    assert "debt_spiral_routine_funding" in codes
    assert _severity(profile, "debt_spiral_routine_funding") is RiskSeverity.INFO
    assert _severity(profile, "rating_investment_grade") is RiskSeverity.INFO


def test_prime_rated_issuer_with_serial_only_is_low() -> None:
    """АО «ТБАНК» (AA): только серийные выпуски — уровень не повышается."""
    ratings = (
        IssuerRatingSnapshot(agency="acra", rating="AA(RU)", outlook="Позитивный"),
        IssuerRatingSnapshot(agency="raexpert", rating="ruAA", outlook="Позитивный"),
    )
    profile = IssuerProfile(
        inn="7710140679",
        name="АО «ТБАНК»",
        short_name="ТБанк",
        ratings=ratings,
        issues=SERIAL_ONLY_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)

    assert scoring.level is RiskLevel.LOW
    assert "debt_spiral_combination" not in _codes(profile)
    assert "rating_investment_grade" in _codes(profile)


def test_prime_boundary_and_below_are_different() -> None:
    """A (ОЗОН) — уже инвестиционный рейтинг (штрафа нет); BB+ — ещё спекулятивный."""
    prime = IssuerProfile(
        inn="7720261827",
        name="АО «ГТЛК»",
        short_name="ГТЛК",
        ratings=(IssuerRatingSnapshot(agency="acra", rating="AA-(RU)", outlook="Стабильный"),),
        issues=SERIAL_ONLY_ISSUES,
        reference_date=REFERENCE_DATE,
    )
    below_prime = IssuerProfile(
        inn="6949003359",
        name="ООО «ОЗОН КАПИТАЛ»",
        short_name="ОЗОН Капитал",
        ratings=(IssuerRatingSnapshot(agency="acra", rating="A(RU)", outlook="Стабильный"),),
        issues=SERIAL_ONLY_ISSUES,
        reference_date=REFERENCE_DATE,
    )
    speculative = IssuerProfile(
        inn="7701234599",
        name="ООО «Спекулятивный заёмщик»",
        short_name="Спекулятивный",
        ratings=(IssuerRatingSnapshot(agency="raexpert", rating="ruBB+", outlook="Стабильный"),),
        issues=SERIAL_ONLY_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    assert _severity(prime, SERIAL_CODE) is RiskSeverity.INFO
    assert score_issuer(prime).level is RiskLevel.LOW
    # С v2 инвестиционный рейтинг (A и выше BBB-) уже снимает штраф за серийность.
    assert _severity(below_prime, SERIAL_CODE) is RiskSeverity.INFO
    assert score_issuer(below_prime).level is not RiskLevel.HIGH
    # BB+ — спекулятивный рейтинг: уровень medium даёт сам рейтинг, а отсутствие
    # бенчмарка — пробел данных (info), а не признак давления рефинансирования.
    assert _severity(speculative, SERIAL_CODE) is RiskSeverity.INFO
    assert score_issuer(speculative).level is RiskLevel.MEDIUM
    assert _severity(speculative, "rating_speculative") is RiskSeverity.MEDIUM


def test_negative_outlook_adds_medium_factor() -> None:
    """АФК «Система»: A+(RU) с негативным прогнозом — отдельный фактор medium."""
    ratings = (
        IssuerRatingSnapshot(agency="acra", rating="A+(RU)", outlook="Негативный"),
        IssuerRatingSnapshot(agency="raexpert", rating="ruA+", outlook="Развивающийся"),
    )
    profile = IssuerProfile(
        inn="7703104630",
        name="ПАО АФК «Система»",
        short_name="АФК Система",
        has_moex_bonds=True,
        ratings=ratings,
        issues=SERIAL_ONLY_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)
    codes = _codes(profile)

    assert scoring.level is RiskLevel.MEDIUM
    assert _severity(profile, "rating_outlook_negative") is RiskSeverity.MEDIUM
    assert "rating_investment_grade" not in codes
    outlook_factor = next(f for f in scoring.factors if f.code == "rating_outlook_negative")
    assert "прогноз" in outlook_factor.text


def test_speculative_rating_is_medium() -> None:
    profile = IssuerProfile(
        inn="7701234501",
        name="ООО «Спекулятивный»",
        ratings=(IssuerRatingSnapshot(agency="acra", rating="BB+(RU)", outlook="Стабильный"),),
    )

    scoring = score_issuer(profile)

    assert scoring.level is RiskLevel.MEDIUM
    assert _severity(profile, "rating_speculative") is RiskSeverity.MEDIUM
    assert "rating_distressed" not in _codes(profile)


def test_distressed_rating_is_high() -> None:
    profile = IssuerProfile(
        inn="7701234502",
        name="ООО «Преддефолтный»",
        ratings=(IssuerRatingSnapshot(agency="acra", rating="CCC(RU)", outlook="Негативный"),),
    )

    scoring = score_issuer(profile)

    assert scoring.level is RiskLevel.HIGH
    assert _severity(profile, "rating_distressed") is RiskSeverity.HIGH


def test_withdrawn_rating_is_ignored_by_scoring() -> None:
    """Отозванный AAA не делает эмитента первоклассным."""
    profile = IssuerProfile(
        inn="7701234503",
        name="ООО «Отозванный»",
        ratings=(
            IssuerRatingSnapshot(
                agency="acra", rating="AAA(RU)", outlook="Стабильный", is_withdrawn=True
            ),
        ),
        issues=SERIAL_DFA_ISSUES,
        reference_date=REFERENCE_DATE,
    )

    scoring = score_issuer(profile)
    codes = _codes(profile)

    assert "rating_investment_grade" not in codes
    assert "debt_spiral_combination" in codes
    assert scoring.level is RiskLevel.HIGH
    assert _severity(profile, SERIAL_CODE) is RiskSeverity.MEDIUM
    missing = next(f for f in scoring.factors if f.code == "credit_rating_missing")
    assert "отозван" in missing.text


def test_issuer_without_rating_keeps_honest_high() -> None:
    """ООО «Тальвен» без рейтинга и с критическим долгом остаётся high."""
    talven = IssuerProfile(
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

    scoring = score_issuer(talven)

    assert scoring.level is RiskLevel.HIGH
    assert "rating_investment_grade" not in _codes(talven)
    assert "credit_rating_missing" in _codes(talven)
