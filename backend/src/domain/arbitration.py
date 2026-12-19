"""Чистая доменная логика оценки арбитражных исков и банкротств (строго ``Decimal``).

Модуль не делает I/O и не импортирует ORM/HTTP. Входы — снимки из
``issuer_litigation_snapshots`` и ``issuer_bank_metrics``.

Принципы защиты от ложных срабатываний:

* **малая база**: ускорение темпа считается только при ``>= 3`` дел за 90 дней
  (или ``>= 5`` за 180 дней) и сумме выше порога материальности, чтобы
  переход ``0 → 1`` мелкий иск на 50 тыс. ₽ не поднимал «светофор»;
* **деление на ноль**: вместо ``def_sum / 0`` при нулевой базовой линии
  используется доля суммы к выручке/капиталу;
* **крупные банки** (``IssuerKind.BANK``): розничные споры игнорируются;
  проверяются только материальные суммы к капиталу ЦБ РФ (``capital_f123`` /
  ``equity_f806``) и банкротные сигналы;
* **банкротный стоп-фактор**: ``fedresurs_is_bankrupt`` /
  ``bankruptcy_cases_active > 0`` / свежее намерение кредитора должнику
  (``<= 90`` дн.) всегда дают ``HIGH`` и не гасятся контрбалансом рейтинга.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from domain.issuer_kind import IssuerKind
from domain.money import ZERO, format_rub, safe_divide
from domain.types import RiskSeverity

__all__ = [
    "ARBITRATION_ACCEL_HIGH",
    "ARBITRATION_ACCEL_MEDIUM",
    "ARBITRATION_MIN_CASES_90D",
    "ARBITRATION_MIN_CASES_180D",
    "BANK_CAPITAL_HIGH_RATIO",
    "BANK_CAPITAL_MEDIUM_RATIO",
    "BANK_MATERIAL_CLAIM_FLOOR_RUB",
    "CORP_ACTIVE_MATERIAL_FLOOR_RUB",
    "CORP_MATERIAL_FLOOR_RUB",
    "INTENTION_HIGH_DAYS",
    "INTENTION_MEDIUM_DAYS",
    "ArbitrationSignal",
    "BankCapitalSnapshot",
    "LitigationSnapshot",
    "evaluate_arbitration_risk",
]

ARBITRATION_MIN_CASES_90D: Final = 3
ARBITRATION_MIN_CASES_180D: Final = 5
ARBITRATION_ACCEL_MEDIUM: Final = Decimal("2.0")
ARBITRATION_ACCEL_HIGH: Final = Decimal("3.0")

CORP_MATERIAL_FLOOR_RUB: Final = Decimal("10000000")  # 10 млн ₽
CORP_ACTIVE_MATERIAL_FLOOR_RUB: Final = Decimal("1000000")  # 1 млн ₽
CORP_90D_REV_MEDIUM: Final = Decimal("0.02")
CORP_90D_REV_HIGH: Final = Decimal("0.05")
CORP_90D_EQ_HIGH: Final = Decimal("0.15")
CORP_ACTIVE_REV_MEDIUM: Final = Decimal("0.03")
CORP_ACTIVE_REV_HIGH: Final = Decimal("0.10")
CORP_ACTIVE_EQ_MEDIUM: Final = Decimal("0.10")
CORP_ACTIVE_EQ_HIGH: Final = Decimal("0.25")

#: Минимальный порог материальности одного иска для банков (50 млн ₽).
BANK_MATERIAL_CLAIM_FLOOR_RUB: Final = Decimal("50000000")
BANK_CAPITAL_MEDIUM_RATIO: Final = Decimal("0.02")
BANK_CAPITAL_HIGH_RATIO: Final = Decimal("0.05")
BANK_CAPITAL_ACCEL_MIN_RATIO: Final = Decimal("0.005")

#: Окна давности подтверждённого намерения кредитора о банкротстве эмитента.
INTENTION_HIGH_DAYS: Final = 90
INTENTION_MEDIUM_DAYS: Final = 365

_FOUR: Final = Decimal("4")
_TWO: Final = Decimal("2")


@dataclass(frozen=True, slots=True)
class BankCapitalSnapshot:
    """Минимальный срез банковских форм ЦБ РФ для скоринга (чистый домен)."""

    report_date: date
    capital_f123: Decimal | None = None
    total_assets_f806: Decimal | None = None
    equity_f806: Decimal | None = None
    net_profit_f807: Decimal | None = None
    n1_0: Decimal | None = None
    n1_1: Decimal | None = None
    n1_2: Decimal | None = None

    @property
    def effective_capital(self) -> Decimal | None:
        """Капитал банка для проверки материальности: F123, иначе F806."""
        if self.capital_f123 is not None and self.capital_f123 > ZERO:
            return self.capital_f123
        if self.equity_f806 is not None and self.equity_f806 > ZERO:
            return self.equity_f806
        return None


@dataclass(frozen=True, slots=True)
class LitigationSnapshot:
    """Агрегированный снимок арбитражных исков и банкротных сигналов (чистый домен)."""

    as_of_date: date
    source: str
    def_count_90d: int | None = None
    def_sum_90d: Decimal | None = None
    def_count_180d: int | None = None
    def_sum_180d: Decimal | None = None
    def_count_prev_365d: int | None = None
    def_sum_prev_365d: Decimal | None = None
    def_active_count: int | None = None
    def_active_sum: Decimal | None = None
    bankruptcy_cases_active: int | None = None
    fedresurs_status_code: str | None = None
    fedresurs_is_bankrupt: bool = False
    fedresurs_debtor_intentions_90d: int = 0
    fedresurs_last_debtor_intention_date: date | None = None


@dataclass(frozen=True, slots=True)
class ArbitrationSignal:
    """Один объяснимый сигнал арбитражного или банкротного риска."""

    code: str
    severity: RiskSeverity
    title: str
    detail: str
    params: dict[str, object] | None = None


def _bankruptcy_signals(
    snapshot: LitigationSnapshot,
    *,
    reference_date: date,
    has_investment_grade: bool = False,
    is_healthy_bank: bool = False,
) -> list[ArbitrationSignal]:
    signals: list[ArbitrationSignal] = []
    if snapshot.fedresurs_is_bankrupt:
        status_note = (
            f" (код статуса {snapshot.fedresurs_status_code})"
            if snapshot.fedresurs_status_code
            else ""
        )
        signals.append(
            ArbitrationSignal(
                code="bankruptcy_status_fedresurs",
                severity=RiskSeverity.HIGH,
                title="Статус банкротства по данным Федресурса",
                detail=(
                    f"в Федресурсе зафиксирована процедура несостоятельности/банкротства"
                    f"{status_note}"
                ),
                params={
                    "source": snapshot.source,
                    "status_code": snapshot.fedresurs_status_code,
                },
            )
        )
    if snapshot.bankruptcy_cases_active is not None and snapshot.bankruptcy_cases_active > 0:
        signals.append(
            ArbitrationSignal(
                code="bankruptcy_active_case",
                severity=RiskSeverity.HIGH,
                title="Активное банкротное дело в арбитраже",
                detail=(
                    f"найдено активных банкротных дел (тип Б): {snapshot.bankruptcy_cases_active}"
                ),
                params={"cases": snapshot.bankruptcy_cases_active},
            )
        )
    last_date = snapshot.fedresurs_last_debtor_intention_date
    if last_date is not None:
        age_days = max(0, (reference_date - last_date).days)
        if age_days <= INTENTION_HIGH_DAYS:
            single_unconfirmed = (
                not snapshot.fedresurs_is_bankrupt
                and (snapshot.bankruptcy_cases_active or 0) == 0
                and snapshot.fedresurs_debtor_intentions_90d <= 1
                and (has_investment_grade or is_healthy_bank)
            )
            if single_unconfirmed:
                basis = (
                    "устойчивый банк по нормативам ЦБ РФ"
                    if is_healthy_bank
                    else "инвестиционный рейтинг"
                )
                signals.append(
                    ArbitrationSignal(
                        code="bankruptcy_intention_recent",
                        severity=RiskSeverity.MEDIUM,
                        title="Одиночное уведомление о намерении банкротить эмитента",
                        detail=(
                            "в Федресурсе опубликовано одиночное намерение кредитора от "
                            f"{last_date.isoformat()} ({age_days} дн. назад); процедура "
                            "банкротства и активные дела не выявлены, уровень ограничен "
                            f"до среднего ({basis})"
                        ),
                        params={
                            "date": last_date.isoformat(),
                            "age_days": age_days,
                            "intentions_90d": snapshot.fedresurs_debtor_intentions_90d,
                        },
                    )
                )
            else:
                signals.append(
                    ArbitrationSignal(
                        code="bankruptcy_intention_recent",
                        severity=RiskSeverity.HIGH,
                        title="Свежее уведомление о намерении банкротить эмитента",
                        detail=(
                            f"в Федресурсе опубликовано намерение кредитора от "
                            f"{last_date.isoformat()} ({age_days} дн. назад)"
                        ),
                        params={
                            "date": last_date.isoformat(),
                            "age_days": age_days,
                            "intentions_90d": snapshot.fedresurs_debtor_intentions_90d,
                        },
                    )
                )
        elif age_days <= INTENTION_MEDIUM_DAYS:
            signals.append(
                ArbitrationSignal(
                    code="bankruptcy_intention_past_year",
                    severity=RiskSeverity.MEDIUM,
                    title="Уведомление о намерении банкротить эмитента за последний год",
                    detail=(
                        f"последнее намерение кредитора от {last_date.isoformat()} "
                        f"({age_days} дн. назад)"
                    ),
                    params={"date": last_date.isoformat(), "age_days": age_days},
                )
            )
        else:
            signals.append(
                ArbitrationSignal(
                    code="bankruptcy_intention_stale",
                    severity=RiskSeverity.INFO,
                    title="Архивное уведомление о намерении банкротить эмитента",
                    detail=(
                        f"уведомление от {last_date.isoformat()} ({age_days} дн. назад — "
                        "старше 1 года, уровень не повышает)"
                    ),
                    params={"date": last_date.isoformat(), "age_days": age_days},
                )
            )
    return signals


def _bank_lawsuit_signals(
    snapshot: LitigationSnapshot,
    *,
    bank_metrics: BankCapitalSnapshot | None,
) -> list[ArbitrationSignal]:
    """Банковский режим: розничные споры игнорируются, важна только доля к капиталу ЦБ."""
    if snapshot.def_sum_90d is None and snapshot.def_active_sum is None:
        return []
    capital = bank_metrics.effective_capital if bank_metrics is not None else None
    if capital is None or capital <= ZERO:
        return [
            ArbitrationSignal(
                code="arbitration_bank_data_gap",
                severity=RiskSeverity.INFO,
                title="Пробел данных: капитал банка ЦБ РФ не загружен",
                detail=(
                    "без капитала по форме 123/806 доля крупных исков к капиталу не оценивается; "
                    "банкротный статус проверяется отдельно"
                ),
            )
        ]

    sum_90d = snapshot.def_sum_90d or ZERO
    baseline_90d = (
        snapshot.def_sum_prev_365d / _FOUR
        if snapshot.def_sum_prev_365d is not None and snapshot.def_sum_prev_365d > ZERO
        else None
    )
    ratio_90d = safe_divide(sum_90d, capital)
    if ratio_90d >= BANK_CAPITAL_HIGH_RATIO:
        return [
            ArbitrationSignal(
                code="arbitration_bank_capital_critical",
                severity=RiskSeverity.HIGH,
                title="Крупные судебные иски к банку превышают 5% капитала",
                detail=(
                    f"за 90 дн. иски к банку {format_rub(sum_90d)} = {ratio_90d:.2%} капитала ЦБ "
                    f"({format_rub(capital)})"
                ),
                params={"sum_90d": str(sum_90d), "capital": str(capital)},
            )
        ]
    if ratio_90d >= BANK_CAPITAL_MEDIUM_RATIO:
        return [
            ArbitrationSignal(
                code="arbitration_bank_capital_elevated",
                severity=RiskSeverity.MEDIUM,
                title="Крупные судебные иски к банку 2–5% капитала",
                detail=(
                    f"за 90 дн. иски к банку {format_rub(sum_90d)} = {ratio_90d:.2%} капитала ЦБ "
                    f"({format_rub(capital)})"
                ),
                params={"sum_90d": str(sum_90d), "capital": str(capital)},
            )
        ]
    if baseline_90d is not None and ratio_90d >= BANK_CAPITAL_ACCEL_MIN_RATIO:
        accel = safe_divide(sum_90d, baseline_90d)
        if accel >= ARBITRATION_ACCEL_HIGH:
            return [
                ArbitrationSignal(
                    code="arbitration_acceleration_medium",
                    severity=RiskSeverity.MEDIUM,
                    title="Ускорение крупных исков к банку",
                    detail=(
                        f"за 90 дн. {format_rub(sum_90d)} ({ratio_90d:.2%} капитала), "
                        f"в {accel:.1f}× выше базовой линии {format_rub(baseline_90d)}"
                    ),
                    params={"accel_90d": f"{accel:.2f}", "sum_90d": str(sum_90d)},
                )
            ]
    return []


def _corporate_lawsuit_signals(
    snapshot: LitigationSnapshot,
    *,
    revenue: Decimal | None,
    equity: Decimal | None,
) -> list[ArbitrationSignal]:
    """Оценка ускорения и материальности исков для корпоратов, лизинга и SPV."""
    signals: list[ArbitrationSignal] = []
    pos_rev = revenue if (revenue is not None and revenue > ZERO) else None
    pos_eq = equity if (equity is not None and equity > ZERO) else None

    # 1. Нагрузка активных исков к выручке / капиталу (порог материальности от 1 млн ₽).
    if (
        snapshot.def_active_sum is not None
        and snapshot.def_active_sum >= CORP_ACTIVE_MATERIAL_FLOOR_RUB
    ):
        active_sum = snapshot.def_active_sum
        rev_ratio = safe_divide(active_sum, pos_rev) if pos_rev is not None else None
        eq_ratio = safe_divide(active_sum, pos_eq) if pos_eq is not None else None
        if (rev_ratio is not None and rev_ratio > CORP_ACTIVE_REV_HIGH) or (
            eq_ratio is not None and eq_ratio > CORP_ACTIVE_EQ_HIGH
        ):
            signals.append(
                ArbitrationSignal(
                    code="arbitration_active_high",
                    severity=RiskSeverity.HIGH,
                    title="Высокая нагрузка активных судебных исков",
                    detail=_format_ratio_detail(active_sum, rev_ratio, eq_ratio),
                    params={"active_sum": str(active_sum)},
                )
            )
        elif (rev_ratio is not None and rev_ratio > CORP_ACTIVE_REV_MEDIUM) or (
            eq_ratio is not None and eq_ratio > CORP_ACTIVE_EQ_MEDIUM
        ):
            signals.append(
                ArbitrationSignal(
                    code="arbitration_active_medium",
                    severity=RiskSeverity.MEDIUM,
                    title="Заметный объём активных судебных исков",
                    detail=_format_ratio_detail(active_sum, rev_ratio, eq_ratio),
                    params={"active_sum": str(active_sum)},
                )
            )

    # 2. Ускорение исков за 90 дней против базовой линии (защита от малой базы и /0).
    sum_90d = snapshot.def_sum_90d or ZERO
    count_90d = snapshot.def_count_90d or 0
    if count_90d >= ARBITRATION_MIN_CASES_90D and sum_90d >= CORP_MATERIAL_FLOOR_RUB:
        baseline_90d = (
            snapshot.def_sum_prev_365d / _FOUR
            if snapshot.def_sum_prev_365d is not None and snapshot.def_sum_prev_365d > ZERO
            else None
        )
        rev_90d = safe_divide(sum_90d, pos_rev) if pos_rev is not None else None
        eq_90d = safe_divide(sum_90d, pos_eq) if pos_eq is not None else None
        if baseline_90d is not None:
            accel = safe_divide(sum_90d, baseline_90d)
            if accel >= ARBITRATION_ACCEL_HIGH and (
                (rev_90d is not None and rev_90d >= CORP_90D_REV_HIGH)
                or (eq_90d is not None and eq_90d >= CORP_90D_EQ_HIGH)
            ):
                signals.append(
                    ArbitrationSignal(
                        code="arbitration_acceleration_high",
                        severity=RiskSeverity.HIGH,
                        title="Резкое ускорение исков в роли ответчика (90 дн.)",
                        detail=(
                            f"дел: {count_90d}, сумма {format_rub(sum_90d)} — в {accel:.1f}× выше "
                            f"квартальной базовой линии {format_rub(baseline_90d)}"
                        ),
                        params={"accel_90d": f"{accel:.2f}", "count_90d": count_90d},
                    )
                )
            elif accel >= ARBITRATION_ACCEL_MEDIUM and (
                (rev_90d is not None and rev_90d >= CORP_90D_REV_MEDIUM)
                or (pos_rev is None and sum_90d >= CORP_MATERIAL_FLOOR_RUB)
                or (sum_90d >= CORP_MATERIAL_FLOOR_RUB and rev_90d is None)
            ):
                signals.append(
                    ArbitrationSignal(
                        code="arbitration_acceleration_medium",
                        severity=RiskSeverity.MEDIUM,
                        title="Ускорение исков в роли ответчика (90 дн.)",
                        detail=(
                            f"дел: {count_90d}, сумма {format_rub(sum_90d)} — в {accel:.1f}× выше "
                            f"квартальной базовой линии {format_rub(baseline_90d)}"
                        ),
                        params={"accel_90d": f"{accel:.2f}", "count_90d": count_90d},
                    )
                )
        elif (rev_90d is not None and rev_90d >= CORP_90D_REV_HIGH) or (
            eq_90d is not None and eq_90d >= CORP_90D_EQ_HIGH
        ):
            # Базовая линия равна нулю — не делим на 0, оцениваем долю к масштабу.
            signals.append(
                ArbitrationSignal(
                    code="arbitration_acceleration_medium",
                    severity=RiskSeverity.MEDIUM,
                    title="Всплеск новых исков при нулевой базе (90 дн.)",
                    detail=(
                        f"дел: {count_90d}, сумма {format_rub(sum_90d)}; "
                        + _format_ratio_detail(sum_90d, rev_90d, eq_90d)
                    ),
                    params={"count_90d": count_90d, "sum_90d": str(sum_90d)},
                )
            )
    return signals


def _format_ratio_detail(
    amount: Decimal,
    rev_ratio: Decimal | None,
    eq_ratio: Decimal | None,
) -> str:
    parts = [f"сумма {format_rub(amount)}"]
    if rev_ratio is not None:
        parts.append(f"{rev_ratio:.1%} выручки")
    if eq_ratio is not None:
        parts.append(f"{eq_ratio:.1%} капитала")
    return ", ".join(parts)


def evaluate_arbitration_risk(
    snapshot: LitigationSnapshot | None,
    *,
    kind: IssuerKind,
    reference_date: date,
    revenue: Decimal | None = None,
    equity: Decimal | None = None,
    bank_metrics: BankCapitalSnapshot | None = None,
    has_investment_grade: bool = False,
    is_healthy_bank: bool = False,
) -> list[ArbitrationSignal]:
    """Оценить арбитражные и банкротные сигналы эмитента."""
    if snapshot is None:
        return []
    signals = _bankruptcy_signals(
        snapshot,
        reference_date=reference_date,
        has_investment_grade=has_investment_grade,
        is_healthy_bank=is_healthy_bank,
    )
    if kind is IssuerKind.BANK:
        signals.extend(_bank_lawsuit_signals(snapshot, bank_metrics=bank_metrics))
    else:
        signals.extend(_corporate_lawsuit_signals(snapshot, revenue=revenue, equity=equity))
    return signals
