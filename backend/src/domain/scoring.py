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

Калибровка «светофора» рейтингами (этап 3Б-2): для эмитента с действующим
рейтингом ``AA-`` и выше серийные размещения ЦФА и высокий объём ЦФА — рутинное
фондирование (``info``), а не долговая спираль; негативный прогноз и
спекулятивный/преддефолтный рейтинг добавляют собственные факторы.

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
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from domain.debt_spiral import (
    DFA_VOLUME_CODE,
    SERIAL_CODE,
    DebtSpiralAssessment,
    DfaIssueSnapshot,
    detect_debt_spiral,
)
from domain.money import ZERO, ensure_decimal, format_rub, safe_divide
from domain.ratings import (
    GRADE_INVESTMENT_MAX,
    GRADE_PRIME_MAX,
    GRADE_STRONG_MAX,
    IssuerRatingSnapshot,
    active_ratings,
    best_active_rating,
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

#: Падение выручки год к году, % (отрицательное значение).
REVENUE_DROP_PERCENT = Decimal("-20")

#: «Крупный» убыток: доля от выручки (или капитала, если выручки нет).
MATERIAL_LOSS_SHARE = Decimal("0.1")

#: Сколько сигналов долговой спирали переводят эмитента в «красную» зону.
SPIRAL_COMBO_SIGNALS = 2

#: Сигналы спирали, которые для первоклассного эмитента являются рутиной
#: (регулярное фондирование, а не признак долговой спирали).
ROUTINE_FUNDING_CODES: tuple[str, ...] = (SERIAL_CODE, DFA_VOLUME_CODE)

#: Вклад фактора в балл скоринга (для совместимости с UI «оценка N/100»).
FACTOR_POINTS: dict[RiskSeverity, int] = {
    RiskSeverity.HIGH: 40,
    RiskSeverity.MEDIUM: 18,
    RiskSeverity.LOW: 5,
    RiskSeverity.INFO: 0,
}

#: Признаки кредитной организации в наименовании (БФО в ГИР БО не публикуется).
_BANK_NAME_PATTERN = re.compile(r"(банк|\bаб\b|\bнко\b)", re.IGNORECASE)


def looks_like_bank(name: str, short_name: str | None = None) -> bool:
    """Наименование указывает на банк / НКО (отчётность по форме ЦБ, а не в ГИР БО)."""
    haystack = f"{name} {short_name or ''}"
    return _BANK_NAME_PATTERN.search(haystack) is not None


@dataclass(frozen=True, slots=True)
class RiskFactor:
    """Один объяснимый фактор риска: код, серьёзность, заголовок и расшифровка."""

    code: str
    severity: RiskSeverity
    title: str
    detail: str = ""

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
        """
        return {
            "code": self.code,
            "severity": self.severity.value,
            "title": self.title,
            "detail": self.detail,
            "text": self.text,
            "points": self.points,
        }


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


def _has_high_debt(ratios: FinancialRatios) -> bool:
    """Долговая нагрузка выше повышенного порога хотя бы по одной метрике."""
    if ratios.negative_equity:
        return True
    if ratios.debt_to_revenue is not None and ratios.debt_to_revenue >= DEBT_REVENUE_ELEVATED:
        return True
    return ratios.debt_to_equity is not None and ratios.debt_to_equity >= LEVERAGE_ELEVATED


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


def _financial_factors(latest: FinancialYear, ratios: FinancialRatios) -> list[RiskFactor]:
    """Факторы по коэффициентам последнего раскрытого года."""
    factors: list[RiskFactor] = []
    year = latest.year

    if ratios.negative_equity:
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

    if ratios.debt_to_equity is not None:
        if ratios.debt_to_equity > LEVERAGE_CRITICAL:
            factors.append(
                RiskFactor(
                    code="leverage_critical",
                    severity=RiskSeverity.HIGH,
                    title="Критическая долговая нагрузка (долг / капитал)",
                    detail=(
                        f"долг/капитал = {ratios.debt_to_equity:.2f} "
                        f"(порог {LEVERAGE_CRITICAL}) за {year} год"
                    ),
                )
            )
        elif ratios.debt_to_equity >= LEVERAGE_ELEVATED:
            factors.append(
                RiskFactor(
                    code="leverage_elevated",
                    severity=RiskSeverity.MEDIUM,
                    title="Повышенная долговая нагрузка (долг / капитал)",
                    detail=(
                        f"долг/капитал = {ratios.debt_to_equity:.2f} "
                        f"(порог {LEVERAGE_ELEVATED}) за {year} год"
                    ),
                )
            )

    if ratios.debt_to_revenue is not None:
        if ratios.debt_to_revenue > DEBT_REVENUE_CRITICAL:
            factors.append(
                RiskFactor(
                    code="debt_to_revenue_critical",
                    severity=RiskSeverity.HIGH,
                    title="Долг кратно превышает выручку",
                    detail=(
                        f"долг/выручка = {ratios.debt_to_revenue:.2f} "
                        f"(порог {DEBT_REVENUE_CRITICAL}) за {year} год"
                    ),
                )
            )
        elif ratios.debt_to_revenue >= DEBT_REVENUE_ELEVATED:
            factors.append(
                RiskFactor(
                    code="debt_to_revenue_elevated",
                    severity=RiskSeverity.MEDIUM,
                    title="Повышенная долговая нагрузка (долг / выручка)",
                    detail=(
                        f"долг/выручка = {ratios.debt_to_revenue:.2f} "
                        f"(порог {DEBT_REVENUE_ELEVATED}) за {year} год"
                    ),
                )
            )

    if latest.net_profit is not None and latest.net_profit < ZERO:
        factors.append(
            RiskFactor(
                code="net_loss",
                severity=RiskSeverity.MEDIUM,
                title="Убыток по последнему отчётному году",
                detail=f"чистый убыток за {year} год: {format_rub(-latest.net_profit)}",
            )
        )
        if _has_high_debt(ratios) and _is_material_loss(latest):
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

    if ratios.revenue_yoy_percent is not None and (
        ratios.revenue_yoy_percent <= REVENUE_DROP_PERCENT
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
        ratios.short_term_debt_share is not None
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

    if not factors:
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


def _missing_financials_factor(profile: IssuerProfile) -> RiskFactor:
    """Фактор отсутствия БФО в ГИР БО с учётом публичности эмитента.

    Банк публикует отчётность по форме ЦБ РФ, а публичный эмитент (рейтинг или
    облигации на Мосбирже) оценивается рынком — для них отсутствие БФО в ГИР БО
    информационное примечание, а не автоматический «красный» уровень.
    """
    if looks_like_bank(profile.name, profile.short_name):
        return RiskFactor(
            code="financials_not_disclosed_bank",
            severity=RiskSeverity.INFO,
            title="Отчётность в ГИР БО не раскрывается: банк / спецрежим",
            detail=(
                "кредитная организация публикует отчётность по форме Банка России, "
                "а не в ГИР БО — отсутствие данных не является риском"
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


def _prime_rating_code(profile: IssuerProfile) -> str | None:
    """Код рейтинга, если эмитент первоклассный (``AA-`` и выше), иначе ``None``.

    Первоклассный эмитент фондируется на рынке регулярно: серийные выпуски и
    высокий объём ЦФА для него — нормальная практика, а не долговая спираль.
    """
    conservative = worst_active_rating(profile.ratings)
    if conservative is None or conservative.grade is None:
        return None
    return conservative.rating if conservative.grade <= GRADE_PRIME_MAX else None


def _spiral_factors(
    spiral: DebtSpiralAssessment, *, prime_rating: str | None = None
) -> list[RiskFactor]:
    """Факторы по сигналам долговой спирали (2+ сигнала → «красная» зона).

    Для эмитента с рейтингом ``AA-`` и выше серийные займы и высокий объём ЦФА
    понижаются до ``info``, а сочетание сигналов не даёт ``high``: регулярное
    фондирование первоклассного заёмщика — не признак спирали. Прочие сигналы
    (рефинансирование встык, рост стоимости фондирования) сохраняют вес.
    """
    factors: list[RiskFactor] = []
    for signal in spiral.signals:
        severity = signal.severity
        detail = signal.detail
        if prime_rating is not None and signal.code in ROUTINE_FUNDING_CODES:
            severity = RiskSeverity.INFO
            detail = (
                f"{detail}; у эмитента действующий рейтинг {prime_rating} — "
                "регулярное фондирование без признаков спирали"
            )
        factors.append(
            RiskFactor(
                code=signal.code,
                severity=severity,
                title=signal.title,
                detail=detail,
            )
        )
    if spiral.signal_count >= SPIRAL_COMBO_SIGNALS:
        if prime_rating is not None:
            factors.append(
                RiskFactor(
                    code="debt_spiral_routine_funding",
                    severity=RiskSeverity.INFO,
                    title="Регулярное фондирование эмитента с высоким рейтингом",
                    detail=(
                        f"{spiral.signal_count} сигнала по выпускам ЦФА не поднимают уровень: "
                        f"у эмитента действующий рейтинг {prime_rating} (AA- и выше) — "
                        "серийные размещения объясняются программой фондирования"
                    ),
                )
            )
        else:
            factors.append(
                RiskFactor(
                    code="debt_spiral_combination",
                    severity=RiskSeverity.HIGH,
                    title="Сочетание сигналов долговой спирали",
                    detail=(
                        f"{spiral.signal_count} независимых сигнала одновременно: "
                        + "; ".join(signal.title.lower() for signal in spiral.signals)
                    ),
                )
            )
    return factors


def _level_from_factors(factors: Sequence[RiskFactor]) -> RiskLevel:
    """«Светофор»: максимум серьёзности подтверждённых факторов."""
    levels = [level for factor in factors if (level := factor.severity.risk_level) is not None]
    if RiskLevel.HIGH in levels:
        return RiskLevel.HIGH
    if RiskLevel.MEDIUM in levels:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW


def _score_from_factors(factors: Sequence[RiskFactor]) -> int:
    """Балл 0..100 для совместимости с UI (уровень определяется факторами)."""
    return min(sum(factor.points for factor in factors), MAX_SCORE)


def score_issuer(profile: IssuerProfile) -> IssuerRiskScoring:
    """Посчитать «светофор» эмитента по БФО ГИР БО и выпускам ЦФА.

    Шаги: коэффициенты последнего раскрытого года → сигналы долговой спирали →
    набор объяснимых факторов → уровень как максимум подтверждённой серьёзности.
    """
    ratios = compute_financial_ratios(profile.financials)
    latest = ratios.latest
    spiral = detect_debt_spiral(
        profile.issues,
        revenue=latest.revenue if latest is not None else None,
        equity=latest.equity if latest is not None else None,
        reference_date=profile.reference_date,
    )

    factors: list[RiskFactor] = []
    if latest is None:
        factors.append(_missing_financials_factor(profile))
    else:
        factors.extend(_financial_factors(latest, ratios))
    factors.extend(_spiral_factors(spiral, prime_rating=_prime_rating_code(profile)))
    factors.extend(_rating_factors(profile))
    factors.append(_credit_rating_factor(profile))

    return IssuerRiskScoring(
        level=_level_from_factors(factors),
        score=_score_from_factors(factors),
        factors=tuple(factors),
        ratios=ratios,
        debt_spiral=spiral,
    )
