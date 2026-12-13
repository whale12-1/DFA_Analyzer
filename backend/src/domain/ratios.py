"""Финансовые коэффициенты эмитента — чистый расчёт по годам отчётности (ГИР БО).

Принципы:

* **отсутствие строки баланса не превращается в ноль** — если показатель в форме
  не раскрыт (``None``), коэффициент остаётся ``None``: ноль был бы утверждением
  о факте, которого в отчётности нет;
* **деление на ноль запрещено** — знаменатель ``<= 0`` даёт ``None``, для
  собственного капитала дополнительно выставляется флаг ``negative_equity``;
* **только Decimal** — коэффициенты участвуют в риск-скоринге, результат должен
  быть воспроизводим бит-в-бит (никакого ``float``);
* **честный YoY** — динамика год к году считается только между **соседними**
  отчётными годами, иначе «рост» через пропущенный год выдавался бы за годовой;
* **кредитные коэффициенты v2** — покрытие процентов (``EBIT / проценты к уплате``)
  и нагрузка дебиторской задолженностью (доля к выручке и разрыв роста с выручкой).
  Если соответствующая строка формы не раскрыта, коэффициент остаётся ``None``:
  он не подменяется «средним по рынку» значением.

Модуль не знает ни про ORM, ни про API: на вход приходят значения
:class:`FinancialYear`, на выходе — :class:`FinancialRatios`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal

from domain.money import HUNDRED, ZERO, ensure_decimal

#: Точность коэффициентов — 4 знака (совпадает с точностью процентов в API).
RATIO_QUANT = Decimal("0.0001")


@dataclass(frozen=True, slots=True)
class FinancialYear:
    """Одна строка отчётности эмитента за год (все суммы — рубли)."""

    year: int
    revenue: Decimal | None = None
    net_profit: Decimal | None = None
    total_debt: Decimal | None = None
    short_term_debt: Decimal | None = None
    long_term_debt: Decimal | None = None
    equity: Decimal | None = None
    cash: Decimal | None = None
    current_assets: Decimal | None = None
    total_assets: Decimal | None = None
    #: Проценты к уплате (ОФР, строка 2330) — знаменатель покрытия процентов.
    interest_expense: Decimal | None = None
    #: Прибыль до налогообложения (ОФР, строка 2300) — база EBIT.
    profit_before_tax: Decimal | None = None
    #: Дебиторская задолженность (баланс, строка 1230).
    receivables: Decimal | None = None

    @property
    def balance_values(self) -> tuple[Decimal | None, ...]:
        """Числовые строки формы — для проверки «пустой отчётности»."""
        return (
            self.revenue,
            self.net_profit,
            self.total_debt,
            self.short_term_debt,
            self.long_term_debt,
            self.equity,
            self.cash,
            self.current_assets,
            self.total_assets,
            self.interest_expense,
            self.profit_before_tax,
            self.receivables,
        )

    @property
    def is_empty(self) -> bool:
        """Строка не содержит ни одного раскрытого ненулевого показателя.

        Так выглядит «нулевая» отчётность кредитных организаций и компаний на
        спецрежиме: форма есть, а показателей в привычных строках нет. Такая
        строка не считается данными и не участвует в скоринге.
        """
        return all(value is None or value == ZERO for value in self.balance_values)


@dataclass(frozen=True, slots=True)
class FinancialRatios:
    """Коэффициенты эмитента по последнему раскрытому году + динамика год к году.

    Доли (``debt_to_equity``, ``debt_to_revenue``, ``short_term_debt_share``,
    ``cash_to_short_term_debt``, ``net_margin``, ``receivables_to_revenue``) —
    безразмерные коэффициенты; ``interest_coverage`` — кратность покрытия
    процентов (``x``); ``revenue_yoy_percent`` / ``net_profit_yoy_percent`` /
    ``receivables_yoy_percent`` / ``receivables_growth_gap`` — проценты со знаком.
    """

    year: int | None = None
    latest: FinancialYear | None = None
    debt_to_equity: Decimal | None = None
    debt_to_revenue: Decimal | None = None
    short_term_debt_share: Decimal | None = None
    cash_to_short_term_debt: Decimal | None = None
    net_margin: Decimal | None = None
    revenue_yoy_percent: Decimal | None = None
    net_profit_yoy_percent: Decimal | None = None
    #: Покрытие процентов: EBIT (прибыль до налога + проценты) / проценты к уплате.
    interest_coverage: Decimal | None = None
    #: Проценты к уплате последнего года, ₽ (для текстовой расшифровки риска).
    interest_expense: Decimal | None = None
    #: Дебиторская задолженность к выручке (доля).
    receivables_to_revenue: Decimal | None = None
    #: Динамика дебиторской задолженности год к году, %.
    receivables_yoy_percent: Decimal | None = None
    #: Насколько рост дебиторки опережает рост выручки, п.п.
    receivables_growth_gap: Decimal | None = None
    negative_equity: bool = False
    years_available: int = 0

    @property
    def has_data(self) -> bool:
        """Есть хотя бы один раскрытый отчётный год."""
        return self.latest is not None


def _q(value: Decimal) -> Decimal:
    """Округлить коэффициент до 4 знаков (ROUND_HALF_UP, как принято в проекте)."""
    return value.quantize(RATIO_QUANT, rounding=ROUND_HALF_UP)


def _normalize(value: Decimal | None, *, field: str) -> Decimal | None:
    """Привести значение к Decimal (``None`` остаётся ``None``, ``float`` запрещён)."""
    return None if value is None else ensure_decimal(value, field=field)


def _ratio(numerator: Decimal | None, denominator: Decimal | None) -> Decimal | None:
    """``numerator / denominator``; ``None``, если данных нет или знаменатель ``<= 0``."""
    if numerator is None or denominator is None or denominator <= ZERO:
        return None
    return _q(numerator / denominator)


def _yoy_percent(current: Decimal | None, previous: Decimal | None) -> Decimal | None:
    """Динамика год к году, %; знаменатель по модулю (выход из убытка виден как рост)."""
    if current is None or previous is None or previous == ZERO:
        return None
    return _q((current - previous) / abs(previous) * HUNDRED)


def _interest_coverage(
    profit_before_tax: Decimal | None, interest_expense: Decimal | None
) -> Decimal | None:
    """Покрытие процентов ``EBIT / проценты к уплате`` (``None`` без данных).

    EBIT восстанавливается как ``прибыль до налога + проценты к уплате``:
    налог на прибыль в выгрузке ГИР БО отдельной строкой не сохраняется, поэтому
    прибыль до налога — ближайшая корректная база (после процентов, но до налога).
    Нулевые и отрицательные проценты к уплате дают ``None``: деление на ноль
    запрещено, а отрицательные проценты — не экономический факт.
    """
    if profit_before_tax is None or interest_expense is None or interest_expense <= ZERO:
        return None
    ebit = profit_before_tax + interest_expense
    return _q(ebit / interest_expense)


def single_year_ratios(financial: FinancialYear) -> FinancialRatios:
    """Коэффициенты одного отчётного года (без динамики год к году)."""
    revenue = _normalize(financial.revenue, field="revenue")
    net_profit = _normalize(financial.net_profit, field="net_profit")
    total_debt = _normalize(financial.total_debt, field="total_debt")
    short_term_debt = _normalize(financial.short_term_debt, field="short_term_debt")
    equity = _normalize(financial.equity, field="equity")
    cash = _normalize(financial.cash, field="cash")
    interest_expense = _normalize(financial.interest_expense, field="interest_expense")
    profit_before_tax = _normalize(financial.profit_before_tax, field="profit_before_tax")
    receivables = _normalize(financial.receivables, field="receivables")

    negative_equity = equity is not None and equity <= ZERO
    return FinancialRatios(
        year=financial.year,
        latest=financial,
        debt_to_equity=None if negative_equity else _ratio(total_debt, equity),
        debt_to_revenue=_ratio(total_debt, revenue),
        short_term_debt_share=_ratio(short_term_debt, total_debt),
        cash_to_short_term_debt=_ratio(cash, short_term_debt),
        net_margin=_ratio(net_profit, revenue),
        interest_coverage=_interest_coverage(profit_before_tax, interest_expense),
        interest_expense=interest_expense,
        receivables_to_revenue=_ratio(receivables, revenue),
        negative_equity=negative_equity,
        years_available=1,
    )


def compute_financial_ratios(years: Sequence[FinancialYear]) -> FinancialRatios:
    """Коэффициенты по последнему непустому году и динамика год к году.

    Годы можно передавать в любом порядке — домен сортирует их сам. Пустые
    строки (все показатели ``None``/``0``) пропускаются: они не подтверждают
    ни долг, ни выручку.
    """
    ordered = sorted(years, key=lambda item: item.year)
    meaningful = [item for item in ordered if not item.is_empty]
    if not meaningful:
        return FinancialRatios(years_available=len(ordered))

    latest = meaningful[-1]
    base = single_year_ratios(latest)
    previous = next(
        (item for item in reversed(meaningful[:-1]) if item.year == latest.year - 1),
        None,
    )
    revenue_yoy = _yoy_percent(
        _normalize(latest.revenue, field="revenue"),
        _normalize(previous.revenue, field="revenue") if previous is not None else None,
    )
    receivables_yoy = _yoy_percent(
        _normalize(latest.receivables, field="receivables"),
        _normalize(previous.receivables, field="receivables") if previous is not None else None,
    )
    return replace(
        base,
        revenue_yoy_percent=revenue_yoy,
        net_profit_yoy_percent=_yoy_percent(
            _normalize(latest.net_profit, field="net_profit"),
            _normalize(previous.net_profit, field="net_profit") if previous is not None else None,
        ),
        receivables_yoy_percent=receivables_yoy,
        receivables_growth_gap=(
            _q(receivables_yoy - revenue_yoy)
            if receivables_yoy is not None and revenue_yoy is not None
            else None
        ),
        years_available=len(ordered),
    )
