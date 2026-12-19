"""Объяснимый риск-скоринг: «светофор» low / medium / high + причины.

Два режима, оба полностью детерминированные и объяснимые:

* **скоринг выпуска** (:func:`assess_risk`) — балльная модель «издалека»:
  рейтинг, масштаб бизнеса, условия выпуска. Оставлен для обратной совместимости
  и seed-данных;
* **светофор эмитента на данных ГИР БО** (:func:`score_issuer`) — правила на
  коэффициентах отчётности (:mod:`domain.ratios`), сигналах долговой спирали
  (:mod:`domain.debt_spiral`) и действующих кредитных рейтингах
  (:mod:`domain.ratings`). Именно он материализуется в `issuers.risk_level` /
  `issuers.risk_reasons` и отдаётся в карточке эмитента.

Калибровка «светофора» рейтингами (этап 3Б-2) и пересборка v2 (этап 5.1):

* наличие **инвестиционного рейтинга** (``BBB-``/``ruBBB-`` и выше) делает
  серийные размещения ЦФА и высокий объём ЦФА рутинным фондированием (``info``):
  крупный регулярный эмитент не должен получать штраф за сам факт частых
  выпусков;
* штраф за риск рефинансирования включается **только в связке**: частые выпуски
  + отсутствие инвестиционного рейтинга + (слабая ликвидность / высокая доля
  краткосрочного долга / рост стоимости новых выпусков);
* добавлены кредитные коэффициенты ГИР БО v2: покрытие процентов
  (``EBIT / проценты к уплате``), нагрузка дебиторской задолженностью;
* добавлен **рыночный барометр** — медианный G-spread биржевых облигаций
  эмитента к кривой ОФЗ (:mod:`domain.market_risk`): ``>= 600 б.п.`` — заметный
  рыночный риск, ``>= 1000 б.п.`` — сильный рыночный стресс.

Блок Б (тип эмитента, баланс факторов, пробелы данных):

* **тип эмитента** (:mod:`domain.issuer_kind`, ``bank`` / ``spv`` / ``leasing`` /
  ``corporate``) выбирает применимые пороги: к SPV не применяются промышленные
  долг/капитал, долг/выручка, дебиторка и объём ЦФА к капиталу; у лизинга
  пороги долг/капитал выше, а долг/выручка и дебиторка не оцениваются как у
  производства; банк оценивается по рейтингу и рынку, а не по форме ГИР БО;
* **один риск учитывается один раз** — факторы группируются
  (:data:`FACTOR_RISK_GROUPS`), а «сочетание спирали» требует двух
  *независимых* групп сигналов (:data:`SPIRAL_RISK_GROUPS`);
* **контрбаланс рейтинга** — один косвенный фактор ``high`` не делает эмитента
  с инвестиционным рейтингом ``high`` (для ``AA-`` и выше — ``info``);
* **пробелы данных** — отсутствие облигационного бенчмарка это ``data_gap``
  (``info``), а не признак давления рефинансирования.

Принципы:

* **прозрачность** — каждый фактор несёт код, серьёзность, заголовок и
  расшифровку (какие суммы и пороги сработали);
* **детерминизм** — одинаковый вход даёт одинаковый выход (без рандома и «текущего времени»);
* **отсутствие «магии»** — пороги вынесены в именованные константы и описаны
  в `docs/domain-glossary.md`. Модель rule-based; ML-скоринг следующего этапа
  будет сравниваться с этой базой.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from domain.arbitration import (
    BankCapitalSnapshot,
    LitigationSnapshot,
    evaluate_arbitration_risk,
)
from domain.debt_spiral import (
    DFA_VOLUME_CODE,
    FUNDING_COST_CODE,
    REFINANCING_CODE,
    SERIAL_CODE,
    DebtSpiralAssessment,
    DfaIssueSnapshot,
    detect_debt_spiral,
)
from domain.issuer_kind import (
    ISSUER_KIND_LABELS,
    IssuerKind,
    IssuerKindClassification,
    classify_issuer,
)
from domain.money import ZERO, ensure_decimal, format_rub, safe_divide
from domain.ratings import (
    GRADE_INVESTMENT_MAX,
    GRADE_PRIME_MAX,
    GRADE_STRONG_MAX,
    IssuerRatingSnapshot,
    active_ratings,
    best_active_rating,
    rating_grade,
    withdrawn_ratings,
    worst_active_rating,
)
from domain.ratios import FinancialRatios, FinancialYear, compute_financial_ratios
from domain.types import CouponType, RatingQuality, RiskLevel, RiskSeverity, ValidationStatus

SCORE_HIGH_THRESHOLD = 55
SCORE_MEDIUM_THRESHOLD = 25
MAX_SCORE = 100

# Масштаб бизнеса (выручка, ₽)
REVENUE_SMALL = Decimal("1000000000")  # 1 млрд
REVENUE_MEDIUM = Decimal("10000000000")  # 10 млрд

# Долговая нагрузка (Debt / Equity)
DEBT_TO_EQUITY_CRITICAL = Decimal("3")
DEBT_TO_EQUITY_ELEVATED = Decimal("1.5")

# Судебные риски (сумма активных исков / выручка)
LAWSUITS_CRITICAL = Decimal("0.10")
LAWSUITS_ELEVATED = Decimal("0.03")

# Рентабельность по чистой прибыли
NET_MARGIN_LOW = Decimal("0.02")

# Объём выпуска (₽) — прокси ликвидности
ISSUE_VOLUME_LOW = Decimal("300000000")  # 300 млн
ISSUE_VOLUME_MODERATE = Decimal("1000000000")  # 1 млрд

# Горизонт до погашения, после которого добавляется риск процентной ставки
LONG_MATURITY_DAYS = 3 * 365

RATING_SCORES: dict[str, int] = {
    "AAA": 0,
    "AA": 8,
    "A": 18,
    "BBB": 32,
    "BB": 50,
    "B": 62,
    "CCC": 75,
    "CC": 80,
    "C": 85,
    "D": 95,
}

_RATING_PREFIXES: tuple[str, ...] = (
    "AAA",
    "AA",
    "A",
    "BBB",
    "BB",
    "B",
    "CCC",
    "CC",
    "C",
    "D",
)
_RATING_NOISE = re.compile(r"(RU|RUS|АКРА|ЭКСПЕРТ|РА|ЭРА|[^A-Z])")


@dataclass(frozen=True, slots=True)
class IssuerRiskInput:
    """Финансовый и кредитный профиль эмитента (последний доступный год)."""

    inn: str
    name: str = ""
    credit_rating: str | None = None
    revenue: Decimal | None = None
    net_profit: Decimal | None = None
    total_debt: Decimal | None = None
    equity: Decimal | None = None
    active_lawsuits_sum: Decimal | None = None


@dataclass(frozen=True, slots=True)
class IssueRiskInput:
    """Параметры конкретного выпуска, влияющие на риск.

    Флаги выпуска согласованы с :class:`domain.monte_carlo.SimulationInput`:
    обеспечение (``has_collateral``) снижает потери при дефолте и потому
    смягчает риск, put-опцион даёт инвестору право досрочного погашения,
    call-опцион — право эмитента выкупить выпуск, ``is_qualified_only``
    сужает круг инвесторов. ``None`` в ``has_collateral`` — «в документе не
    указано» (пробел данных, а не отсутствие обеспечения).
    """

    coupon_type: CouponType = CouponType.FIXED
    nominal: Decimal = Decimal("1000")
    issue_volume: Decimal | None = None
    placement_date: date | None = None
    maturity_date: date | None = None
    is_qualified_only: bool = False
    has_call_option: bool = False
    has_put_option: bool = False
    has_collateral: bool | None = None
    validation_status: ValidationStatus = ValidationStatus.VALIDATED
    spread_to_benchmark_bps: Decimal | None = None


@dataclass(frozen=True, slots=True)
class RiskReason:
    """Одна причина риска: формулировка и вклад в балл."""

    text: str
    points: int


@dataclass(frozen=True, slots=True)
class RiskAssessment:
    """Результат скоринга: уровень, накопленный балл и перечень причин."""

    level: RiskLevel
    score: int
    reasons: tuple[RiskReason, ...] = ()

    @property
    def is_investment_grade(self) -> bool:
        """Условно «инвестиционный» уровень (низкий риск)."""
        return self.level is RiskLevel.LOW

    @property
    def reason_texts(self) -> tuple[str, ...]:
        """Причины в формате «формулировка (+балл)» — для UI и логов."""
        return tuple(f"{reason.text} ({reason.points:+d})" for reason in self.reasons)


def normalize_rating(credit_rating: str) -> str:
    """Привести рейтинг к «голой» шкале: `ruAA+ (АКРА)` -> `AA`."""
    cleaned = credit_rating.strip().upper()
    cleaned = _RATING_NOISE.sub("", cleaned)
    return cleaned


def rating_base_score(credit_rating: str | None) -> int | None:
    """Базовый балл по кредитному рейтингу (None — рейтинг не распознан)."""
    if credit_rating is None:
        return None
    normalized = normalize_rating(credit_rating)
    if not normalized:
        return None
    for prefix in _RATING_PREFIXES:
        if normalized.startswith(prefix):
            return RATING_SCORES[prefix]
    return None


def _level_from_score(score: int) -> RiskLevel:
    if score >= SCORE_HIGH_THRESHOLD:
        return RiskLevel.HIGH
    if score >= SCORE_MEDIUM_THRESHOLD:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW


class _ScoreBuilder:
    """Внутренний накопитель баллов и текстовых причин."""

    __slots__ = ("_reasons", "_score")

    def __init__(self) -> None:
        self._score = 0
        self._reasons: list[RiskReason] = []

    def add(self, points: int, reason: str) -> None:
        if points <= 0:
            return
        self._score += points
        self._reasons.append(RiskReason(text=reason, points=points))

    def credit(self, points: int, reason: str) -> None:
        """Смягчающий фактор: уменьшить балл и объяснить, почему он снижен."""
        if points <= 0:
            return
        self._score -= points
        self._reasons.append(RiskReason(text=reason, points=-points))

    def note(self, reason: str) -> None:
        """Пробел данных: показать в объяснении, но не менять балл."""
        self._reasons.append(RiskReason(text=reason, points=0))

    @property
    def score(self) -> int:
        return min(max(self._score, 0), MAX_SCORE)

    def build(self) -> RiskAssessment:
        return RiskAssessment(
            level=_level_from_score(self.score),
            score=self.score,
            reasons=tuple(self._reasons),
        )


def _add_issuer_factors(builder: _ScoreBuilder, issuer: IssuerRiskInput) -> None:
    rating_score = rating_base_score(issuer.credit_rating)
    if issuer.credit_rating is None:
        builder.add(45, "Нет действующего кредитного рейтинга")
    elif rating_score is None:
        builder.add(35, f"Нераспознанный формат рейтинга «{issuer.credit_rating}»")
    else:
        builder.add(rating_score, f"Кредитный рейтинг {issuer.credit_rating}")

    if issuer.revenue is None or issuer.net_profit is None:
        builder.add(15, "Финансовая отчётность (ГИР БО) не загружена")
        return

    revenue = ensure_decimal(issuer.revenue, field="revenue")
    net_profit = ensure_decimal(issuer.net_profit, field="net_profit")

    if revenue < REVENUE_SMALL:
        builder.add(10, "Выручка менее 1 млрд ₽ — ограниченный масштаб бизнеса")
    elif revenue < REVENUE_MEDIUM:
        builder.add(5, "Выручка 1–10 млрд ₽ — средний масштаб бизнеса")

    if net_profit < ZERO:
        builder.add(18, "Убыток по последнему отчётному году")
    elif revenue > ZERO and safe_divide(net_profit, revenue) < NET_MARGIN_LOW:
        builder.add(8, "Рентабельность по чистой прибыли ниже 2%")

    if issuer.total_debt is not None and issuer.equity is not None:
        debt = ensure_decimal(issuer.total_debt, field="total_debt")
        equity = ensure_decimal(issuer.equity, field="equity")
        if equity <= ZERO:
            builder.add(20, "Отрицательный или нулевой собственный капитал")
        else:
            ratio = safe_divide(debt, equity)
            if ratio > DEBT_TO_EQUITY_CRITICAL:
                builder.add(15, f"Высокая долговая нагрузка: долг/капитал = {ratio:.2f}")
            elif ratio > DEBT_TO_EQUITY_ELEVATED:
                builder.add(8, f"Повышенная долговая нагрузка: долг/капитал = {ratio:.2f}")

    if issuer.active_lawsuits_sum is not None and revenue > ZERO:
        lawsuits = ensure_decimal(issuer.active_lawsuits_sum, field="active_lawsuits_sum")
        lawsuits_ratio = safe_divide(lawsuits, revenue)
        if lawsuits_ratio > LAWSUITS_CRITICAL:
            builder.add(15, f"Активные иски превышают 10% выручки ({lawsuits_ratio:.1%})")
        elif lawsuits_ratio > LAWSUITS_ELEVATED:
            builder.add(7, f"Активные иски 3–10% выручки ({lawsuits_ratio:.1%})")


def _add_issue_factors(
    builder: _ScoreBuilder, issue: IssueRiskInput, *, reference_date: date | None
) -> None:
    if issue.coupon_type is CouponType.FLOATER:
        builder.add(4, "Плавающий купон: будущие выплаты не определены")
    elif issue.coupon_type is CouponType.DISCOUNT:
        builder.add(2, "Дисконтный выпуск: доход зависит от удержания до погашения")

    if issue.is_qualified_only:
        builder.add(6, "Выпуск доступен только квалифицированным инвесторам")
    if issue.has_call_option:
        builder.add(10, "Call-опцион: эмитент может выкупить выпуск досрочно")
    if issue.has_put_option:
        builder.credit(4, "Put-опцион: досрочное погашение по требованию владельца")
    if issue.has_collateral is True:
        builder.credit(10, "Выпуск обеспечен (залог/поручительство) — потери при дефолте ниже")
    elif issue.has_collateral is None:
        builder.note("Пробел данных: наличие обеспечения в документе не указано")

    if issue.maturity_date is not None and reference_date is not None:
        horizon_days = (issue.maturity_date - reference_date).days
        if horizon_days > LONG_MATURITY_DAYS:
            builder.add(5, "Срок до погашения превышает 3 года")

    if issue.issue_volume is not None:
        volume = ensure_decimal(issue.issue_volume, field="issue_volume")
        if volume < ISSUE_VOLUME_LOW:
            builder.add(8, "Объём выпуска менее 300 млн ₽ — низкая ликвидность")
        elif volume < ISSUE_VOLUME_MODERATE:
            builder.add(3, "Объём выпуска менее 1 млрд ₽")

    if issue.spread_to_benchmark_bps is None:
        builder.note("Пробел данных: нет облигационного бенчмарка эмитента на Мосбирже")
    elif ensure_decimal(issue.spread_to_benchmark_bps, field="spread") < ZERO:
        builder.add(10, "Доходность ЦФА ниже доходности облигаций эмитента")

    if issue.validation_status is ValidationStatus.REQUIRES_REVIEW:
        builder.add(12, "Нормализованные данные требуют ручной проверки")
    elif issue.validation_status is ValidationStatus.DRAFT:
        builder.add(8, "Данные выпуска не прошли валидацию")
    elif issue.validation_status is ValidationStatus.REJECTED:
        builder.add(25, "Выпуск помечен как некорректный (rejected)")


def assess_issuer_risk(issuer: IssuerRiskInput) -> RiskAssessment:
    """Риск эмитента без привязки к конкретному выпуску (для карточки эмитента)."""
    builder = _ScoreBuilder()
    _add_issuer_factors(builder, issuer)
    return builder.build()


def assess_risk(
    issuer: IssuerRiskInput,
    issue: IssueRiskInput | None = None,
    *,
    reference_date: date | None = None,
) -> RiskAssessment:
    """Комплексная оценка риска эмитента (и выпуска, если он передан)."""
    builder = _ScoreBuilder()
    _add_issuer_factors(builder, issuer)
    if issue is not None:
        _add_issue_factors(builder, issue, reference_date=reference_date)
    return builder.build()


# ---------------------------------------------------------------------------
# «Светофор» эмитента на данных ГИР БО (шаг 2Г-2)
# ---------------------------------------------------------------------------

#: Долг / собственный капитал: повышенная и критическая нагрузка.
LEVERAGE_ELEVATED = Decimal("2")
LEVERAGE_CRITICAL = Decimal("4")

#: Долг / выручка: повышенная и критическая нагрузка.
DEBT_REVENUE_ELEVATED = Decimal("1.5")
DEBT_REVENUE_CRITICAL = Decimal("3")

#: Доля краткосрочного долга, после которой важен запас денег.
SHORT_TERM_DEBT_SHARE_HIGH = Decimal("0.7")
#: Покрытие краткосрочного долга деньгами ниже этого уровня считается низким.
CASH_COVERAGE_LOW = Decimal("0.5")

#: Покрытие процентов (EBIT / проценты к уплате): предупреждение и критический уровень.
INTEREST_COVERAGE_LOW = Decimal("1.5")
INTEREST_COVERAGE_CRITICAL = Decimal("1.0")
#: Покрытие процентов, при котором долг обслуживается с большим запасом.
INTEREST_COVERAGE_STRONG = Decimal("4")

#: Дебиторская задолженность к выручке, после которой нагрузка считается высокой.
RECEIVABLES_TO_REVENUE_HIGH = Decimal("0.5")
#: Опережение роста дебиторки над выручкой, п.п., при котором это аномалия.
RECEIVABLES_GROWTH_GAP_PP = Decimal("30")

#: Рыночный G-spread облигаций эмитента к ОФЗ: заметный риск и сильный стресс, б.п.
MARKET_GSPREAD_ELEVATED_BPS = Decimal("600")
MARKET_GSPREAD_STRESS_BPS = Decimal("1000")
#: Спред, ниже которого рынок оценивает риск умеренно (справочный фактор).
MARKET_GSPREAD_MONITORED_BPS = Decimal("300")

#: Долг / собственный капитал, ниже которого покрытие считается сильным.
STRONG_DEBT_TO_EQUITY = Decimal("0.5")
#: Покрытие краткосрочного долга деньгами для «сильного» баланса.
STRONG_CASH_COVERAGE = Decimal("1")

#: Падение выручки год к году, % (отрицательное значение).
REVENUE_DROP_PERCENT = Decimal("-20")

#: «Крупный» убыток: доля от выручки (или капитала, если выручки нет).
MATERIAL_LOSS_SHARE = Decimal("0.1")

#: Сколько сигналов долговой спирали переводят эмитента в «красную» зону.
SPIRAL_COMBO_SIGNALS = 2

#: Сигналы, которые описывают **рисунок фондирования** (частота выпусков,
#: перекладывание долга встык, рост ставки, объём ЦФА). Для крупного или
#: рейтингованного эмитента это наблюдаемые факты регулярной программы
#: заимствований, а не автоматический риск: штраф включается только при
#: подтверждённом давлении рефинансирования и отсутствии запаса прочности.
ROUTINE_FUNDING_CODES: tuple[str, ...] = (
    SERIAL_CODE,
    DFA_VOLUME_CODE,
    REFINANCING_CODE,
    FUNDING_COST_CODE,
)

#: Вклад фактора в балл скоринга (для совместимости с UI «оценка N/100»).
FACTOR_POINTS: dict[RiskSeverity, int] = {
    RiskSeverity.HIGH: 40,
    RiskSeverity.MEDIUM: 18,
    RiskSeverity.LOW: 5,
    RiskSeverity.INFO: 0,
}

#: Код фактора-пробела данных (отсутствие бенчмарка, отчётности и т.п.).
DATA_GAP_CODE = "data_gap"
#: Код справочного фактора о типе эмитента (bank / spv / leasing / corporate).
ISSUER_KIND_CODE = "issuer_kind"

#: Коды факторов, которые означают **пробел данных**, а не подтверждённый риск.
#: Используются сервисами, чтобы отличить «данных нет» от «риск medium/high».
DATA_GAP_CODES: frozenset[str] = frozenset(
    {
        DATA_GAP_CODE,
        "financials_missing",
        "financials_not_disclosed_bank",
        "financials_not_disclosed_spv",
        "financials_not_disclosed_public",
        "financials_not_applicable_bank",
        "credit_rating_missing",
    }
)

#: Справочные коды, которые сами по себе не подтверждают оценку риска
#: (пробелы данных и тип эмитента). Если в факторах эмитента нет ничего, кроме
#: них, риск считается «данных недостаточно», а не подтверждённым.
NEUTRAL_FACTOR_CODES: frozenset[str] = DATA_GAP_CODES | frozenset({ISSUER_KIND_CODE})

#: Лизинговый баланс: долг/капитал структурно выше промышленного, а долг/выручка
#: и дебиторка/выручка не сопоставимы с производственным бизнесом.
LEASING_LEVERAGE_ELEVATED = Decimal("8")
LEASING_LEVERAGE_CRITICAL = Decimal("12")
#: Активные ЦФА лизинговой компании к капиталу: порог выше промышленного (50%).
LEASING_DFA_TO_EQUITY_THRESHOLD = Decimal("1")

#: Группы риска для дедупликации: один и тот же риск (например, долг/капитал и
#: долг/выручка) не засчитывается дважды как независимый «тяжёлый» сигнал.
FACTOR_RISK_GROUPS: dict[str, str] = {
    "negative_equity": "leverage",
    "leverage_critical": "leverage",
    "leverage_elevated": "leverage",
    "debt_to_revenue_critical": "leverage",
    "debt_to_revenue_elevated": "leverage",
    "net_loss": "profitability",
    "loss_with_high_debt": "profitability",
    "revenue_drop": "profitability",
    "interest_coverage_critical": "debt_service",
    "interest_coverage_low": "debt_service",
    "short_term_debt_pressure": "liquidity",
    "receivables_high": "receivables",
    "receivables_growth_outpacing_revenue": "receivables",
    REFINANCING_CODE: "refinancing",
    SERIAL_CODE: "refinancing",
    FUNDING_COST_CODE: "funding_cost",
    DFA_VOLUME_CODE: "dfa_volume",
    "debt_spiral_combination": "spiral_combo",
    "market_gspread_stress": "market_spread",
    "market_gspread_elevated": "market_spread",
    "rating_distressed": "rating",
    "rating_speculative": "rating",
    "arbitration_active_high": "arbitration",
    "arbitration_active_medium": "arbitration",
    "arbitration_acceleration_high": "arbitration",
    "arbitration_acceleration_medium": "arbitration",
    "arbitration_bank_capital_critical": "arbitration",
    "arbitration_bank_capital_elevated": "arbitration",
    "bankruptcy_status_fedresurs": "bankruptcy",
    "bankruptcy_active_case": "bankruptcy",
    "bankruptcy_intention_recent": "bankruptcy",
    "bankruptcy_intention_past_year": "bankruptcy",
}

#: Группы сигналов долговой спирали: рефинансирование встык и серийные займы —
#: один и тот же рисунок рефинансирования, а не два независимых риска.
SPIRAL_RISK_GROUPS: dict[str, str] = {
    REFINANCING_CODE: "refinancing_pattern",
    SERIAL_CODE: "refinancing_pattern",
    FUNDING_COST_CODE: "funding_cost",
    DFA_VOLUME_CODE: "dfa_volume",
}

#: Косвенные факторы высокого уровня: один такой фактор не должен автоматически
#: поднимать эмитента с инвестиционным рейтингом до ``high``.
INDIRECT_HIGH_CODES: frozenset[str] = frozenset(
    {"market_gspread_stress", "debt_spiral_combination"}
)


def looks_like_bank(name: str, short_name: str | None = None) -> bool:
    """Наименование указывает на банк / НКО (отчётность по форме ЦБ, а не в ГИР БО)."""
    return classify_issuer(name=name, short_name=short_name).kind is IssuerKind.BANK


@dataclass(frozen=True, slots=True)
class RiskFactor:
    """Один объяснимый фактор риска: код, серьёзность, заголовок и расшифровка.

    ``params`` — необязательные наблюдаемые параметры факта (выпуски, даты,
    разрывы, ставки, суммы). Они не влияют на уровень риска и нужны для
    прозрачности: видно, откуда взялась формулировка.
    """

    code: str
    severity: RiskSeverity
    title: str
    detail: str = ""
    params: Mapping[str, object] | None = None

    @property
    def points(self) -> int:
        """Вклад фактора в балл скоринга."""
        return FACTOR_POINTS[self.severity]

    @property
    def text(self) -> str:
        """Причина одной строкой (для обратной совместимости с UI)."""
        return f"{self.title}: {self.detail}" if self.detail else self.title

    def as_payload(self) -> dict[str, object]:
        """JSONB-представление для `issuers.risk_reasons`.

        Ключи ``text``/``points`` сохранены — их читает текущий фронтенд до шага 2Г-3.
        ``params`` добавляется только когда факт несёт наблюдаемые параметры,
        поэтому старые записи и клиенты не ломаются.
        """
        payload: dict[str, object] = {
            "code": self.code,
            "severity": self.severity.value,
            "title": self.title,
            "detail": self.detail,
            "text": self.text,
            "points": self.points,
        }
        if self.params:
            payload["params"] = dict(self.params)
        return payload


@dataclass(frozen=True, slots=True)
class IssuerProfile:
    """Полный вход «светофора»: история БФО, выпуски ЦФА и контекст публичности."""

    inn: str
    name: str = ""
    short_name: str | None = None
    credit_rating: str | None = None
    financials: tuple[FinancialYear, ...] = ()
    issues: tuple[DfaIssueSnapshot, ...] = ()
    has_moex_bonds: bool = False
    reference_date: date | None = None
    #: Действующие и отозванные рейтинги из реестров АКРА / Эксперт РА.
    ratings: tuple[IssuerRatingSnapshot, ...] = ()
    #: Медианный G-spread биржевых облигаций эмитента к кривой ОФЗ, б.п.
    moex_gspread_bps: Decimal | None = None
    #: Сколько облигаций участвовало в расчёте рыночного спреда.
    moex_bond_count: int | None = None
    #: Явное переопределение типа эмитента (``bank``/``spv``/``leasing``/``corporate``).
    #: По умолчанию тип определяется по ИНН и названию (:mod:`domain.issuer_kind`).
    issuer_kind: IssuerKind | str | None = None
    #: Последний срез банковских форм ЦБ РФ (для банковского скоринга и исков).
    bank_metrics: BankCapitalSnapshot | None = None
    #: Последний снимок арбитражных исков и банкротных сигналов (Федресурс / Checko).
    litigation: LitigationSnapshot | None = None

    @property
    def kind_classification(self) -> IssuerKindClassification:
        """Тип эмитента и правило, по которому он определён."""
        return classify_issuer(
            inn=self.inn,
            name=self.name,
            short_name=self.short_name,
            override=self.issuer_kind,
        )

    @property
    def kind(self) -> IssuerKind:
        """Тип эмитента для выбора применимых порогов скоринга."""
        return self.kind_classification.kind

    @property
    def best_rating(self) -> IssuerRatingSnapshot | None:
        """Лучший действующий рейтинг (минимальный грейд) — для отображения."""
        return best_active_rating(self.ratings)

    @property
    def conservative_rating(self) -> IssuerRatingSnapshot | None:
        """Консервативный действующий рейтинг (максимальный грейд) — для риска."""
        return worst_active_rating(self.ratings)

    @property
    def rating_code(self) -> str | None:
        """Актуальный рейтинг: реестры агентств, иначе колонка `credit_rating`."""
        best = self.best_rating
        return best.rating if best is not None else self.credit_rating


@dataclass(frozen=True, slots=True)
class IssuerRiskScoring:
    """Результат «светофора»: уровень, балл, факторы, коэффициенты и спираль."""

    level: RiskLevel
    score: int
    factors: tuple[RiskFactor, ...]
    ratios: FinancialRatios
    debt_spiral: DebtSpiralAssessment
    issuer_kind: IssuerKind = IssuerKind.CORPORATE

    @property
    def reason_texts(self) -> tuple[str, ...]:
        """Человекочитаемые причины риска (по одной строке на фактор)."""
        return tuple(factor.text for factor in self.factors)

    @property
    def risk_reasons(self) -> tuple[str, ...]:
        """Псевдоним :attr:`reason_texts` для API-поля ``risk_reasons``."""
        return self.reason_texts

    @property
    def is_investment_grade(self) -> bool:
        """Условно «инвестиционный» уровень (низкий риск)."""
        return self.level is RiskLevel.LOW

    def as_payload(self) -> list[dict[str, object]]:
        """JSONB-представление факторов для `issuers.risk_reasons`."""
        return [factor.as_payload() for factor in self.factors]


@dataclass(frozen=True, slots=True)
class _FinancialPolicy:
    """Какие «промышленные» проверки применимы к типу эмитента."""

    apply_negative_equity: bool = True
    apply_leverage: bool = True
    leverage_elevated: Decimal = LEVERAGE_ELEVATED
    leverage_critical: Decimal = LEVERAGE_CRITICAL
    apply_debt_to_revenue: bool = True
    debt_to_revenue_elevated: Decimal = DEBT_REVENUE_ELEVATED
    debt_to_revenue_critical: Decimal = DEBT_REVENUE_CRITICAL
    apply_net_loss: bool = True
    apply_material_loss: bool = True
    apply_revenue_drop: bool = True
    apply_interest_coverage: bool = True
    apply_receivables: bool = True
    apply_short_term_pressure: bool = True


_POLICIES: dict[IssuerKind, _FinancialPolicy] = {
    IssuerKind.CORPORATE: _FinancialPolicy(),
    # Банк отчитывается по форме Банка России: промышленные коэффициенты к нему
    # не применяются, риск оценивается по рейтингу и рыночным данным.
    IssuerKind.BANK: _FinancialPolicy(
        apply_negative_equity=False,
        apply_leverage=False,
        apply_debt_to_revenue=False,
        apply_net_loss=False,
        apply_material_loss=False,
        apply_revenue_drop=False,
        apply_interest_coverage=False,
        apply_receivables=False,
        apply_short_term_pressure=False,
    ),
    # SPV / структура фондирования: капитал символический, выручки может не быть,
    # долг — это и есть выпуск, поэтому «промышленные» пороги не применяются.
    # Остаются покрытие процентов и краткосрочная ликвидность, если они раскрыты.
    IssuerKind.SPV: _FinancialPolicy(
        apply_negative_equity=False,
        apply_leverage=False,
        apply_debt_to_revenue=False,
        apply_material_loss=False,
        apply_revenue_drop=False,
        apply_receivables=False,
    ),
    # Лизинг: долг и дебиторка — бизнес-модель; пороги долг/капитал выше,
    # долг/выручка и дебиторка к выручке не сопоставимы с производством.
    IssuerKind.LEASING: _FinancialPolicy(
        leverage_elevated=LEASING_LEVERAGE_ELEVATED,
        leverage_critical=LEASING_LEVERAGE_CRITICAL,
        apply_debt_to_revenue=False,
        apply_receivables=False,
    ),
}


def _policy(kind: IssuerKind) -> _FinancialPolicy:
    """Политика применимых проверок для типа эмитента."""
    return _POLICIES.get(kind, _POLICIES[IssuerKind.CORPORATE])


def _has_high_debt(ratios: FinancialRatios, *, kind: IssuerKind = IssuerKind.CORPORATE) -> bool:
    """Долговая нагрузка выше повышенного порога с учётом типа эмитента."""
    policy = _policy(kind)
    if policy.apply_negative_equity and ratios.negative_equity:
        return True
    if (
        policy.apply_debt_to_revenue
        and ratios.debt_to_revenue is not None
        and ratios.debt_to_revenue >= policy.debt_to_revenue_elevated
    ):
        return True
    return (
        policy.apply_leverage
        and ratios.debt_to_equity is not None
        and ratios.debt_to_equity >= policy.leverage_elevated
    )


def _is_material_loss(latest: FinancialYear) -> bool:
    """Убыток «крупный»: больше 10% выручки (или капитала, если выручки нет)."""
    if latest.net_profit is None or latest.net_profit >= ZERO:
        return False
    loss = -latest.net_profit
    revenue = None if latest.revenue is None else ensure_decimal(latest.revenue, field="revenue")
    equity = None if latest.equity is None else ensure_decimal(latest.equity, field="equity")
    for base in (revenue, equity):
        if base is not None and base > ZERO:
            return loss > base * MATERIAL_LOSS_SHARE
    return False


def _financial_factors(
    latest: FinancialYear, ratios: FinancialRatios, *, kind: IssuerKind = IssuerKind.CORPORATE
) -> list[RiskFactor]:
    """Факторы по коэффициентам последнего раскрытого года (с учётом типа эмитента)."""
    policy = _policy(kind)
    factors: list[RiskFactor] = []
    year = latest.year

    if policy.apply_negative_equity and ratios.negative_equity:
        factors.append(
            RiskFactor(
                code="negative_equity",
                severity=RiskSeverity.HIGH,
                title="Отрицательный или нулевой собственный капитал",
                detail=(
                    f"капитал на {year}: {format_rub(latest.equity)} — "
                    "обязательства не покрыты собственными средствами"
                ),
            )
        )

    if policy.apply_leverage and ratios.debt_to_equity is not None:
        if ratios.debt_to_equity > policy.leverage_critical:
            factors.append(
                RiskFactor(
                    code="leverage_critical",
                    severity=RiskSeverity.HIGH,
                    title="Критическая долговая нагрузка (долг / капитал)",
                    detail=(
                        f"долг/капитал = {ratios.debt_to_equity:.2f} "
                        f"(порог {policy.leverage_critical}) за {year} год"
                    ),
                )
            )
        elif ratios.debt_to_equity >= policy.leverage_elevated:
            factors.append(
                RiskFactor(
                    code="leverage_elevated",
                    severity=RiskSeverity.MEDIUM,
                    title="Повышенная долговая нагрузка (долг / капитал)",
                    detail=(
                        f"долг/капитал = {ratios.debt_to_equity:.2f} "
                        f"(порог {policy.leverage_elevated}) за {year} год"
                    ),
                )
            )

    if policy.apply_debt_to_revenue and ratios.debt_to_revenue is not None:
        if ratios.debt_to_revenue > policy.debt_to_revenue_critical:
            factors.append(
                RiskFactor(
                    code="debt_to_revenue_critical",
                    severity=RiskSeverity.HIGH,
                    title="Долг кратно превышает выручку",
                    detail=(
                        f"долг/выручка = {ratios.debt_to_revenue:.2f} "
                        f"(порог {policy.debt_to_revenue_critical}) за {year} год"
                    ),
                )
            )
        elif ratios.debt_to_revenue >= policy.debt_to_revenue_elevated:
            factors.append(
                RiskFactor(
                    code="debt_to_revenue_elevated",
                    severity=RiskSeverity.MEDIUM,
                    title="Повышенная долговая нагрузка (долг / выручка)",
                    detail=(
                        f"долг/выручка = {ratios.debt_to_revenue:.2f} "
                        f"(порог {policy.debt_to_revenue_elevated}) за {year} год"
                    ),
                )
            )

    if policy.apply_net_loss and latest.net_profit is not None and latest.net_profit < ZERO:
        factors.append(
            RiskFactor(
                code="net_loss",
                severity=RiskSeverity.MEDIUM,
                title="Убыток по последнему отчётному году",
                detail=f"чистый убыток за {year} год: {format_rub(-latest.net_profit)}",
            )
        )
        if (
            policy.apply_material_loss
            and _has_high_debt(ratios, kind=kind)
            and _is_material_loss(latest)
        ):
            factors.append(
                RiskFactor(
                    code="loss_with_high_debt",
                    severity=RiskSeverity.HIGH,
                    title="Крупный убыток при высоком долге",
                    detail=(
                        f"убыток {format_rub(-latest.net_profit)} больше "
                        f"{MATERIAL_LOSS_SHARE:.0%} базы при повышенной долговой нагрузке"
                    ),
                )
            )

    if (
        policy.apply_revenue_drop
        and ratios.revenue_yoy_percent is not None
        and ratios.revenue_yoy_percent <= REVENUE_DROP_PERCENT
    ):
        factors.append(
            RiskFactor(
                code="revenue_drop",
                severity=RiskSeverity.MEDIUM,
                title="Резкое падение выручки",
                detail=(
                    f"выручка за {year} год изменилась на {ratios.revenue_yoy_percent:.1f}% "
                    f"год к году (порог {REVENUE_DROP_PERCENT:.0f}%)"
                ),
            )
        )

    if (
        policy.apply_short_term_pressure
        and ratios.short_term_debt_share is not None
        and ratios.short_term_debt_share > SHORT_TERM_DEBT_SHARE_HIGH
        and (
            ratios.cash_to_short_term_debt is None
            or ratios.cash_to_short_term_debt < CASH_COVERAGE_LOW
        )
    ):
        coverage = (
            "денег на покрытие нет в отчётности"
            if ratios.cash_to_short_term_debt is None
            else f"покрытие деньгами {ratios.cash_to_short_term_debt:.2f}"
        )
        factors.append(
            RiskFactor(
                code="short_term_debt_pressure",
                severity=RiskSeverity.MEDIUM,
                title="Краткосрочный долг не покрыт деньгами",
                detail=(
                    f"доля краткосрочного долга {ratios.short_term_debt_share:.1%} "
                    f"(порог {SHORT_TERM_DEBT_SHARE_HIGH:.0%}), {coverage}"
                ),
            )
        )

    if policy.apply_interest_coverage and ratios.interest_coverage is not None:
        if ratios.interest_coverage < INTEREST_COVERAGE_CRITICAL:
            factors.append(
                RiskFactor(
                    code="interest_coverage_critical",
                    severity=RiskSeverity.HIGH,
                    title="Проценты по долгу не покрываются прибылью",
                    detail=(
                        f"покрытие процентов {ratios.interest_coverage:.2f}x "
                        f"(порог {INTEREST_COVERAGE_CRITICAL:.1f}x) за {year} год, "
                        f"проценты к уплате {format_rub(ratios.interest_expense)}"
                    ),
                )
            )
        elif ratios.interest_coverage < INTEREST_COVERAGE_LOW:
            factors.append(
                RiskFactor(
                    code="interest_coverage_low",
                    severity=RiskSeverity.MEDIUM,
                    title="Низкое покрытие процентов по долгу",
                    detail=(
                        f"покрытие процентов {ratios.interest_coverage:.2f}x "
                        f"(порог {INTEREST_COVERAGE_LOW:.1f}x) за {year} год, "
                        f"проценты к уплате {format_rub(ratios.interest_expense)}"
                    ),
                )
            )

    if (
        policy.apply_receivables
        and ratios.receivables_to_revenue is not None
        and ratios.receivables_to_revenue > RECEIVABLES_TO_REVENUE_HIGH
    ):
        factors.append(
            RiskFactor(
                code="receivables_high",
                severity=RiskSeverity.MEDIUM,
                title="Высокая нагрузка дебиторской задолженностью",
                detail=(
                    f"дебиторка/выручка = {ratios.receivables_to_revenue:.1%} "
                    f"(порог {RECEIVABLES_TO_REVENUE_HIGH:.0%}) за {year} год"
                ),
            )
        )

    if (
        policy.apply_receivables
        and ratios.receivables_growth_gap is not None
        and ratios.receivables_growth_gap > RECEIVABLES_GROWTH_GAP_PP
    ):
        factors.append(
            RiskFactor(
                code="receivables_growth_outpacing_revenue",
                severity=RiskSeverity.MEDIUM,
                title="Дебиторская задолженность растёт быстрее выручки",
                detail=(
                    f"дебиторка +{ratios.receivables_yoy_percent:.1f}% против выручки "
                    f"+{ratios.revenue_yoy_percent:.1f}% год к году "
                    f"(разрыв {ratios.receivables_growth_gap:.1f} п.п., "
                    f"порог {RECEIVABLES_GROWTH_GAP_PP:.0f} п.п.)"
                ),
            )
        )

    if not factors:
        if kind is IssuerKind.BANK:
            factors.append(
                RiskFactor(
                    code="financials_not_applicable_bank",
                    severity=RiskSeverity.INFO,
                    title="Промышленные коэффициенты к банку не применяются",
                    detail=(
                        "кредитная организация отчитывается по форме Банка России — "
                        "риск оценивается по кредитному рейтингу и рыночным данным"
                    ),
                )
            )
        else:
            factors.append(
                RiskFactor(
                    code="financial_health_ok",
                    severity=RiskSeverity.LOW,
                    title="Долговая нагрузка и рентабельность в пределах нормы",
                    detail=(
                        f"за {year} год: долг/капитал {_ratio_text(ratios.debt_to_equity)}, "
                        f"долг/выручка {_ratio_text(ratios.debt_to_revenue)}, "
                        f"рентабельность {_margin_text(ratios.net_margin)}"
                    ),
                )
            )
    return factors


def _ratio_text(value: Decimal | None) -> str:
    """Коэффициент для текстовой расшифровки (``н/д``, если данных нет)."""
    return "н/д" if value is None else f"{value:.2f}"


def _margin_text(value: Decimal | None) -> str:
    """Рентабельность в процентах для текстовой расшифровки."""
    return "н/д" if value is None else f"{value:.1%}"


def _missing_financials_factor(
    profile: IssuerProfile, *, kind: IssuerKind = IssuerKind.CORPORATE
) -> RiskFactor:
    """Фактор отсутствия БФО в ГИР БО с учётом типа и публичности эмитента.

    Банк публикует отчётность по форме ЦБ РФ, SPV — структура фондирования без
    промышленной отчётности, а публичный эмитент (рейтинг или облигации на
    Мосбирже) оценивается рынком — для них отсутствие БФО в ГИР БО
    информационное примечание, а не автоматический «красный» уровень.
    """
    if kind is IssuerKind.BANK:
        return RiskFactor(
            code="financials_not_disclosed_bank",
            severity=RiskSeverity.INFO,
            title="Отчётность в ГИР БО не раскрывается: банк / спецрежим",
            detail=(
                "кредитная организация публикует отчётность по форме Банка России, "
                "а не в ГИР БО — отсутствие данных не является риском"
            ),
        )
    if kind is IssuerKind.SPV:
        return RiskFactor(
            code="financials_not_disclosed_spv",
            severity=RiskSeverity.INFO,
            title="Отчётность в ГИР БО не раскрывается: SPV / структура фондирования",
            detail=(
                "спецюрлицо выпускает ЦФА под конкретный актив или портфель — "
                "промышленная БФО для него не показана, отсутствие данных не является риском"
            ),
        )
    if profile.rating_code is not None or profile.has_moex_bonds:
        public_reason = (
            "кредитный рейтинг" if profile.rating_code is not None else "облигации на Мосбирже"
        )
        return RiskFactor(
            code="financials_not_disclosed_public",
            severity=RiskSeverity.INFO,
            title="Отчётность в ГИР БО не раскрывается: публичный эмитент",
            detail=(
                f"у эмитента есть {public_reason}, риск оценивается по рыночным данным — "
                "отсутствие БФО в ГИР БО не повышает уровень"
            ),
        )
    return RiskFactor(
        code="financials_missing",
        severity=RiskSeverity.MEDIUM,
        title="Нет отчётности в ГИР БО",
        detail=(
            "бухгалтерская отчётность не найдена, рейтинга и облигаций на Мосбирже нет: "
            "долговая нагрузка и рентабельность не подтверждены"
        ),
    )


def _credit_rating_factor(profile: IssuerProfile) -> RiskFactor:
    """Справочный фактор о кредитном рейтинге (на уровень не влияет)."""
    best = profile.best_rating
    code = profile.rating_code
    if code is not None:
        agency = best.agency_label if best is not None else "АКРА / Эксперт РА"
        return RiskFactor(
            code="credit_rating",
            severity=RiskSeverity.INFO,
            title=f"Кредитный рейтинг {code}",
            detail=f"присвоен рейтинговым агентством {agency}",
        )
    withdrawn = withdrawn_ratings(profile.ratings)
    if withdrawn:
        codes = ", ".join(f"{item.rating} ({item.agency_label})" for item in withdrawn)
        return RiskFactor(
            code="credit_rating_missing",
            severity=RiskSeverity.INFO,
            title="Действующий кредитный рейтинг отсутствует",
            detail=f"последний рейтинг отозван ({codes}) — в оценке риска не участвует",
        )
    return RiskFactor(
        code="credit_rating_missing",
        severity=RiskSeverity.INFO,
        title="Кредитный рейтинг не присвоен",
        detail="действующего рейтинга АКРА / Эксперт РА в базе нет",
    )


def _rating_factors(profile: IssuerProfile) -> list[RiskFactor]:
    """Факторы качества действующего рейтинга и его прогноза (этап 3Б-2).

    Консервативность: группа качества и первоклассность определяются по
    **худшему** из действующих рейтингов (агентства могут расходиться на
    ступень), а негативный прогноз берётся по любому действующему рейтингу.
    Отозванные рейтинги не рассматриваются вовсе.
    """
    active = active_ratings(profile.ratings)
    conservative = worst_active_rating(active)
    if conservative is None or conservative.grade is None:
        return []

    grade = conservative.grade
    agency = conservative.agency_label
    factors: list[RiskFactor] = []
    outlook_note = (
        f", прогноз «{conservative.outlook}»" if conservative.outlook else ", прогноз не указан"
    )
    date_note = (
        f", действие от {conservative.rating_date:%d.%m.%Y}"
        if conservative.rating_date is not None
        else ""
    )

    if grade > GRADE_INVESTMENT_MAX:
        if conservative.quality is RatingQuality.DISTRESSED:
            factors.append(
                RiskFactor(
                    code="rating_distressed",
                    severity=RiskSeverity.HIGH,
                    title=f"Преддефолтный кредитный рейтинг {conservative.rating}",
                    detail=(
                        f"рейтинг {conservative.rating} ({agency}) — зона CCC..D; "
                        "высокий риск дефолта эмитента"
                    ),
                )
            )
        else:
            factors.append(
                RiskFactor(
                    code="rating_speculative",
                    severity=RiskSeverity.MEDIUM,
                    title=f"Спекулятивный кредитный рейтинг {conservative.rating}",
                    detail=(
                        f"рейтинг {conservative.rating} ({agency}) — ниже BBB-, "
                        "повышенная чувствительность к рыночной конъюнктуре"
                    ),
                )
            )

    negative = [item for item in active if item.has_negative_outlook]
    if negative:
        worst = max(negative, key=lambda item: item.grade or 0)
        factors.append(
            RiskFactor(
                code="rating_outlook_negative",
                severity=RiskSeverity.MEDIUM,
                title="Негативный прогноз по кредитному рейтингу",
                detail=(
                    f"прогноз «{worst.outlook}» по рейтингу {worst.rating} "
                    f"({worst.agency_label}) — возможен пересмотр рейтинга вниз"
                ),
            )
        )
    elif grade <= GRADE_STRONG_MAX:
        factors.append(
            RiskFactor(
                code="rating_investment_grade",
                severity=RiskSeverity.INFO,
                title=f"Действующий высокий рейтинг {conservative.rating}",
                detail=(
                    f"рейтинг {conservative.rating} ({agency}) — уровень A- и выше"
                    f"{outlook_note}{date_note}; негативных рейтинговых действий нет"
                ),
            )
        )
    return factors


def _investment_rating_code(profile: IssuerProfile) -> str | None:
    """Действующий инвестиционный рейтинг (``BBB-`` и выше) или ``None``.

    Серийные размещения и высокий объём ЦФА для такого эмитента — рутинное
    фондирование: штраф за саму частоту выпусков не применяется.
    """
    conservative = worst_active_rating(profile.ratings)
    grade = conservative.grade if conservative is not None else rating_grade(profile.credit_rating)
    code = conservative.rating if conservative is not None else profile.credit_rating
    if grade is None or code is None:
        return None
    return code if grade <= GRADE_INVESTMENT_MAX else None


def _strong_debt_coverage(ratios: FinancialRatios) -> bool:
    """Долг обслуживается с запасом: покрытие процентов или деньги > краткосрочный долг.

    Такой эмитент тоже не получает штраф за частые выпуски (требование v2):
    сильное покрытие долга — самостоятельное основание, даже без рейтинга.
    """
    if (
        ratios.interest_coverage is not None
        and ratios.interest_coverage >= INTEREST_COVERAGE_STRONG
    ):
        return True
    return (
        ratios.debt_to_equity is not None
        and ratios.debt_to_equity < STRONG_DEBT_TO_EQUITY
        and ratios.cash_to_short_term_debt is not None
        and ratios.cash_to_short_term_debt >= STRONG_CASH_COVERAGE
    )


#: Минимальный запас норматива Н1.0 для устойчивого банка (норматив ЦБ 8% + буфер).
BANK_HEALTHY_N1_0_MIN = Decimal("10.0")


def _is_healthy_bank(profile: IssuerProfile, kind: IssuerKind) -> bool:
    """Банк с подтверждённым капиталом ЦБ РФ и комфортным нормативом Н1.0."""
    if kind is not IssuerKind.BANK or profile.bank_metrics is None:
        return False
    bm = profile.bank_metrics
    return (
        bm.effective_capital is not None
        and bm.n1_0 is not None
        and bm.n1_0 >= BANK_HEALTHY_N1_0_MIN
    )


def _routine_funding_basis(
    profile: IssuerProfile,
    ratios: FinancialRatios,
    *,
    kind: IssuerKind = IssuerKind.CORPORATE,
) -> tuple[str, str] | None:
    """Почему рисунок фондирования эмитента — рутина, а не риск.

    Возвращает ``(вид, пояснение)`` или ``None``:

    * ``spv`` — структура фондирования: серийные выпуски её бизнес-модель;
    * ``bank_cbr`` — устойчивый банк по нормативам ЦБ РФ (Н1.0 >= 10%, капитал ф.123/806);
    * ``rating`` — действующий инвестиционный рейтинг (``BBB-`` и выше);
    * ``coverage`` — проценты и краткосрочный долг покрываются с запасом;
    * ``scale`` — крупный бизнес (выручка от 10 млрд ₽) с умеренной нагрузкой
      и неотрицательной прибылью.

    Для такого эмитента частые выпуски, перекладывание долга встык и рост
    ставки фиксируются как **наблюдаемые факты** (``info``), но не поднимают
    «светофор»: рынок и рейтинг уже учитывают его кредитное качество.
    """
    if kind is IssuerKind.SPV:
        return "spv", "SPV / структура фондирования: серийные выпуски — модель фондирования"
    investment = _investment_rating_code(profile)
    if investment is not None:
        return "rating", f"у эмитента инвестиционный рейтинг {investment}"
    if _is_healthy_bank(profile, kind) and profile.bank_metrics is not None:
        bm = profile.bank_metrics
        return (
            "bank_cbr",
            f"банк с нормативом Н1.0 {bm.n1_0:.2f}% и капиталом "
            f"{format_rub(bm.effective_capital or ZERO)} (отчётность ЦБ РФ)",
        )
    if _strong_debt_coverage(ratios):
        return "coverage", "покрытие процентов и краткосрочного долга в норме"
    latest = ratios.latest
    if latest is not None and latest.revenue is not None:
        revenue = ensure_decimal(latest.revenue, field="revenue")
        profit_ok = latest.net_profit is None or latest.net_profit >= ZERO
        if revenue >= REVENUE_MEDIUM and profit_ok and not _has_high_debt(ratios, kind=kind):
            return "scale", "крупный масштаб бизнеса и умеренная долговая нагрузка"
    return None


def _refinancing_pressure(ratios: FinancialRatios, spiral: DebtSpiralAssessment) -> tuple[str, ...]:
    """Причины, превращающие частые выпуски в реальный риск рефинансирования.

    Пустой кортеж — признаков давления нет: сама серийность штрафа не даёт.
    Отсутствие ликвидного облигационного бенчмарка сюда **не** входит: это
    пробел данных (отдельный ``info``-фактор ``data_gap``), а не признак
    давления рефинансирования.
    """
    reasons: list[str] = []
    if (
        ratios.short_term_debt_share is not None
        and ratios.short_term_debt_share > SHORT_TERM_DEBT_SHARE_HIGH
    ):
        reasons.append(f"доля краткосрочного долга {ratios.short_term_debt_share:.1%}")
    if FUNDING_COST_CODE in spiral.codes:
        reasons.append("рост стоимости новых выпусков")
    if (
        ratios.cash_to_short_term_debt is not None
        and ratios.cash_to_short_term_debt < CASH_COVERAGE_LOW
    ):
        reasons.append(
            f"покрытие краткосрочного долга деньгами {ratios.cash_to_short_term_debt:.2f}"
        )
    return tuple(reasons)


def _spiral_factors(
    spiral: DebtSpiralAssessment,
    *,
    routine_basis: tuple[str, str] | None = None,
    investment_grade: str | None = None,
    strong_coverage: bool = False,
    refinancing_reasons: tuple[str, ...] = (),
) -> list[RiskFactor]:
    """Факторы по сигналам долговой спирали с калибровкой v3.

    Сигналы описывают **рисунок фондирования** (частота выпусков, перекладывание
    долга встык, рост ставки, объём ЦФА) и сохраняются как наблюдаемые факты с
    параметрами. Штраф (``medium``) применяется только при подтверждённом
    давлении рефинансирования и отсутствии запаса прочности. Если у эмитента
    есть инвестиционный рейтинг, сильное покрытие долга или крупный здоровый
    бизнес, факты остаются ``info`` — формальные совпадения дат и регулярные
    размещения не поднимают итоговый риск.
    """
    routine_note: str | None = None
    if routine_basis is not None:
        routine_note = routine_basis[1]
    elif investment_grade is not None:
        routine_note = f"у эмитента инвестиционный рейтинг {investment_grade}"
    elif strong_coverage:
        routine_note = "покрытие процентов и краткосрочного долга в норме"

    factors: list[RiskFactor] = []
    for signal in spiral.signals:
        severity = signal.severity
        detail = signal.detail
        if signal.code in ROUTINE_FUNDING_CODES:
            if routine_note is not None:
                severity = RiskSeverity.INFO
                detail = (
                    f"{detail}; {routine_note} — наблюдаемый факт регулярного "
                    "фондирования, штраф за частоту и даты выпусков не применяется"
                )
            elif refinancing_reasons:
                severity = RiskSeverity.MEDIUM
                detail = f"{detail}; риск рефинансирования: " + ", ".join(refinancing_reasons)
            else:
                severity = RiskSeverity.INFO
                detail = (
                    f"{detail}; признаков риска рефинансирования нет — "
                    "штраф за частоту выпусков не применяется"
                )
        factors.append(
            RiskFactor(
                code=signal.code,
                severity=severity,
                title=signal.title,
                detail=detail,
                params=signal.params,
            )
        )
    meaningful = [
        factor for factor in factors if factor.severity in (RiskSeverity.MEDIUM, RiskSeverity.HIGH)
    ]
    meaningful_groups = {SPIRAL_RISK_GROUPS.get(factor.code, factor.code) for factor in meaningful}
    if spiral.signal_count >= SPIRAL_COMBO_SIGNALS:
        if routine_note is not None:
            factors.append(
                RiskFactor(
                    code="debt_spiral_routine_funding",
                    severity=RiskSeverity.INFO,
                    title="Регулярное фондирование без штрафа",
                    detail=(
                        f"{spiral.signal_count} сигнала по выпускам ЦФА не поднимают уровень: "
                        f"{routine_note} — размещения объясняются программой фондирования"
                    ),
                )
            )
        elif len(meaningful_groups) >= SPIRAL_COMBO_SIGNALS:
            group_labels = {
                "dfa_volume": "объём ЦФА",
                "funding_cost": "стоимость фондирования",
                "refinancing_pattern": "график рефинансирования",
            }
            readable_groups = ", ".join(
                group_labels.get(group, group) for group in sorted(meaningful_groups)
            )
            factors.append(
                RiskFactor(
                    code="debt_spiral_combination",
                    severity=RiskSeverity.HIGH,
                    title="Сочетание сигналов долговой спирали",
                    detail=(
                        f"{len(meaningful_groups)} независимых группы признаков одновременно "
                        f"({readable_groups}): "
                        + "; ".join(signal.title.lower() for signal in spiral.signals)
                    ),
                )
            )
        else:
            factors.append(
                RiskFactor(
                    code="debt_spiral_routine_funding",
                    severity=RiskSeverity.INFO,
                    title="Фондирование без подтверждённых признаков спирали",
                    detail=(
                        f"{spiral.signal_count} сигнала по выпускам ЦФА, но независимых "
                        "признаков рефинансирования меньше двух — уровень не поднимается"
                    ),
                )
            )
    return factors


def _market_factors(profile: IssuerProfile) -> list[RiskFactor]:
    """Рыночный барометр: медианный G-spread облигаций эмитента к ОФЗ.

    Спред отражает оценку кредитного риска рынком **раньше** годовой БФО:
    ``>= 600 б.п.`` — заметный риск, ``>= 1000 б.п.`` — сильный стресс, даже
    если баланс ГИР БО ещё выглядит спокойно. При отсутствии данных фактор
    не добавляется (отсутствие оценки — не ноль).
    """
    if profile.moex_gspread_bps is None:
        return []
    spread = ensure_decimal(profile.moex_gspread_bps, field="moex_gspread_bps")
    bonds_note = (
        f"по {profile.moex_bond_count} облигациям"
        if profile.moex_bond_count
        else "по биржевым облигациям"
    )
    if spread >= MARKET_GSPREAD_STRESS_BPS:
        return [
            RiskFactor(
                code="market_gspread_stress",
                severity=RiskSeverity.HIGH,
                title="Рыночный стресс: облигации эмитента торгуются с большим спредом",
                detail=(
                    f"медианный G-spread {spread:.0f} б.п. к кривой ОФЗ {bonds_note} "
                    f"(порог {MARKET_GSPREAD_STRESS_BPS:.0f} б.п.) — рынок закладывает "
                    "высокий кредитный риск"
                ),
            )
        ]
    if spread >= MARKET_GSPREAD_ELEVATED_BPS:
        return [
            RiskFactor(
                code="market_gspread_elevated",
                severity=RiskSeverity.MEDIUM,
                title="Повышенный рыночный спред облигаций эмитента",
                detail=(
                    f"медианный G-spread {spread:.0f} б.п. к кривой ОФЗ {bonds_note} "
                    f"(порог {MARKET_GSPREAD_ELEVATED_BPS:.0f} б.п.) — рынок видит "
                    "заметный кредитный риск"
                ),
            )
        ]
    if spread >= MARKET_GSPREAD_MONITORED_BPS:
        return [
            RiskFactor(
                code="market_gspread_monitored",
                severity=RiskSeverity.INFO,
                title="Умеренно повышенный рыночный спред",
                detail=(
                    f"медианный G-spread {spread:.0f} б.п. к кривой ОФЗ {bonds_note} — "
                    "ниже порога заметного риска, но выше безрисковой базы"
                ),
            )
        ]
    return [
        RiskFactor(
            code="market_gspread_low",
            severity=RiskSeverity.INFO,
            title="Рынок оценивает кредитный риск эмитента умеренно",
            detail=f"медианный G-spread {spread:.0f} б.п. к кривой ОФЗ {bonds_note}",
        )
    ]


def _level_from_factors(factors: Sequence[RiskFactor]) -> RiskLevel:
    """«Светофор»: максимум серьёзности подтверждённых факторов."""
    levels = [level for factor in factors if (level := factor.severity.risk_level) is not None]
    if RiskLevel.HIGH in levels:
        return RiskLevel.HIGH
    if RiskLevel.MEDIUM in levels:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW


def _score_from_factors(factors: Sequence[RiskFactor]) -> int:
    """Балл 0..100: один и тот же риск не засчитывается дважды.

    Факторы одной группы (:data:`FACTOR_RISK_GROUPS`) вносят вклад один раз —
    по максимальному баллу. Например, ``leverage_critical`` и
    ``debt_to_revenue_critical`` описывают одну долговую нагрузку.
    """
    group_points: dict[str, int] = {}
    for factor in factors:
        group = FACTOR_RISK_GROUPS.get(factor.code, factor.code)
        group_points[group] = max(group_points.get(group, 0), factor.points)
    return min(sum(group_points.values()), MAX_SCORE)


def _data_gap_factor() -> RiskFactor:
    """Явный пробел данных: нет ликвидного облигационного бенчмарка.

    Отсутствие рыночного бенчмарка — это отсутствие оценки, а не риск: фактор
    всегда ``info`` и не участвует в «светофоре» и давлении рефинансирования.
    """
    return RiskFactor(
        code=DATA_GAP_CODE,
        severity=RiskSeverity.INFO,
        title="Пробел данных: нет рыночного бенчмарка облигаций",
        detail=(
            "биржевые облигации эмитента на Мосбирже не найдены или не торгуются — "
            "медианный G-spread к ОФЗ не рассчитан; это отсутствие данных, а не риск"
        ),
        params={"gap": "missing_market_benchmark"},
    )


def _issuer_kind_factor(classification: IssuerKindClassification) -> RiskFactor:
    """Справочный фактор о типе эмитента и правиле классификации."""
    return RiskFactor(
        code=ISSUER_KIND_CODE,
        severity=RiskSeverity.INFO,
        title=f"Тип эмитента: {ISSUER_KIND_LABELS[classification.kind]}",
        detail=classification.reason,
        params={"kind": classification.kind.value, "reason": classification.reason},
    )


def _conservative_grade(profile: IssuerProfile) -> int | None:
    """Грейд консервативного действующего рейтинга (реестры → legacy-колонка)."""
    conservative = worst_active_rating(profile.ratings)
    if conservative is not None:
        return conservative.grade
    return rating_grade(profile.credit_rating)


def _has_negative_rating_outlook(profile: IssuerProfile) -> bool:
    """Хотя бы один действующий рейтинг имеет негативный прогноз."""
    return any(item.has_negative_outlook for item in active_ratings(profile.ratings))


def _apply_rating_counterbalance(
    factors: Sequence[RiskFactor], profile: IssuerProfile
) -> list[RiskFactor]:
    """Контрбаланс инвестиционного рейтинга (Блок Б).

    Один косвенный фактор высокого уровня (рыночный стресс по G-spread или
    агрегированное сочетание сигналов спирали) не должен автоматически делать
    эмитента ``high``, если у него инвестиционный рейтинг (``BBB-`` и выше) и
    нет негативного прогноза. Для первоклассного рейтинга (``AA-`` и выше)
    такой фактор переводится в ``info`` (как демпфирование рыночной поправки в
    Монте-Карло), для инвестиционного среднего уровня (``A+``..``BBB-``) — в
    ``medium``. Подтверждённые фундаментальные риски (долг, покрытие
    процентов, убыток) контрбалансом не снимаются.
    """
    grade = _conservative_grade(profile)
    if grade is None or grade > GRADE_INVESTMENT_MAX:
        return list(factors)
    rating_code = profile.rating_code or "инвестиционный"
    prime = grade <= GRADE_PRIME_MAX and not _has_negative_rating_outlook(profile)
    adjusted: list[RiskFactor] = []
    for factor in factors:
        if factor.severity is not RiskSeverity.HIGH or factor.code not in INDIRECT_HIGH_CODES:
            adjusted.append(factor)
            continue
        if prime:
            note = (
                f"инвестиционный рейтинг {rating_code} первоклассного уровня (AA- и выше) "
                "— одномоментный косвенный фактор не поднимает уровень"
            )
            severity = RiskSeverity.INFO
        else:
            note = (
                f"инвестиционный рейтинг {rating_code} ограничивает вклад одного "
                "косвенного фактора — уровень не поднимается до high"
            )
            severity = RiskSeverity.MEDIUM
        adjusted.append(
            RiskFactor(
                code=factor.code,
                severity=severity,
                title=factor.title,
                detail=f"{factor.detail}; {note}" if factor.detail else note,
                params=factor.params,
            )
        )
    return adjusted


def score_issuer(profile: IssuerProfile) -> IssuerRiskScoring:
    """Посчитать «светофор» эмитента по БФО ГИР БО, выпускам ЦФА и рынку.

    Шаги: тип эмитента (:mod:`domain.issuer_kind`) → коэффициенты последнего
    раскрытого года с порогами под тип → калибровка серийности (рейтинг /
    покрытие долга / давление рефинансирования) → сигналы долговой спирали →
    рыночный G-spread облигаций → пробел данных о бенчмарке → контрбаланс
    инвестиционного рейтинга → уровень как максимум подтверждённой серьёзности.
    """
    classification = profile.kind_classification
    kind = classification.kind
    ratios = compute_financial_ratios(profile.financials)
    latest = ratios.latest
    if kind is IssuerKind.SPV:
        # SPV: объём ЦФА к капиталу/выручке не показатель — фондирование и есть
        # назначение структуры, поэтому доли к капиталу/выручке не передаются.
        spiral = detect_debt_spiral(profile.issues, reference_date=profile.reference_date)
    elif kind is IssuerKind.LEASING:
        spiral = detect_debt_spiral(
            profile.issues,
            revenue=latest.revenue if latest is not None else None,
            equity=latest.equity if latest is not None else None,
            reference_date=profile.reference_date,
            equity_threshold=LEASING_DFA_TO_EQUITY_THRESHOLD,
        )
    else:
        spiral = detect_debt_spiral(
            profile.issues,
            revenue=latest.revenue if latest is not None else None,
            equity=latest.equity if latest is not None else None,
            reference_date=profile.reference_date,
        )
    factors: list[RiskFactor] = []
    if latest is None:
        factors.append(_missing_financials_factor(profile, kind=kind))
    else:
        factors.extend(_financial_factors(latest, ratios, kind=kind))
    if kind is IssuerKind.BANK and profile.bank_metrics is not None:
        bm = profile.bank_metrics
        parts: list[str] = []
        if bm.effective_capital is not None:
            parts.append(f"капитал {format_rub(bm.effective_capital)}")
        if bm.n1_0 is not None:
            parts.append(f"Н1.0 {bm.n1_0:.2f}%")
        if bm.total_assets_f806 is not None:
            parts.append(f"активы {format_rub(bm.total_assets_f806)}")
        if parts:
            bm_params: dict[str, object] = {"report_date": bm.report_date.isoformat()}
            if bm.n1_0 is not None:
                bm_params["n1_0"] = str(bm.n1_0)
            if bm.n1_1 is not None:
                bm_params["n1_1"] = str(bm.n1_1)
            if bm.n1_2 is not None:
                bm_params["n1_2"] = str(bm.n1_2)
            if bm.capital_f123 is not None:
                bm_params["capital_f123"] = str(bm.capital_f123)
            if bm.total_assets_f806 is not None:
                bm_params["total_assets_f806"] = str(bm.total_assets_f806)
            if bm.net_profit_f807 is not None:
                bm_params["net_profit_f807"] = str(bm.net_profit_f807)
            factors.append(
                RiskFactor(
                    code="bank_cbr_metrics",
                    severity=RiskSeverity.INFO,
                    title=f"Отчётность ЦБ РФ на {bm.report_date.isoformat()}",
                    detail=", ".join(parts),
                    params=bm_params,
                )
            )
    if profile.litigation is not None:
        for signal in evaluate_arbitration_risk(
            profile.litigation,
            kind=kind,
            reference_date=profile.reference_date or profile.litigation.as_of_date,
            revenue=latest.revenue if latest is not None else None,
            equity=latest.equity if latest is not None else None,
            bank_metrics=profile.bank_metrics,
            has_investment_grade=_investment_rating_code(profile) is not None,
            is_healthy_bank=_is_healthy_bank(profile, kind),
        ):
            factors.append(
                RiskFactor(
                    code=signal.code,
                    severity=signal.severity,
                    title=signal.title,
                    detail=signal.detail,
                    params=signal.params,
                )
            )
    factors.extend(
        _spiral_factors(
            spiral,
            routine_basis=_routine_funding_basis(profile, ratios, kind=kind),
            refinancing_reasons=_refinancing_pressure(ratios, spiral),
        )
    )
    factors.extend(_rating_factors(profile))
    factors.extend(_market_factors(profile))
    factors.append(_credit_rating_factor(profile))
    if profile.moex_gspread_bps is None:
        factors.append(_data_gap_factor())
    factors.append(_issuer_kind_factor(classification))
    factors = _apply_rating_counterbalance(factors, profile)

    return IssuerRiskScoring(
        level=_level_from_factors(factors),
        score=_score_from_factors(factors),
        factors=tuple(factors),
        ratios=ratios,
        debt_spiral=spiral,
        issuer_kind=kind,
    )
