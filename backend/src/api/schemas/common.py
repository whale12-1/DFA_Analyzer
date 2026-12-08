"""Общие примитивы схем API: базовый класс и канонический формат Decimal-строк.

Денежные и процентные величины отдаются **строками** в фиксированном формате,
чтобы исключить искажения при JSON-сериализации (JS `number` — это float64).
Frontend форматирует эти строки для отображения, но никогда не считает по ним
бизнес-показатели самостоятельно.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, PlainSerializer, WithJsonSchema

MONEY_PRECISION = Decimal("0.01")
PERCENT_PRECISION = Decimal("0.0001")


def decimal_to_str(value: Decimal, precision: Decimal = MONEY_PRECISION) -> str:
    """Канонический строковый формат Decimal: `18.42`, `0.00`, `1234567.89`."""
    return format(value.quantize(precision, rounding=ROUND_HALF_UP), "f")


def money_to_str(value: Decimal | None) -> str | None:
    """Деньги в рублях с точностью до копейки."""
    return None if value is None else decimal_to_str(value, MONEY_PRECISION)


def percent_to_str(value: Decimal | None) -> str | None:
    """Проценты годовых с точностью до 0.0001 п.п."""
    return None if value is None else decimal_to_str(value, PERCENT_PRECISION)


def bps_to_str(value: Decimal | None) -> str | None:
    """Базисные пункты (целые)."""
    return None if value is None else decimal_to_str(value, Decimal("1"))


def utc_now() -> datetime:
    """Текущий момент в UTC для поля `generated_at`."""
    return datetime.now(tz=UTC)


DecimalStr = Annotated[
    Decimal,
    PlainSerializer(lambda value: decimal_to_str(value), return_type=str, when_used="json"),
    WithJsonSchema({"type": "string", "examples": ["1234567.89"]}, mode="serialization"),
]


class ApiModel(BaseModel):
    """Базовый класс всех схем ответа."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True, extra="forbid")

    def model_dump_json_safe(self) -> dict[str, Any]:  # pragma: no cover - утилита отладки
        """Отладочный дамп."""
        return self.model_dump(mode="json")
