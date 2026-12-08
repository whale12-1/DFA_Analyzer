"""Объяснимый риск-скоринг: «светофор» low / medium / high + причины.

Принципы:

* **прозрачность** — каждый балл сопровождается текстовой причиной на русском;
* **детерминизм** — одинаковый вход даёт одинаковый выход (без рандома и «текущего времени»);
* **отсутствие «магии»** — пороги вынесены в именованные константы и описаны
  в `docs/domain-glossary.md`. Модель rule-based; ML-скоринг следующего этапа
  будет сравниваться с этой базой.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from domain.money import ZERO, ensure_decimal, safe_divide
from domain.types import CouponType, RiskLevel, ValidationStatus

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
    """Параметры конкретного выпуска, влияющие на риск."""

    coupon_type: CouponType = CouponType.FIXED
    nominal: Decimal = Decimal("1000")
    issue_volume: Decimal | None = None
    placement_date: date | None = None
    maturity_date: date | None = None
    is_qualified_only: bool = False
    has_call_option: bool = False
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
        return tuple(f"{reason.text} (+{reason.points})" for reason in self.reasons)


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

    @property
    def score(self) -> int:
        return min(self._score, MAX_SCORE)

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
        builder.add(2, "Нет облигационного бенчмарка эмитента на Мосбирже")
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
