"""Монте-Карло симуляция риск-скорректированной доходности ЦФА (чистый домен).

Зачем модуль: материализованный XIRR (`issue_metrics.gross_xirr`) отвечает на
вопрос «сколько выпуск обещает», но не на вопрос «сколько инвестор получит с
учётом вероятности дефолта». Модуль считает **распределение** доходности по
10 000 сценариям, а не одно число:

* однофакторная модель Мертона: общий макро-фактор ``Z_macro`` и
  идиосинкразический шок эмитента ``eps`` дают актив-фактор
  ``A = sqrt(rho) * Z_macro + sqrt(1 - rho) * eps``; дефолт наступает при
  ``A < Phi^-1(PD_horizon)``, где ``PD_horizon = 1 - (1 - PD_annual)^T``;
* траектория ключевой ставки ЦБ — процесс Орнштейна—Уленбека с возвратом к
  текущему уровню, волатильностью 2.5 п.п. и отрицательной корреляцией с
  макро-фактором (рост ставки = макро-стресс); для флоатеров купон сценария
  зависит от реализованной траектории ставки;
* потеря при дефолте — неполученные купоны после момента дефолта
  ``tau ~ U(0.1T, T)`` плюс ``Recovery Rate`` от номинала; recovery — Beta-
  распределение с центром ~50% при обеспечении/поручительстве и ~20% без него;
* рыночный барометр (этап 5.1): медианный G-spread биржевых облигаций эмитента
  к ОФЗ ``>= 600 б.п.`` повышает PD в 1.25 раза, ``>= 1000 б.п.`` — в 1.5 раза;
  для рейтингов ``AA-`` и выше поправка демпфируется (рейтинговый якорь
  остаётся сильнее одномоментного рыночного стресса);
* call-опцион: если ставка упала более чем на 200 б.п. ниже эффективного
  купона, эмитент выкупает выпуск, а остаток срока реинвестируется по более
  низкой ставке.

Принципы:

* **прозрачность** — каждая поправка к базовой PD записывается в
  :attr:`SimulationResult.drivers` (код, формулировка, направление): видно,
  *почему* получилась именно такая вероятность дефолта;
* **объективность** — калибровка опирается только на внешние факты: рейтинг
  агентства на национальной шкале (:mod:`domain.ratings`), отчётность ГИР БО
  (:mod:`domain.ratios`) или консервативная база МСБ; «подгонки» под желаемый
  результат нет;
* **воспроизводимость** — фиксированный ``seed`` даёт тот же результат
  бит-в-бит (тест `test_same_seed_is_reproducible`);
* **изоляция float** — ``numpy`` импортируется **только здесь**: симуляция по
  своей природе идёт в ``float64``, но на границе модуля все проценты
  возвращаются ``Decimal`` (2 знака). Бухгалтерия, денежные потоки и базовый
  XIRR остального домена остаются строго на ``Decimal``.

Модуль не знает ни про ORM, ни про API, ни про файлы: вход — dataclass
:class:`SimulationInput`, выход — dataclass :class:`SimulationResult`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from statistics import NormalDist
from typing import Final, Literal

import numpy as np
import numpy.typing as npt

from domain.ratings import GRADE_PRIME_MAX, RATING_LEVELS
from domain.types import CouponType

__all__ = [
    "DEFAULT_SEED",
    "DEFAULT_SIMULATIONS",
    "HISTOGRAM_BINS",
    "MIN_MATURITY_YEARS",
    "RATING_PD_ANCHORS",
    "HistogramBin",
    "PdAnchorSource",
    "SimulationDriver",
    "SimulationImpact",
    "SimulationInput",
    "SimulationResult",
    "rating_annual_pd_pct",
    "run_monte_carlo",
]

#: Точность итоговых процентов в результате: 2 знака.
RESULT_QUANT: Final = Decimal("0.01")

#: Минимальный горизонт модели (выпуск «через неделю» всё равно имеет риск).
MIN_MATURITY_YEARS: Final = 0.05
#: Сценариев по умолчанию и фиксированный seed (полная воспроизводимость).
DEFAULT_SIMULATIONS: Final = 10_000
DEFAULT_SEED: Final = 42
#: Число корзин гистограммы (компактно для графика на фронтенде).
HISTOGRAM_BINS: Final = 14

#: Корреляция активов внутри одного макро-фактора (однофакторная модель Мертона).
ASSET_CORRELATION: Final = 0.20
#: Скорость возврата ключевой ставки к текущему уровню (OU, 1/год).
RATE_MEAN_REVERSION: Final = 0.85
#: Волатильность ключевой ставки, п.п. годовых.
RATE_VOL_PP: Final = 2.5
#: Отрицательная корреляция ставки с макро-фактором (макро-стресс = рост ставки).
RATE_MACRO_CORRELATION: Final = 0.5

#: Момент дефолта равномерен на ``[0.1T, T]`` — дефолт в первый же день не модель.
DEFAULT_TIME_FLOOR: Final = 0.10

#: Негативный прогноз / пересмотр рейтинга: множитель годовой PD.
NEGATIVE_OUTLOOK_FACTOR: Final = 1.35

#: База годовой PD непубличного корпоративного заёмщика по БФО ГИР БО, %.
GIRBO_BASELINE_PD_PCT: Final = 3.50
#: Консервативная база МСБ без рейтинга и без отчётности, %.
SME_BASELINE_PD_PCT: Final = 5.00
#: Разумный диапазон итоговой годовой PD, %.
MIN_ANNUAL_PD_PCT: Final = 0.05
MAX_ANNUAL_PD_PCT: Final = 95.00

#: Калибровочные якоря годовой PD по грейдам национальной шкалы (0 = AAA, 21 = D).
#: Ориентиры — статистика дефолтов национальных шкал; между якорями PD
#: интерполируется в логарифмическом пространстве (плавно по ступеням +/-).
RATING_PD_ANCHORS: Final[dict[int, Decimal]] = {
    0: Decimal("0.05"),  # AAA
    2: Decimal("0.15"),  # AA
    5: Decimal("0.45"),  # A
    8: Decimal("1.30"),  # BBB
    11: Decimal("3.80"),  # BB
    14: Decimal("9.00"),  # B
    17: Decimal("25.00"),  # CCC+
    21: Decimal("90.00"),  # D
}

#: Recovery Rate: Beta(a, b) с центром ~50% при обеспечении и ~20% без него.
COLLATERAL_RECOVERY_BETA: Final[tuple[float, float]] = (5.0, 5.0)
UNSECURED_RECOVERY_BETA: Final[tuple[float, float]] = (2.0, 8.0)

#: Стресс-тест: чувствительность PD к шоку выручки и к сдвигу ключевой ставки.
REVENUE_STRESS_SENSITIVITY: Final = 1.2
KEY_RATE_STRESS_SENSITIVITY: Final = 4.0
REVENUE_MULTIPLIER_BOUNDS: Final[tuple[float, float]] = (0.5, 3.0)
KEY_RATE_MULTIPLIER_BOUNDS: Final[tuple[float, float]] = (0.7, 2.0)

#: Рыночный G-spread облигаций эмитента к ОФЗ — дополнительный драйвер PD.
MARKET_GSPREAD_ELEVATED_BPS: Final = 600.0
MARKET_GSPREAD_STRESS_BPS: Final = 1000.0
MARKET_GSPREAD_ELEVATED_MULTIPLIER: Final = 1.25
MARKET_GSPREAD_STRESS_MULTIPLIER: Final = 1.5
#: Доля рыночной поправки для первоклассных рейтингов (AA- и выше): якорь сильнее.
PRIME_RATING_MARKET_DAMPING: Final = 0.4

#: Call-опцион: досрочный выкуп при падении ставки ниже купона более чем на 2 п.п.
CALL_TRIGGER_DROP: Final = 0.02
#: Реинвестирование остатка срока после выкупа — по ставке на 2 п.п. ниже.
CALL_REINVEST_DROP: Final = 0.02
#: Горизонт, на котором call-опцион вообще исполним (выкуп раньше погашения).
CALL_HORIZON_YEARS: Final = 1.0

SimulationImpact = Literal["positive", "negative", "neutral"]
PdAnchorSource = Literal["credit_rating", "girbo_financials", "sme_baseline"]

FloatArray = npt.NDArray[np.float64]


@dataclass(frozen=True, slots=True)
class SimulationDriver:
    """Один фактор, сдвинувший базовую вероятность дефолта.

    ``impact`` отвечает на вопрос «в какую сторону»: ``negative`` — фактор
    повышает PD (риск), ``positive`` — понижает, ``neutral`` — справочная запись
    (сама база рейтинга или отчётности).
    """

    code: str
    label: str
    impact: SimulationImpact


@dataclass(frozen=True, slots=True)
class HistogramBin:
    """Корзина гистограммы распределения доходности (проценты — Decimal)."""

    bin_start_pct: Decimal
    bin_end_pct: Decimal
    count: int
    share_pct: Decimal


@dataclass(frozen=True, slots=True)
class SimulationInput:
    """Вход симуляции: параметры выпуска, профиль эмитента и настройки модели.

    Все денежные и процентные величины — ``Decimal``; ``float`` допускается
    только там, где это геометрия горизонта/шока (``maturity_years``,
    ``revenue_shock_pct``). Отсутствующие данные эмитента — ``None``, а не ноль:
    ноль был бы утверждением о факте, которого в отчётности нет.
    """

    #: Обещанная доходность выпуска (XIRR до НДФЛ), %.
    promised_xirr_pct: Decimal
    #: Номинал, ₽ — база потерь (все итоговые метрики относительные).
    nominal: Decimal = Decimal("1000")
    #: Горизонт до погашения, лет (минимум :data:`MIN_MATURITY_YEARS`).
    maturity_years: float = 1.0
    coupon_type: CouponType | str = CouponType.FIXED
    #: Спред флоатера к ключевой ставке, п.п. (только для ``floater``).
    floater_spread_pct: Decimal | None = None
    #: Текущая ключевая ставка ЦБ РФ, % годовых.
    key_rate_pct: Decimal = Decimal("16.00")

    #: Действующий рейтинг: грейд 0..21 (:func:`domain.ratings.rating_grade`) и код.
    rating_grade: int | None = None
    rating_label: str | None = None
    has_negative_outlook: bool = False

    #: Коэффициенты ГИР БО (доли, кроме ``revenue_yoy_pct`` — проценты).
    debt_to_equity: Decimal | None = None
    debt_to_revenue: Decimal | None = None
    cash_to_short_term_debt: Decimal | None = None
    net_margin: Decimal | None = None
    negative_equity: bool = False
    revenue_yoy_pct: Decimal | None = None
    #: Медианный G-spread биржевых облигаций эмитента к ОФЗ, б.п. — рыночный стресс.
    market_gspread_bps: Decimal | None = None

    #: Юридические оговорки из PDF «Решение о выпуске».
    has_collateral: bool = False
    has_call_option: bool = False

    #: Стресс-тест: сдвиг траектории ключевой ставки, б.п.
    key_rate_shift_bps: int = 0
    #: Стресс-тест: дополнительный шок выручки/прибыли эмитента, %.
    revenue_shock_pct: float = 0.0

    n_simulations: int = DEFAULT_SIMULATIONS
    seed: int = DEFAULT_SEED


@dataclass(frozen=True, slots=True)
class SimulationResult:
    """Результат симуляции: распределение доходности, PD, драйверы и гистограмма."""

    n_simulations: int
    seed: int
    maturity_years: float
    promised_xirr_pct: Decimal
    expected_xirr_pct: Decimal
    median_xirr_pct: Decimal
    #: 5-й перцентиль распределения (VaR 95% по доходности).
    var_95_xirr_pct: Decimal
    p10_xirr_pct: Decimal
    p90_xirr_pct: Decimal
    #: Вероятность дефолта на горизонте выпуска, %.
    default_probability_pct: Decimal
    #: Вероятность досрочного выкупа по call-опциону, %.
    call_probability_pct: Decimal
    #: Принятая в модели годовая PD (после поправок и стресса), %.
    assumed_annual_pd_pct: Decimal
    #: Ожидаемый recovery rate (центр Beta-распределения), %.
    assumed_recovery_rate_pct: Decimal
    pd_anchor_source: PdAnchorSource
    drivers: tuple[SimulationDriver, ...] = ()
    histogram: tuple[HistogramBin, ...] = ()


@dataclass(frozen=True, slots=True)
class _Calibration:
    """Откалиброванная годовая PD, источник якоря, recovery и драйверы."""

    annual_pd_pct: float
    source: PdAnchorSource
    recovery_mean: float
    recovery_beta: tuple[float, float]
    drivers: tuple[SimulationDriver, ...]


def _pct(value: float) -> Decimal:
    """Округлить процент до 2 знаков (ROUND_HALF_UP, как принято в проекте)."""
    if not math.isfinite(value):
        return Decimal("0.00")
    return Decimal(str(value)).quantize(RESULT_QUANT, rounding=ROUND_HALF_UP)


def _clamp(value: float, low: float, high: float) -> float:
    """Ограничить величину отрезком ``[low, high]``."""
    return max(low, min(high, value))


def rating_annual_pd_pct(grade: int) -> float:
    """Базовая годовая PD по грейду рейтинга, % (лог-линейная интерполяция).

    Якоря — :data:`RATING_PD_ANCHORS`; между якорями PD интерполируется в
    логарифмическом пространстве, поэтому ступени ``+``/``-`` получают плавные
    промежуточные значения (``AA+`` — между ``AAA`` и ``AA``).
    """
    clamped = int(_clamp(grade, 0, len(RATING_LEVELS) - 1))
    anchors = sorted(RATING_PD_ANCHORS)
    lower = max((item for item in anchors if item <= clamped), default=anchors[0])
    upper = min((item for item in anchors if item >= clamped), default=anchors[-1])
    low_pd = float(RATING_PD_ANCHORS[lower])
    if lower == upper:
        return low_pd
    high_pd = float(RATING_PD_ANCHORS[upper])
    weight = (clamped - lower) / (upper - lower)
    return math.exp(math.log(low_pd) + weight * (math.log(high_pd) - math.log(low_pd)))


def _has_girbo(inputs: SimulationInput) -> bool:
    """Есть ли хоть один реальный показатель отчётности ГИР БО."""
    return inputs.negative_equity or any(
        value is not None
        for value in (
            inputs.debt_to_equity,
            inputs.debt_to_revenue,
            inputs.cash_to_short_term_debt,
            inputs.net_margin,
            inputs.revenue_yoy_pct,
        )
    )


def _financial_drivers(inputs: SimulationInput, drivers: list[SimulationDriver]) -> float:
    """Множитель PD по коэффициентам ГИР БО; каждый сработавший фактор — драйвер."""
    multiplier = 1.0
    if inputs.negative_equity:
        multiplier *= 2.2
        drivers.append(
            SimulationDriver(
                code="negative_equity",
                label="Отрицательный собственный капитал: PD ×2.20",
                impact="negative",
            )
        )
    if inputs.debt_to_revenue is not None and inputs.debt_to_revenue > Decimal("3"):
        multiplier *= 1.6
        drivers.append(
            SimulationDriver(
                code="debt_to_revenue_critical",
                label=f"Долг/выручка = {inputs.debt_to_revenue:.2f} (> 3): PD ×1.60",
                impact="negative",
            )
        )
    if inputs.debt_to_equity is not None and inputs.debt_to_equity > Decimal("4"):
        multiplier *= 1.4
        drivers.append(
            SimulationDriver(
                code="leverage_critical",
                label=f"Долг/капитал = {inputs.debt_to_equity:.2f} (> 4): PD ×1.40",
                impact="negative",
            )
        )
    if inputs.cash_to_short_term_debt is not None and inputs.cash_to_short_term_debt < Decimal(
        "0.2"
    ):
        multiplier *= 1.3
        drivers.append(
            SimulationDriver(
                code="cash_coverage_low",
                label="Деньги покрывают менее 20% краткосрочного долга: PD ×1.30",
                impact="negative",
            )
        )
    if inputs.net_margin is not None and inputs.net_margin < Decimal("0"):
        multiplier *= 1.35
        drivers.append(
            SimulationDriver(
                code="net_loss",
                label="Убыток по последнему отчётному году: PD ×1.35",
                impact="negative",
            )
        )
    if inputs.revenue_yoy_pct is not None and inputs.revenue_yoy_pct < Decimal("-15"):
        multiplier *= 1.25
        drivers.append(
            SimulationDriver(
                code="revenue_drop",
                label=(
                    f"Падение выручки {inputs.revenue_yoy_pct:.1f}% год к году (< -15%): PD ×1.25"
                ),
                impact="negative",
            )
        )
    strong_balance = (
        inputs.debt_to_equity is not None
        and inputs.debt_to_equity < Decimal("0.5")
        and inputs.net_margin is not None
        and inputs.net_margin > Decimal("0.05")
    )
    if strong_balance:
        multiplier *= 0.65
        drivers.append(
            SimulationDriver(
                code="strong_balance",
                label="Низкий долг (долг/капитал < 0.5) и рентабельность > 5%: PD ×0.65",
                impact="positive",
            )
        )
    return multiplier


def _market_driver(
    inputs: SimulationInput, pd_pct: float, drivers: list[SimulationDriver]
) -> float:
    """Поправка PD на рыночный стресс по G-spread облигаций эмитента к ОФЗ.

    Рынок оценивает кредитный риск раньше годовой отчётности, поэтому спред
    ``>= 600 б.п.`` повышает PD, а ``>= 1000 б.п.`` — усиливает. Для рейтингов
    ``AA-`` и выше поправка демпфируется: подтверждённый рейтинговый якорь
    не должен переворачиваться одномоментным рыночным движением.
    """
    gspread = inputs.market_gspread_bps
    if gspread is None:
        return pd_pct
    spread = float(gspread)
    multiplier = 1.0
    if spread >= MARKET_GSPREAD_STRESS_BPS:
        multiplier = MARKET_GSPREAD_STRESS_MULTIPLIER
    elif spread >= MARKET_GSPREAD_ELEVATED_BPS:
        multiplier = MARKET_GSPREAD_ELEVATED_MULTIPLIER
    if multiplier == 1.0:
        return pd_pct

    prime = inputs.rating_grade is not None and 0 <= inputs.rating_grade <= GRADE_PRIME_MAX
    applied = 1.0 + (multiplier - 1.0) * PRIME_RATING_MARKET_DAMPING if prime else multiplier
    note = f"; рейтинг {inputs.rating_label or 'AA-/AAA'} ограничивает поправку" if prime else ""
    drivers.append(
        SimulationDriver(
            code="market_gspread_stress",
            label=(f"Рыночный G-spread облигаций {spread:.0f} б.п.: PD ×{applied:.2f}{note}"),
            impact="negative",
        )
    )
    return _clamp(pd_pct * applied, MIN_ANNUAL_PD_PCT, MAX_ANNUAL_PD_PCT)


def _calibrate(inputs: SimulationInput) -> _Calibration:
    """Определить годовую PD: рейтинг → БФО ГИР БО → консервативная база МСБ."""
    drivers: list[SimulationDriver] = []
    pd_pct: float
    source: PdAnchorSource

    rated = inputs.rating_grade is not None and 0 <= inputs.rating_grade <= len(RATING_LEVELS) - 1
    if rated and inputs.rating_grade is not None:
        pd_pct = rating_annual_pd_pct(inputs.rating_grade)
        source = "credit_rating"
        label = inputs.rating_label or RATING_LEVELS[inputs.rating_grade]
        drivers.append(
            SimulationDriver(
                code="rating_anchor",
                label=f"Базовая годовая PD по рейтингу {label}: {pd_pct:.2f}%",
                impact="neutral",
            )
        )
        if inputs.has_negative_outlook:
            pd_pct *= NEGATIVE_OUTLOOK_FACTOR
            drivers.append(
                SimulationDriver(
                    code="rating_outlook_negative",
                    label=(
                        "Негативный прогноз / пересмотр рейтинга: "
                        f"PD ×{NEGATIVE_OUTLOOK_FACTOR:.2f}"
                    ),
                    impact="negative",
                )
            )
    elif _has_girbo(inputs):
        pd_pct = GIRBO_BASELINE_PD_PCT
        source = "girbo_financials"
        drivers.append(
            SimulationDriver(
                code="financials_anchor",
                label=(
                    "Рейтинга нет, база непубличного заёмщика по БФО ГИР БО: "
                    f"{GIRBO_BASELINE_PD_PCT:.2f}%"
                ),
                impact="neutral",
            )
        )
        pd_pct *= _financial_drivers(inputs, drivers)
    else:
        pd_pct = SME_BASELINE_PD_PCT
        source = "sme_baseline"
        drivers.append(
            SimulationDriver(
                code="sme_baseline",
                label=(
                    "Нет ни рейтинга, ни отчётности ГИР БО: консервативная база МСБ "
                    f"{SME_BASELINE_PD_PCT:.2f}%"
                ),
                impact="negative",
            )
        )

    pd_pct = _market_driver(inputs, pd_pct, drivers)
    pd_pct = _clamp(pd_pct, MIN_ANNUAL_PD_PCT, MAX_ANNUAL_PD_PCT)
    return _apply_stress(inputs, pd_pct, source, drivers)


def _apply_stress(
    inputs: SimulationInput,
    pd_pct: float,
    source: PdAnchorSource,
    drivers: list[SimulationDriver],
) -> _Calibration:
    """Применить стресс-тест (шок выручки и сдвиг ставки) и recovery rate."""
    if inputs.revenue_shock_pct:
        revenue_multiplier = _clamp(
            1.0 - inputs.revenue_shock_pct / 100.0 * REVENUE_STRESS_SENSITIVITY,
            *REVENUE_MULTIPLIER_BOUNDS,
        )
        pd_pct = _clamp(pd_pct * revenue_multiplier, MIN_ANNUAL_PD_PCT, MAX_ANNUAL_PD_PCT)
        drivers.append(
            SimulationDriver(
                code="stress_revenue_shock",
                label=(
                    f"Стресс выручки {inputs.revenue_shock_pct:+.0f}%: PD ×{revenue_multiplier:.2f}"
                ),
                impact="negative" if inputs.revenue_shock_pct < 0 else "positive",
            )
        )

    if inputs.key_rate_shift_bps:
        rate_multiplier = _clamp(
            1.0 + inputs.key_rate_shift_bps / 10_000.0 * KEY_RATE_STRESS_SENSITIVITY,
            *KEY_RATE_MULTIPLIER_BOUNDS,
        )
        pd_pct = _clamp(pd_pct * rate_multiplier, MIN_ANNUAL_PD_PCT, MAX_ANNUAL_PD_PCT)
        drivers.append(
            SimulationDriver(
                code="stress_key_rate_shift",
                label=(
                    f"Сдвиг ключевой ставки {inputs.key_rate_shift_bps:+d} б.п.: "
                    f"PD ×{rate_multiplier:.2f}"
                ),
                impact="negative" if inputs.key_rate_shift_bps > 0 else "positive",
            )
        )

    beta = COLLATERAL_RECOVERY_BETA if inputs.has_collateral else UNSECURED_RECOVERY_BETA
    recovery_mean = beta[0] / (beta[0] + beta[1])
    collateral_label = (
        f"Обеспечение / поручительство: ожидаемое возмещение ~{recovery_mean:.0%} номинала"
        if inputs.has_collateral
        else f"Без обеспечения: ожидаемое возмещение ~{recovery_mean:.0%} номинала"
    )
    drivers.append(
        SimulationDriver(
            code="collateral" if inputs.has_collateral else "no_collateral",
            label=collateral_label,
            impact="positive" if inputs.has_collateral else "negative",
        )
    )
    return _Calibration(
        annual_pd_pct=pd_pct,
        source=source,
        recovery_mean=recovery_mean,
        recovery_beta=beta,
        drivers=tuple(drivers),
    )


def _horizon_pd(annual_pd: float, horizon_years: float) -> float:
    """Вероятность дефолта на горизонте: ``1 - (1 - PD_annual)^T``."""
    annual = _clamp(annual_pd, 1e-9, 1.0 - 1e-9)
    horizon = 1.0 - (1.0 - annual) ** horizon_years
    return _clamp(horizon, 1e-9, 1.0 - 1e-12)


def _annualize(wealth: FloatArray, horizon_years: float) -> FloatArray:
    """Привести фактор прироста капитала к годовой доходности (CAGR, доля).

    Нулевое благосостояние на горизонте — потеря всего вложенного: доходность
    ограничивается снизу ``-100%``.
    """
    safe = np.clip(wealth, 0.0, None)
    annualized = np.power(safe, 1.0 / horizon_years) - 1.0
    return np.where(wealth <= 0.0, -1.0, annualized)


def _rate_path(
    key_rate: float, horizon_years: float, macro: FloatArray, idio: FloatArray, shift: float
) -> tuple[FloatArray, FloatArray]:
    """Средняя и конечная ключевая ставка на горизонте (процесс Орнштейна—Уленбека).

    Возврат идёт к текущему уровню ставки, волатильность — 2.5 п.п. годовых,
    корреляция с макро-фактором отрицательная: макро-стресс = рост ставки.
    ``shift`` — явный сдвиг стресс-теста в долях (не б.п.).
    """
    vol = (
        RATE_VOL_PP
        / 100.0
        * math.sqrt(
            (1.0 - math.exp(-2.0 * RATE_MEAN_REVERSION * horizon_years))
            / (2.0 * RATE_MEAN_REVERSION)
        )
    )
    correlation = RATE_MACRO_CORRELATION
    shock = -correlation * macro + math.sqrt(1.0 - correlation**2) * idio
    end_rate = np.clip(key_rate + vol * shock + shift, 0.0, None)
    average = np.clip((key_rate + end_rate) / 2.0, 0.0, None)
    return average, end_rate


def run_monte_carlo(inputs: SimulationInput) -> SimulationResult:
    """Смоделировать распределение доходности ЦФА с учётом кредитного риска.

    Чистая функция: одинаковый вход (включая ``seed``) даёт одинаковый выход,
    никаких обращений к БД, сети или файлам. Возвращает распределение годовой
    доходности (перцентили, VaR 95%), вероятность дефолта и досрочного выкупа,
    принятые допущения (годовая PD, recovery rate, источник якоря) и гистограмму
    для графика.
    """
    if inputs.n_simulations < 1:
        msg = "n_simulations: ожидается положительное число сценариев"
        raise ValueError(msg)
    if inputs.promised_xirr_pct < Decimal("0"):
        msg = "promised_xirr_pct: обещанная доходность не может быть отрицательной"
        raise ValueError(msg)

    calibration = _calibrate(inputs)
    horizon = max(MIN_MATURITY_YEARS, float(inputs.maturity_years))
    n = inputs.n_simulations
    promised = float(inputs.promised_xirr_pct) / 100.0
    key_rate = float(inputs.key_rate_pct) / 100.0

    rng = np.random.default_rng(inputs.seed)
    macro = rng.standard_normal(n)
    idiosyncratic = rng.standard_normal(n)
    rate_idiosyncratic = rng.standard_normal(n)
    default_time = rng.uniform(DEFAULT_TIME_FLOOR * horizon, horizon, n)
    recovery = rng.beta(calibration.recovery_beta[0], calibration.recovery_beta[1], n)

    independent = (
        math.sqrt(ASSET_CORRELATION) * macro + math.sqrt(1.0 - ASSET_CORRELATION) * idiosyncratic
    )
    threshold = NormalDist().inv_cdf(_horizon_pd(calibration.annual_pd_pct / 100.0, horizon))
    defaulted = independent < threshold

    rate_average, rate_end = _rate_path(
        key_rate, horizon, macro, rate_idiosyncratic, inputs.key_rate_shift_bps / 10_000.0
    )

    coupon_type = CouponType(inputs.coupon_type)
    spread = 0.0 if inputs.floater_spread_pct is None else float(inputs.floater_spread_pct) / 100.0
    if coupon_type is CouponType.FLOATER:
        performing_rate = np.clip(rate_average + spread, 0.0, None)
    else:
        performing_rate = np.full(n, promised)

    accrued = np.zeros(n) if coupon_type is CouponType.DISCOUNT else performing_rate * default_time
    default_wealth = accrued + recovery

    call_mask = np.zeros(n, dtype=bool)
    weights = np.power(1.0 + performing_rate, horizon)
    if inputs.has_call_option and horizon > CALL_HORIZON_YEARS:
        reinvest = np.clip(performing_rate - CALL_REINVEST_DROP, 0.0, None)
        call_mask = (~defaulted) & (rate_end < performing_rate - CALL_TRIGGER_DROP)
        weights = np.where(
            call_mask,
            np.power(1.0 + performing_rate, CALL_HORIZON_YEARS)
            * np.power(1.0 + reinvest, horizon - CALL_HORIZON_YEARS),
            weights,
        )

    wealth = np.where(defaulted, default_wealth, weights)
    returns_pct = _annualize(wealth, horizon) * 100.0

    percentile_5, percentile_10, percentile_50, percentile_90 = (
        float(value) for value in np.percentile(returns_pct, [5.0, 10.0, 50.0, 90.0])
    )
    counts, edges = np.histogram(returns_pct, bins=HISTOGRAM_BINS)
    histogram = tuple(
        HistogramBin(
            bin_start_pct=_pct(float(edges[index])),
            bin_end_pct=_pct(float(edges[index + 1])),
            count=int(counts[index]),
            share_pct=_pct(int(counts[index]) / n * 100.0),
        )
        for index in range(len(counts))
    )

    return SimulationResult(
        n_simulations=n,
        seed=inputs.seed,
        maturity_years=horizon,
        promised_xirr_pct=_pct(float(inputs.promised_xirr_pct)),
        expected_xirr_pct=_pct(float(np.mean(returns_pct))),
        median_xirr_pct=_pct(percentile_50),
        var_95_xirr_pct=_pct(percentile_5),
        p10_xirr_pct=_pct(percentile_10),
        p90_xirr_pct=_pct(percentile_90),
        default_probability_pct=_pct(float(np.mean(defaulted)) * 100.0),
        call_probability_pct=_pct(float(np.mean(call_mask)) * 100.0),
        assumed_annual_pd_pct=_pct(calibration.annual_pd_pct),
        assumed_recovery_rate_pct=_pct(calibration.recovery_mean * 100.0),
        pd_anchor_source=calibration.source,
        drivers=calibration.drivers,
        histogram=histogram,
    )
