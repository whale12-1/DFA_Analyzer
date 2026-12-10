"""Денежные примитивы домена. Только ``Decimal``, никаких ``float``."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

MONEY_QUANT = Decimal("0.01")
RATE_QUANT = Decimal("0.000001")
PERCENT_QUANT = Decimal("0.0001")
BPS_QUANT = Decimal("1")
HUNDRED = Decimal(100)
ONE = Decimal(1)
ZERO = Decimal(0)


class MoneyError(ValueError):
    """Некорректная денежная величина."""


def ensure_decimal(value: object, *, field: str = "value") -> Decimal:
    """Привести значение к ``Decimal`` и запретить ``float``.

    ``float`` недопустим: двоичная арифметика даёт ошибки в копейках и в ставках,
    а финансовый отчёт должен быть воспроизводим бит-в-бит.

    Параметр намеренно типизирован как ``object``: функция — runtime-барьер
    для значений, приходящих из внешних слоёв (JSON, CSV, ORM).
    """
    if isinstance(value, bool):
        msg = f"{field}: ожидалось число, получен bool"
        raise MoneyError(msg)
    if isinstance(value, float):
        msg = f"{field}: float запрещён — используйте Decimal (например, Decimal('0.01'))"
        raise MoneyError(msg)
    if isinstance(value, Decimal):
        result = value
    else:
        try:
            result = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:  # pragma: no cover - защита от мусора
            msg = f"{field}: не удалось привести {value!r} к Decimal"
            raise MoneyError(msg) from exc
    if not result.is_finite():
        msg = f"{field}: значение должно быть конечным числом, получено {result}"
        raise MoneyError(msg)
    return result


def quantize_money(value: Decimal | int | str) -> Decimal:
    """Округлить до копеек (ROUND_HALF_UP, как в бухгалтерском учёте)."""
    return ensure_decimal(value).quantize(MONEY_QUANT)


def quantize_percent(value: Decimal | int | str) -> Decimal:
    """Округлить процентную величину до 0.0001 п.п."""
    return ensure_decimal(value, field="percent").quantize(PERCENT_QUANT)


def quantize_bps(value: Decimal | int | str) -> Decimal:
    """Округлить величину в базисных пунктах до целого."""
    return ensure_decimal(value, field="bps").quantize(BPS_QUANT)


def percent_to_fraction(percent: Decimal | int | str) -> Decimal:
    """18.25 (%) -> 0.1825 (доля)."""
    return ensure_decimal(percent, field="percent") / HUNDRED


def format_rub(value: Decimal | int | str | None) -> str:
    """Сумма в рублях для человекочитаемых расшифровок: ``10 000 000 ₽``.

    Используется только в текстовых причинах риска и сигналах детекторов —
    сами расчёты ведутся в ``Decimal``, никакого ``float``.
    """
    if value is None:
        return "нет данных"
    amount = ensure_decimal(value, field="amount").quantize(Decimal("1"))
    return f"{amount:,}".replace(",", " ") + " ₽"


def fraction_to_percent(fraction: Decimal | int | str) -> Decimal:
    """0.1825 (доля) -> 18.25 (%)."""
    return ensure_decimal(fraction, field="fraction") * HUNDRED


def safe_divide(
    numerator: Decimal | int | str,
    denominator: Decimal | int | str,
    *,
    default: Decimal = ZERO,
) -> Decimal:
    """Деление с защитой от нуля (для коэффициентов риск-скоринга)."""
    num = ensure_decimal(numerator, field="numerator")
    den = ensure_decimal(denominator, field="denominator")
    if den == ZERO:
        return default
    return num / den
