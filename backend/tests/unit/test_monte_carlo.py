"""Юнит-тесты движка Монте-Карло (`domain.monte_carlo`).

Проверяются свойства модели, а не конкретные «красивые» числа: воспроизводимость
по seed, монотонность по кредитному качеству, эффект обеспечения, направление
стресс-теста и целостность гистограммы.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from itertools import pairwise
from typing import Any

from domain.monte_carlo import (
    HISTOGRAM_BINS,
    SimulationInput,
    rating_annual_pd_pct,
    run_monte_carlo,
)
from domain.types import CouponType

PROMISED = Decimal("18.00")


def _sme(**overrides: Any) -> SimulationInput:
    """МСБ без рейтинга и без отчётности — консервативная база PD."""
    base = SimulationInput(promised_xirr_pct=PROMISED, maturity_years=1.0)
    return replace(base, **overrides) if overrides else base


def _leveraged_sme(**overrides: Any) -> SimulationInput:
    """Заёмщик с отрицательным капиталом, убытком и падением выручки."""
    base = _sme(
        debt_to_equity=Decimal("6"),
        debt_to_revenue=Decimal("4"),
        cash_to_short_term_debt=Decimal("0.05"),
        net_margin=Decimal("-0.05"),
        negative_equity=True,
        revenue_yoy_pct=Decimal("-25"),
    )
    return replace(base, **overrides) if overrides else base


def _rating(**overrides: Any) -> SimulationInput:
    """Эмитент с рейтингом A (грейд 5)."""
    base = SimulationInput(
        promised_xirr_pct=PROMISED,
        maturity_years=1.0,
        rating_grade=5,
        rating_label="A(RU)",
    )
    return replace(base, **overrides) if overrides else base


def _callable(**overrides: Any) -> SimulationInput:
    """Выпуск на 3 года с купоном выше ключевой ставки — call-опцион исполним."""
    base = SimulationInput(
        promised_xirr_pct=Decimal("20.00"),
        maturity_years=3.0,
        key_rate_pct=Decimal("10.00"),
    )
    return replace(base, **overrides) if overrides else base


def _floater(**overrides: Any) -> SimulationInput:
    """Флоатер «ключевая ставка + 2 п.п.» на 2 года."""
    base = SimulationInput(
        promised_xirr_pct=PROMISED,
        maturity_years=2.0,
        coupon_type=CouponType.FLOATER,
        floater_spread_pct=Decimal("2.00"),
        key_rate_pct=Decimal("16.00"),
    )
    return replace(base, **overrides) if overrides else base


def test_same_seed_is_reproducible() -> None:
    """Одинаковый seed — тот же результат; другой seed — другой."""
    first = run_monte_carlo(_leveraged_sme())
    second = run_monte_carlo(_leveraged_sme())
    other_seed = run_monte_carlo(_leveraged_sme(seed=7))

    assert first == second
    assert first.expected_xirr_pct != other_seed.expected_xirr_pct
    assert first.n_simulations == 10_000
    assert first.seed == 42


def test_rating_grade_lowers_pd_and_yield_drag() -> None:
    """AA: PD кратно ниже и доходность ближе к обещанной, чем у закредитованного МСБ."""
    strong = run_monte_carlo(
        SimulationInput(
            promised_xirr_pct=PROMISED,
            maturity_years=1.0,
            rating_grade=2,
            rating_label="AA(RU)",
        )
    )
    weak = run_monte_carlo(_leveraged_sme())

    assert strong.pd_anchor_source == "credit_rating"
    assert weak.pd_anchor_source == "girbo_financials"
    assert strong.assumed_annual_pd_pct < weak.assumed_annual_pd_pct
    assert strong.default_probability_pct < weak.default_probability_pct
    # Отклонение ожидаемой доходности от обещанной — плата за кредитный риск.
    assert PROMISED - strong.expected_xirr_pct < PROMISED - weak.expected_xirr_pct
    assert strong.var_95_xirr_pct > weak.var_95_xirr_pct


def test_collateral_improves_expected_and_var() -> None:
    """Обеспечение (recovery ~50% вместо ~20%) повышает и среднее, и VaR 95%."""
    unsecured = run_monte_carlo(_sme(maturity_years=2.0))
    secured = run_monte_carlo(_sme(maturity_years=2.0, has_collateral=True))

    assert unsecured.assumed_recovery_rate_pct == Decimal("20.00")
    assert secured.assumed_recovery_rate_pct == Decimal("50.00")
    assert secured.default_probability_pct == unsecured.default_probability_pct
    assert secured.expected_xirr_pct > unsecured.expected_xirr_pct
    assert secured.var_95_xirr_pct > unsecured.var_95_xirr_pct


def test_stress_increases_default_probability() -> None:
    """Шок выручки и скачок ставки ЦБ повышают PD и попадают в драйверы."""
    base = run_monte_carlo(_sme())
    revenue_shock = run_monte_carlo(_sme(revenue_shock_pct=-30.0))
    rate_shock = run_monte_carlo(_sme(key_rate_shift_bps=500))

    assert revenue_shock.default_probability_pct > base.default_probability_pct
    assert rate_shock.default_probability_pct > base.default_probability_pct
    assert rate_shock.assumed_annual_pd_pct > base.assumed_annual_pd_pct
    assert "stress_revenue_shock" in {item.code for item in revenue_shock.drivers}
    assert "stress_key_rate_shift" in {item.code for item in rate_shock.drivers}


def test_histogram_covers_all_scenarios_and_drivers_present() -> None:
    """Гистограмма: 12–15 корзин, сумма `count` равна числу сценариев; драйверы есть."""
    result = run_monte_carlo(_leveraged_sme(n_simulations=5000))

    assert 12 <= len(result.histogram) <= 15
    assert len(result.histogram) == HISTOGRAM_BINS
    assert sum(item.count for item in result.histogram) == result.n_simulations
    assert result.histogram[0].bin_start_pct <= result.histogram[-1].bin_end_pct
    assert result.drivers
    assert {item.impact for item in result.drivers} <= {"positive", "negative", "neutral"}
    assert result.assumed_recovery_rate_pct == Decimal("20.00")


def test_negative_outlook_multiplies_pd() -> None:
    """Негативный прогноз поднимает PD и фиксируется в драйверах."""
    stable = run_monte_carlo(_rating())
    negative = run_monte_carlo(_rating(has_negative_outlook=True))

    assert negative.assumed_annual_pd_pct > stable.assumed_annual_pd_pct
    assert "rating_outlook_negative" in {item.code for item in negative.drivers}


def test_call_option_reduces_expected_yield() -> None:
    """Call-опцион при падении ставки срезает доходность (реинвестирование дешевле)."""
    without_call = run_monte_carlo(_callable())
    with_call = run_monte_carlo(_callable(has_call_option=True))

    assert with_call.call_probability_pct > Decimal("0")
    assert without_call.call_probability_pct == Decimal("0")
    assert with_call.default_probability_pct == without_call.default_probability_pct
    assert with_call.expected_xirr_pct < without_call.expected_xirr_pct


def test_floater_follows_rate_trajectory() -> None:
    """Купон флоатера следует за ставкой: высокая ставка — выше ожидаемая доходность."""
    low_rate = run_monte_carlo(_floater(key_rate_pct=Decimal("10.00")))
    high_rate = run_monte_carlo(_floater(key_rate_pct=Decimal("20.00")))

    assert high_rate.expected_xirr_pct > low_rate.expected_xirr_pct


def test_rating_pd_table_is_monotone() -> None:
    """Калибровочная таблица PD монотонно растёт от AAA к D."""
    values = [rating_annual_pd_pct(grade) for grade in range(22)]

    assert all(later >= earlier for earlier, later in pairwise(values))
    assert values[0] < 0.1
    assert values[-1] > 80


def test_market_gspread_raises_pd_for_unrated_borrower() -> None:
    """Рыночный стресс 1200 б.п. повышает PD безрейтингового МСБ в 1.5 раза."""
    calm = run_monte_carlo(_sme())
    stressed = run_monte_carlo(_sme(market_gspread_bps=Decimal("1200")))

    assert stressed.assumed_annual_pd_pct > calm.assumed_annual_pd_pct
    assert stressed.assumed_annual_pd_pct == Decimal("7.50")
    assert any(driver.code == "market_gspread_stress" for driver in stressed.drivers)
    assert stressed.default_probability_pct > calm.default_probability_pct


def test_market_gspread_below_threshold_does_not_change_pd() -> None:
    """Спред 400 б.п. — ниже порога заметного риска, PD не меняется."""
    calm = run_monte_carlo(_sme())
    moderate = run_monte_carlo(_sme(market_gspread_bps=Decimal("400")))

    assert moderate.assumed_annual_pd_pct == calm.assumed_annual_pd_pct
    assert not any(driver.code == "market_gspread_stress" for driver in moderate.drivers)


def test_prime_rating_dampens_market_stress() -> None:
    """AAA/AA: рыночная поправка ограничена — рейтинговый якорь остаётся сильнее."""
    prime_calm = run_monte_carlo(_rating(rating_grade=0, rating_label="AAA(RU)"))
    prime_stressed = run_monte_carlo(
        _rating(rating_grade=0, rating_label="AAA(RU)", market_gspread_bps=Decimal("1200"))
    )
    unrated_stressed = run_monte_carlo(_sme(market_gspread_bps=Decimal("1200")))

    assert prime_stressed.assumed_annual_pd_pct > prime_calm.assumed_annual_pd_pct
    # 0.05% * 1.2 = 0.06% — демпфирование 40% от поправки 1.5x.
    assert prime_stressed.assumed_annual_pd_pct == Decimal("0.06")
    assert prime_stressed.assumed_annual_pd_pct < unrated_stressed.assumed_annual_pd_pct
    driver = next(d for d in prime_stressed.drivers if d.code == "market_gspread_stress")
    assert "ограничивает" in driver.label
