"""Подбор облигационного бенчмарка MOEX для выпуска ЦФА — чистая логика.

Правила (объяснимые и воспроизводимые):

1. бумага должна **торговаться** (`is_traded`) — неторгуемая котировка не является
   рыночным ориентиром;
2. по бумаге должны быть **реальные сделки** (`num_trades` / оборот): явно нулевые
   сделки = «котировка без сделок», она не подтверждает рыночный ориентир
   (если данные о сделках вообще не переданы — фильтр не применяется);
3. YTM должна быть **правдоподобной**: ``0 < YTM <= ключевая ставка + 30 п.п.``
   (`is_plausible_bond_ytm`). MOEX ISS отдаёт 200–800%+ у амортизируемых и
   структурных бумаг — это «мусор», а не доходность, и в бенчмарки он не идёт;
4. бумага не должна быть **погашена** на дату расчёта;
5. относительные выбросы YTM в пуле эмитента отсекаются по медиане
   (`trim_ytm_outliers`) — одна «тяжёлая» котировка не определяет ориентир;
6. приоритет — по **ликвидности** (``high`` > ``medium`` > ``low``), затем по
   близости срока погашения к сроку ЦФА.

Ликвидность в приоритете: сравнение доходности имеет смысл только с бумагой,
по которой есть реальные сделки; при равной ликвидности выбирается сопоставимая
дюрация (см. `docs/domain-glossary.md`).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from domain.money import ZERO, ensure_decimal
from domain.types import LiquidityTier

LIQUIDITY_WEIGHT: dict[LiquidityTier, int] = {
    LiquidityTier.HIGH: 0,
    LiquidityTier.MEDIUM: 1,
    LiquidityTier.LOW: 2,
}
UNKNOWN_LIQUIDITY_WEIGHT = 3

#: Допустимое превышение YTM облигации над ключевой ставкой ЦБ, п.п. Всё, что
#: выше, — «мусор» ISS (амортизация/структурный график даёт 200–1000%+).
MAX_YTM_OVER_KEY_RATE_PERCENT = Decimal("30")
#: Нижняя граница верхнего порога, если ключевая ставка низкая.
MIN_YTM_UPPER_BOUND_PERCENT = Decimal("40")
#: Резервный верхний порог, когда ключевая ставка неизвестна.
FALLBACK_MAX_YTM_PERCENT = Decimal("50")
#: Максимальный по модулю рыночный спред ЦФА к бенчмарку, который ещё считается
#: рыночным сигналом (б.п.): расхождение больше 20 п.п. между доходностью ЦФА и
#: облигации того же эмитента — признак искажённого бенчмарка (амортизация,
#: разовая сделка), а не рыночная премия. Премия в −5000..−79000 б.п. не
#: публикуется как сигнал.
MAX_REASONABLE_SPREAD_BPS = Decimal("2000")
#: Отсечение относительных выбросов YTM: множитель к медиане пула...
YTM_OUTLIER_RATIO = Decimal("2.5")
#: ...и минимальное абсолютное отклонение (п.п.), ниже которого это не выброс.
YTM_OUTLIER_MIN_DEVIATION_PERCENT = Decimal("20")


def ytm_upper_bound(key_rate_percent: Decimal | int | str | None = None) -> Decimal:
    """Верхняя граница правдоподобной YTM облигации, % годовых.

    Считается от ключевой ставки ЦБ (ставка + 30 п.п. кредитного стресса), но
    не ниже 40%. Если ключевая ставка неизвестна — резервный предел 50%.
    """
    if key_rate_percent is None:
        return FALLBACK_MAX_YTM_PERCENT
    key_rate = ensure_decimal(key_rate_percent, field="key_rate_percent")
    return max(MIN_YTM_UPPER_BOUND_PERCENT, key_rate + MAX_YTM_OVER_KEY_RATE_PERCENT)


def is_plausible_bond_ytm(
    ytm: Decimal | int | str | None,
    *,
    key_rate_percent: Decimal | int | str | None = None,
) -> bool:
    """Правдоподобна ли YTM облигации: ``0 < ytm <= ytm_upper_bound(КС)``."""
    if ytm is None:
        return False
    try:
        value = ensure_decimal(ytm, field="ytm")
    except ValueError:
        return False
    return ZERO < value <= ytm_upper_bound(key_rate_percent)


def is_reasonable_spread(spread_bps: Decimal | int | str) -> bool:
    """Похож ли спред ЦФА к бенчмарку на рыночный сигнал (``|spread| <= 2000``)."""
    value = ensure_decimal(spread_bps, field="spread_bps")
    return abs(value) <= MAX_REASONABLE_SPREAD_BPS


@dataclass(frozen=True, slots=True)
class BondCandidate:
    """Кандидат в бенчмарки: облигация эмитента на Мосбирже."""

    secid: str
    short_name: str
    ytm_percent: Decimal
    maturity_date: date
    liquidity_tier: LiquidityTier
    is_traded: bool = True
    num_trades: int | None = None
    turnover_rub: Decimal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "ytm_percent", ensure_decimal(self.ytm_percent, field="ytm"))
        object.__setattr__(self, "liquidity_tier", LiquidityTier(self.liquidity_tier))
        if self.turnover_rub is not None:
            object.__setattr__(
                self,
                "turnover_rub",
                ensure_decimal(self.turnover_rub, field="turnover_rub"),
            )


def has_real_trades(candidate: BondCandidate) -> bool:
    """Есть ли по бумаге реальные сделки (или данные о сделках неизвестны).

    Явно нулевые ``num_trades``/``turnover_rub`` означают «котировка без
    сделок» и не подтверждают рыночный ориентир. Если же оба поля не переданы
    (старые строки, демо-данные), фильтр не применяется: отсутствие данных
    не равно отсутствию сделок.
    """
    if candidate.num_trades is not None:
        if candidate.num_trades > 0:
            return True
        return candidate.turnover_rub is not None and candidate.turnover_rub > ZERO
    if candidate.turnover_rub is not None:
        return candidate.turnover_rub > ZERO
    return True


def is_valid_benchmark(
    candidate: BondCandidate,
    *,
    as_of: date,
    key_rate_percent: Decimal | int | str | None = None,
) -> bool:
    """Годится ли бумага как рыночный ориентир на дату расчёта."""
    return (
        candidate.is_traded
        and candidate.maturity_date > as_of
        and has_real_trades(candidate)
        and is_plausible_bond_ytm(candidate.ytm_percent, key_rate_percent=key_rate_percent)
    )


def _median_decimal(values: Sequence[Decimal]) -> Decimal:
    """Медиана набора ``Decimal`` (средний элемент или полусумма двух средних)."""
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / Decimal(2)


def trim_ytm_outliers(candidates: Sequence[BondCandidate]) -> tuple[BondCandidate, ...]:
    """Убрать относительные выбросы YTM, опираясь на медиану пула.

    Абсолютный «мусор» уже отсечён порогом правдоподобия; здесь остаются
    случаи, когда одна бумага эмитента даёт доходность в разы выше остальных
    (амортизация, нестандартный график). Отсечение включается только при
    ``len(pool) >= 3``: по одной-двум бумагам выброс статистически не отличим
    от нормального разброса. Если после отсечения пул опустел — возвращается
    исходный набор (не выдумываем отсутствие данных).
    """
    pool = tuple(candidates)
    if len(pool) < 3:
        return pool
    median_ytm = _median_decimal([bond.ytm_percent for bond in pool])
    low = median_ytm / YTM_OUTLIER_RATIO
    high = median_ytm * YTM_OUTLIER_RATIO
    kept = tuple(
        bond
        for bond in pool
        if abs(bond.ytm_percent - median_ytm) <= YTM_OUTLIER_MIN_DEVIATION_PERCENT
        or low <= bond.ytm_percent <= high
    )
    return kept or pool


def select_benchmark(
    candidates: Iterable[BondCandidate] | Sequence[BondCandidate],
    *,
    target_maturity: date,
    as_of: date,
    key_rate_percent: Decimal | int | str | None = None,
) -> BondCandidate | None:
    """Выбрать наиболее релевантную облигацию эмитента для сравнения с ЦФА.

    :returns: ``None``, если ни одна бумага не проходит фильтры (нет реальных
        сделок, погашена, YTM вне коридора правдоподобия).
    """

    def sort_key(bond: BondCandidate) -> tuple[int, int, str]:
        distance = abs((bond.maturity_date - target_maturity).days)
        weight = LIQUIDITY_WEIGHT.get(bond.liquidity_tier, UNKNOWN_LIQUIDITY_WEIGHT)
        return (weight, distance, bond.secid)

    valid = [
        bond
        for bond in candidates
        if is_valid_benchmark(bond, as_of=as_of, key_rate_percent=key_rate_percent)
    ]
    if not valid:
        return None
    pool = trim_ytm_outliers(valid)
    if not pool:  # pragma: no cover - trim_ytm_outliers не возвращает пустой набор
        return None
    return min(pool, key=sort_key)
