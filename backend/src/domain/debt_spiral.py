"""Детектор «долговой спирали» по выпускам ЦФА одного эмитента.

Сигналы намеренно консервативны и объяснимы: каждый отвечает на понятный
вопрос инвестора и сопровождается текстовой расшифровкой (какие выпуски, какие
даты, какие суммы). Домен не ходит в БД: на вход приходят снимки выпусков
(:class:`DfaIssueSnapshot`) и, если известны, выручка и капитал последнего года.

Сигналы:

* **рефинансирование встык** — новый выпуск размещён в окне ±30 дней от
  погашения предыдущего выпуска того же эмитента (долг не гасится, а
  перекладывается на новый круг инвесторов);
* **серийные займы** — не менее 3 выпусков ЦФА за скользящие 12 месяцев;
* **рост стоимости фондирования** — ставка (или спред к КС) нового выпуска
  выросла на ≥ 200 б.п. к предыдущему аналогичному выпуску;
* **высокая доля ЦФА к бизнесу** — активные (непогашенные) ЦФА превышают 50%
  собственного капитала или 30% годовой выручки.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise

from domain.money import HUNDRED, ZERO, ensure_decimal, format_rub
from domain.types import CouponType, RiskSeverity

#: Окно «встык» вокруг даты погашения предыдущего выпуска, дней (±).
REFINANCING_WINDOW_DAYS = 30
#: Скользящее окно серийных займов, дней (12 месяцев).
SERIAL_WINDOW_DAYS = 365
#: Сколько выпусков внутри окна считается серией.
SERIAL_ISSUES_THRESHOLD = 3
#: Рост стоимости фондирования, после которого сигнал срабатывает, б.п.
FUNDING_COST_GROWTH_BPS = Decimal("200")
#: Порог активных ЦФА к собственному капиталу.
DFA_TO_EQUITY_THRESHOLD = Decimal("0.5")
#: Порог активных ЦФА к годовой выручке.
DFA_TO_REVENUE_THRESHOLD = Decimal("0.3")

REFINANCING_CODE = "refinancing_back_to_back"
SERIAL_CODE = "serial_borrowing"
FUNDING_COST_CODE = "funding_cost_growth"
DFA_VOLUME_CODE = "dfa_volume_high"


@dataclass(frozen=True, slots=True)
class DfaIssueSnapshot:
    """Минимальный снимок выпуска ЦФА для детектора долговой спирали."""

    external_id: str
    placement_date: date | None = None
    maturity_date: date | None = None
    issue_volume: Decimal | None = None
    coupon_rate: Decimal | None = None
    floater_spread: Decimal | None = None
    coupon_type: CouponType | None = None
    is_verified: bool = True

    @property
    def is_fixed_rate(self) -> bool:
        """Выпуск с фиксированной ставкой (сравнивается по ``coupon_rate``)."""
        if self.coupon_type is CouponType.FLOATER or self.coupon_type is CouponType.DISCOUNT:
            return False
        return self.coupon_rate is not None

    @property
    def is_floater(self) -> bool:
        """Флоатер (сравнивается по спреду к ключевой ставке)."""
        if self.coupon_type is CouponType.FLOATER:
            return True
        return (
            self.coupon_type is None
            and self.coupon_rate is None
            and self.floater_spread is not None
        )


@dataclass(frozen=True, slots=True)
class DebtSpiralSignal:
    """Один сигнал долговой спирали: код, серьёзность, заголовок и расшифровка.

    ``params`` — наблюдаемые параметры факта (выпуски, даты, разрыв, ставки,
    объёмы). Они позволяют аудитору и LLM видеть, **из чего** получился сигнал,
    и не подменять регулярное фондирование оценкой «риск». Ключи и значения
    JSON-совместимы: ``Decimal``/``date`` приводятся к строке.
    """

    code: str
    severity: RiskSeverity
    title: str
    detail: str
    params: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DebtSpiralAssessment:
    """Результат детектора: найденные сигналы и объём активных ЦФА."""

    signals: tuple[DebtSpiralSignal, ...] = ()
    active_dfa_volume: Decimal | None = None
    issues_considered: int = 0

    @property
    def has_signals(self) -> bool:
        """Обнаружен хотя бы один сигнал."""
        return bool(self.signals)

    @property
    def signal_count(self) -> int:
        """Количество сигналов (разные типы, дубли схлопнуты)."""
        return len(self.signals)

    @property
    def codes(self) -> tuple[str, ...]:
        """Коды сигналов — для тестов и объяснения в UI."""
        return tuple(signal.code for signal in self.signals)


def _percent(share: Decimal) -> str:
    """Доля в процентах с одним знаком: ``1250.0%``."""
    return f"{share:.1%}"


def _parse(value: Decimal | None, *, field: str) -> Decimal | None:
    """Привести значение к Decimal (``None`` остаётся ``None``)."""
    return None if value is None else ensure_decimal(value, field=field)


def _issues_word(count: int) -> str:
    """Согласовать слово «выпуск» с числом (3 выпуска, 5 выпусков)."""
    if count % 10 == 1 and count % 100 != 11:
        return "выпуск"
    if 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        return "выпуска"
    return "выпусков"


def _is_active(issue: DfaIssueSnapshot, *, reference_date: date | None) -> bool:
    """Выпуск ещё не погашен на дату расчёта (неизвестная дата — считаем активным)."""
    if reference_date is None or issue.maturity_date is None:
        return True
    return issue.maturity_date >= reference_date


def _active_volume(
    issues: Sequence[DfaIssueSnapshot], *, reference_date: date | None
) -> Decimal | None:
    """Суммарный объём активных (непогашенных) ЦФА; ``None`` — объёмы неизвестны."""
    volumes = [
        ensure_decimal(issue.issue_volume, field="issue_volume")
        for issue in issues
        if issue.issue_volume is not None and _is_active(issue, reference_date=reference_date)
    ]
    if not volumes:
        return None
    return sum(volumes, ZERO)


def _placed(issues: Sequence[DfaIssueSnapshot]) -> list[tuple[date, DfaIssueSnapshot]]:
    """Пары «дата размещения → выпуск», отсортированные по дате."""
    placed: list[tuple[date, DfaIssueSnapshot]] = []
    for issue in issues:
        if issue.placement_date is not None:
            placed.append((issue.placement_date, issue))
    placed.sort(key=lambda item: item[0])
    return placed


def _refinancing_signal(issues: Sequence[DfaIssueSnapshot]) -> DebtSpiralSignal | None:
    """Новый выпуск размещён в окне ±30 дней от погашения предыдущего.

    Берётся **ближайшая** пара «погашение ранее размещённого выпуска → новое
    размещение»: это наблюдаемый факт перекладывания долга, а не любое
    формальное совпадение дат. Выпуск, размещённый позже текущего, в качестве
    «предыдущего» не рассматривается.

    Сложность O(n log n): выпуски обходятся по возрастанию даты размещения, а
    даты погашения уже размещённых выпусков держатся в отсортированном списке,
    поэтому кандидаты в окне ±30 дней находятся двоичным поиском, а не полным
    перебором пар (важно для эмитентов с сотнями выпусков, например ГПБ).
    """
    placed = _placed(issues)
    # (дата погашения, порядковый номер размещения, выпуск) — по дате погашения.
    maturities: list[tuple[date, int, DfaIssueSnapshot]] = []
    best_key: tuple[int, int, int] | None = None
    best_pair: tuple[date, DfaIssueSnapshot, DfaIssueSnapshot, date, int] | None = None
    total = len(placed)
    index = 0
    while index < total:
        group_date = placed[index][0]
        group_end = index
        while group_end < total and placed[group_end][0] == group_date:
            group_end += 1
        # Сначала ищем «предыдущие» только среди более ранних дат размещения.
        for position in range(index, group_end):
            current_date, current = placed[position]
            window_start = current_date - timedelta(days=REFINANCING_WINDOW_DAYS)
            window_end = current_date + timedelta(days=REFINANCING_WINDOW_DAYS)
            cursor = bisect_left(maturities, window_start, key=lambda item: item[0])
            while cursor < len(maturities) and maturities[cursor][0] <= window_end:
                maturity_date, previous_index, previous = maturities[cursor]
                gap = (current_date - maturity_date).days
                key = (abs(gap), position, previous_index)
                if best_key is None or key < best_key:
                    best_key = key
                    best_pair = (current_date, current, previous, maturity_date, gap)
                cursor += 1
        for position in range(index, group_end):
            _, current = placed[position]
            if current.maturity_date is not None:
                insort(
                    maturities,
                    (current.maturity_date, position, current),
                    key=lambda item: item[0],
                )
        index = group_end
    if best_pair is None:
        return None
    current_date, current, previous, maturity_date, gap = best_pair
    return DebtSpiralSignal(
        code=REFINANCING_CODE,
        severity=RiskSeverity.MEDIUM,
        title="Рефинансирование выпуска встык",
        detail=(
            f"«{current.external_id}» размещён {current_date:%d.%m.%Y}, "
            f"погашение «{previous.external_id}» — {maturity_date:%d.%m.%Y}; "
            f"разрыв {gap} дн. (порог ±{REFINANCING_WINDOW_DAYS} дн.)"
        ),
        params={
            "current_issue": current.external_id,
            "previous_issue": previous.external_id,
            "current_placement_date": current_date.isoformat(),
            "previous_maturity_date": maturity_date.isoformat(),
            "gap_days": gap,
            "window_days": REFINANCING_WINDOW_DAYS,
        },
    )


def _serial_signal(issues: Sequence[DfaIssueSnapshot]) -> DebtSpiralSignal | None:
    """Не менее трёх выпусков внутри скользящего окна 12 месяцев."""
    dates: list[date] = []
    for issue in issues:
        if issue.placement_date is not None:
            dates.append(issue.placement_date)
    dates.sort()
    best_count = 0
    best_start: date | None = None
    for index, start in enumerate(dates):
        window_end = start + timedelta(days=SERIAL_WINDOW_DAYS)
        count = bisect_right(dates, window_end) - index
        if count > best_count:
            best_count = count
            best_start = start
    if best_start is None or best_count < SERIAL_ISSUES_THRESHOLD:
        return None
    return DebtSpiralSignal(
        code=SERIAL_CODE,
        severity=RiskSeverity.MEDIUM,
        title="Серийные займы: 3+ выпуска за 12 месяцев",
        detail=(
            f"за 12 месяцев с {best_start:%d.%m.%Y} размещено {best_count} "
            f"{_issues_word(best_count)} ЦФА (порог {SERIAL_ISSUES_THRESHOLD})"
        ),
        params={
            "issues_count": best_count,
            "window_start": best_start.isoformat(),
            "window_days": SERIAL_WINDOW_DAYS,
            "threshold": SERIAL_ISSUES_THRESHOLD,
        },
    )


def _funding_growth(
    group: Sequence[DfaIssueSnapshot],
    *,
    value_of: Callable[[DfaIssueSnapshot], Decimal | None],
    label: str,
) -> DebtSpiralSignal | None:
    """Максимальный рост стоимости фондирования внутри однотипных выпусков."""
    ordered = sorted(group, key=lambda item: item.placement_date or date.min)
    best: tuple[Decimal, DfaIssueSnapshot, Decimal, DfaIssueSnapshot, Decimal] | None = None
    for previous, current in pairwise(ordered):
        previous_value = value_of(previous)
        current_value = value_of(current)
        if previous_value is None or current_value is None:
            continue
        delta_bps = (current_value - previous_value) * HUNDRED
        if best is None or delta_bps > best[0]:
            best = (delta_bps, previous, previous_value, current, current_value)
    if best is None or best[0] < FUNDING_COST_GROWTH_BPS:
        return None
    delta_bps, previous, previous_value, current, current_value = best
    return DebtSpiralSignal(
        code=FUNDING_COST_CODE,
        severity=RiskSeverity.MEDIUM,
        title="Рост стоимости фондирования",
        detail=(
            f"{label}: «{previous.external_id}» {previous_value}% → "
            f"«{current.external_id}» {current_value}% (+{delta_bps:.0f} б.п., "
            f"порог {FUNDING_COST_GROWTH_BPS:.0f} б.п.)"
        ),
        params={
            "metric": label,
            "previous_issue": previous.external_id,
            "current_issue": current.external_id,
            "previous_value_percent": str(previous_value),
            "current_value_percent": str(current_value),
            "delta_bps": str(delta_bps),
            "threshold_bps": str(FUNDING_COST_GROWTH_BPS),
        },
    )


def _funding_cost_signal(issues: Sequence[DfaIssueSnapshot]) -> DebtSpiralSignal | None:
    """Ставка (или спред к КС) нового выпуска выросла на ≥ 200 б.п.

    Учитываются только подтверждённые выпуски (``is_verified=True``), чтобы
    непроверенные строки агрегаторов и ``needs_extraction`` не давали ложный
    сигнал роста стоимости фондирования.
    """
    fixed_group = [
        issue
        for issue in issues
        if issue.is_verified and issue.is_fixed_rate and issue.placement_date is not None
    ]
    fixed_signal = _funding_growth(
        fixed_group,
        value_of=lambda item: item.coupon_rate,
        label="ставка купона",
    )
    if fixed_signal is not None:
        return fixed_signal
    floater_group = [
        issue
        for issue in issues
        if issue.is_verified
        and issue.is_floater
        and issue.floater_spread is not None
        and issue.placement_date is not None
    ]
    return _funding_growth(
        floater_group,
        value_of=lambda item: item.floater_spread,
        label="спред к ключевой ставке",
    )


def _volume_signal(
    active_volume: Decimal | None,
    *,
    revenue: Decimal | None,
    equity: Decimal | None,
    equity_threshold: Decimal = DFA_TO_EQUITY_THRESHOLD,
    revenue_threshold: Decimal = DFA_TO_REVENUE_THRESHOLD,
) -> DebtSpiralSignal | None:
    """Активные ЦФА превышают порог к капиталу или к годовой выручке.

    Пороги — параметры конфигурации: для лизинга доля к капиталу считается по
    повышенному порогу, для SPV сигнал не применяется вовсе.
    """
    if active_volume is None or active_volume <= ZERO:
        return None
    reasons: list[str] = []
    equity_share: Decimal | None = None
    revenue_share: Decimal | None = None
    if equity is not None and equity > ZERO:
        equity_share = active_volume / equity
        if equity_share > equity_threshold:
            reasons.append(
                f"{_percent(equity_share)} собственного капитала (порог {equity_threshold:.0%})"
            )
    if revenue is not None and revenue > ZERO:
        revenue_share = active_volume / revenue
        if revenue_share > revenue_threshold:
            reasons.append(
                f"{_percent(revenue_share)} годовой выручки (порог {revenue_threshold:.0%})"
            )
    if not reasons:
        return None
    params: dict[str, object] = {"active_volume_rub": str(active_volume)}
    if equity_share is not None:
        params["equity_share"] = str(equity_share)
    if revenue_share is not None:
        params["revenue_share"] = str(revenue_share)
    return DebtSpiralSignal(
        code=DFA_VOLUME_CODE,
        severity=RiskSeverity.MEDIUM,
        title="Объём ЦФА высок относительно бизнеса",
        detail=f"активные ЦФА {format_rub(active_volume)} — {', '.join(reasons)}",
        params=params,
    )


def detect_debt_spiral(
    issues: Sequence[DfaIssueSnapshot],
    *,
    revenue: Decimal | None = None,
    equity: Decimal | None = None,
    reference_date: date | None = None,
    equity_threshold: Decimal = DFA_TO_EQUITY_THRESHOLD,
    revenue_threshold: Decimal = DFA_TO_REVENUE_THRESHOLD,
) -> DebtSpiralAssessment:
    """Найти объяснимые сигналы долговой спирали по выпускам одного эмитента.

    :param issues: снимки выпусков ЦФА эмитента (порядок не важен);
    :param revenue: выручка последнего отчётного года, ₽;
    :param equity: собственный капитал последнего отчётного года, ₽;
    :param reference_date: дата расчёта — какие выпуски считать активными;
    :param equity_threshold: порог активных ЦФА к собственному капиталу;
    :param revenue_threshold: порог активных ЦФА к годовой выручке.
    """
    snapshots = tuple(issues)
    active_volume = _active_volume(snapshots, reference_date=reference_date)
    candidates = (
        _refinancing_signal(snapshots),
        _serial_signal(snapshots),
        _funding_cost_signal(snapshots),
        _volume_signal(
            active_volume,
            revenue=_parse(revenue, field="revenue"),
            equity=_parse(equity, field="equity"),
            equity_threshold=equity_threshold,
            revenue_threshold=revenue_threshold,
        ),
    )
    signals = tuple(signal for signal in candidates if signal is not None)
    return DebtSpiralAssessment(
        signals=signals,
        active_dfa_volume=active_volume,
        issues_considered=len(snapshots),
    )
