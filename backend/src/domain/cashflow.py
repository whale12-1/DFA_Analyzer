"""Денежные потоки инвестора: подписанные потоки, классифицированные выплаты, позиция.

Ключевая идея модели: **домен работает с позицией инвестора**, а не с «сырыми»
строками таблицы `cashflows`. Таблица хранит только классифицированные выплаты
(`coupon` / `redemption`), а отток на приобретение выпуска восстанавливается из
цены размещения (`dfa_issues.placement_price`).

Все суммы — ``Decimal``; передача ``float`` приводит к ``MoneyError``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from domain.money import MONEY_QUANT, ZERO, ensure_decimal
from domain.types import FlowType


class CashFlowError(ValueError):
    """Некорректный набор денежных потоков."""


@dataclass(frozen=True, slots=True)
class MoneyFlow:
    """Подписанный денежный поток с точки зрения инвестора.

    ``amount < 0`` — деньги уходят от инвестора (покупка выпуска),
    ``amount > 0`` — инвестор получает деньги (купон, погашение).
    """

    payment_date: date
    amount: Decimal

    def __post_init__(self) -> None:
        amount = ensure_decimal(self.amount, field="amount")
        object.__setattr__(self, "amount", amount)
        if amount == ZERO:
            msg = "Нулевой денежный поток бессмысленен и искажает XIRR"
            raise CashFlowError(msg)

    @property
    def is_inflow(self) -> bool:
        """Деньги приходят инвестору."""
        return self.amount > ZERO


@dataclass(frozen=True, slots=True)
class CashFlow(MoneyFlow):
    """Классифицированная выплата по выпуску ЦФА."""

    flow_type: FlowType = FlowType.COUPON

    def __post_init__(self) -> None:
        # Явный вызов базового метода: `super()` несовместим с `dataclass(slots=True)`.
        MoneyFlow.__post_init__(self)
        # Нормализация/валидация значения перечисления (ValueError на мусоре).
        object.__setattr__(self, "flow_type", FlowType(self.flow_type))
        if self.flow_type is FlowType.COUPON and self.amount < ZERO:
            msg = "Купонная выплата не может быть отрицательной"
            raise CashFlowError(msg)
        if self.flow_type is FlowType.REDEMPTION and self.amount <= ZERO:
            msg = "Погашение должно быть положительной величиной"
            raise CashFlowError(msg)


@dataclass(frozen=True, slots=True)
class InvestmentPosition:
    """Позиция инвестора: вложенная сумма + будущие выплаты по выпуску."""

    invested_amount: Decimal
    acquisition_date: date
    receipts: tuple[CashFlow, ...]

    def __post_init__(self) -> None:
        invested = ensure_decimal(self.invested_amount, field="invested_amount")
        object.__setattr__(self, "invested_amount", invested.quantize(MONEY_QUANT))
        object.__setattr__(self, "receipts", tuple(self.receipts))
        if invested <= ZERO:
            msg = f"invested_amount должна быть положительной, получено {invested}"
            raise CashFlowError(msg)
        if not self.receipts:
            msg = "Позиция должна содержать хотя бы одну выплату"
            raise CashFlowError(msg)
        for receipt in self.receipts:
            if receipt.payment_date < self.acquisition_date:
                msg = (
                    "Выплата не может быть раньше даты приобретения: "
                    f"{receipt.payment_date} < {self.acquisition_date}"
                )
                raise CashFlowError(msg)

    @property
    def flows(self) -> tuple[MoneyFlow, ...]:
        """Полный набор подписанных потоков: отток на покупку + выплаты."""
        outflow = MoneyFlow(payment_date=self.acquisition_date, amount=-self.invested_amount)
        ordered = sorted(self.receipts, key=lambda flow: flow.payment_date)
        return (outflow, *ordered)

    @property
    def total_received(self) -> Decimal:
        """Сумма всех выплат (без учёта вложений)."""
        return sum((flow.amount for flow in self.receipts), ZERO)

    @property
    def redemption_amount(self) -> Decimal:
        """Сумма погашений (номинал или цена выкупа по call-опциону)."""
        return sum(
            (flow.amount for flow in self.receipts if flow.flow_type is FlowType.REDEMPTION),
            ZERO,
        )

    @property
    def coupon_income(self) -> Decimal:
        """Суммарный купонный доход."""
        return sum(
            (flow.amount for flow in self.receipts if flow.flow_type is FlowType.COUPON),
            ZERO,
        )


def build_position(
    *,
    invested_amount: Decimal,
    acquisition_date: date,
    receipts: Iterable[CashFlow],
) -> InvestmentPosition:
    """Удобный конструктор позиции из любого iterable выплат."""
    return InvestmentPosition(
        invested_amount=invested_amount,
        acquisition_date=acquisition_date,
        receipts=tuple(receipts),
    )
