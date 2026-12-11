"""Производственный календарь РФ и корректировка дат выплат (Europe/Moscow).

Список нерабочих праздничных дней ведётся вручную (2025–2027) — этого достаточно
для walking skeleton. При подключении реального источника (производственный
календарь ЦБ/Минтруда) меняется только содержимое ``_HOLIDAYS``.

Бизнес-правило: если расчётная дата выплаты попадает на выходной/праздник,
выплата переносится на **предыдущий** рабочий день (типовая практика
эмитентов ЦФА и облигационных программ).
"""

from __future__ import annotations

from datetime import date, timedelta

# Нерабочие праздничные дни РФ (приближённый, вручную поддерживаемый набор).
_HOLIDAYS: frozenset[date] = frozenset(
    {
        # 2025
        *(date(2025, 1, day) for day in range(1, 9)),
        date(2025, 2, 24),
        date(2025, 3, 10),
        date(2025, 5, 1),
        date(2025, 5, 2),
        date(2025, 5, 8),
        date(2025, 5, 9),
        date(2025, 6, 12),
        date(2025, 6, 13),
        date(2025, 11, 3),
        date(2025, 11, 4),
        date(2025, 12, 31),
        # 2026
        *(date(2026, 1, day) for day in range(1, 12)),
        date(2026, 2, 23),
        date(2026, 3, 9),
        date(2026, 5, 1),
        date(2026, 5, 11),
        date(2026, 6, 12),
        date(2026, 11, 4),
        date(2026, 12, 31),
        # 2027
        *(date(2027, 1, day) for day in range(1, 11)),
        date(2027, 2, 23),
        date(2027, 3, 8),
        date(2027, 5, 3),
        date(2027, 5, 10),
        date(2027, 6, 14),
        date(2027, 11, 4),
    }
)

CALENDAR_COVERAGE_YEARS = range(2025, 2028)


def is_weekend(value: date) -> bool:
    """Суббота или воскресенье."""
    return value.weekday() >= 5


def is_holiday(value: date) -> bool:
    """Нерабочий праздничный день (по вручную поддерживаемому списку)."""
    return value in _HOLIDAYS


def is_business_day(value: date) -> bool:
    """Рабочий день: не выходной и не праздник."""
    return not is_weekend(value) and not is_holiday(value)


def previous_business_day(value: date) -> date:
    """Ближайший рабочий день не позже ``value``."""
    current = value
    for _ in range(30):
        if is_business_day(current):
            return current
        current -= timedelta(days=1)
    msg = f"Не удалось найти рабочий день рядом с {value}"  # pragma: no cover
    raise ValueError(msg)  # pragma: no cover


def next_business_day(value: date) -> date:
    """Ближайший рабочий день не раньше ``value``."""
    current = value
    for _ in range(30):
        if is_business_day(current):
            return current
        current += timedelta(days=1)
    msg = f"Не удалось найти рабочий день рядом с {value}"  # pragma: no cover
    raise ValueError(msg)  # pragma: no cover


def add_months(value: date, months: int) -> date:
    """Прибавить месяцы, «прижимая» день к концу месяца (31.03 + 1 мес = 30.04)."""
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = value.day
    while True:
        try:
            return date(year, month, day)
        except ValueError:
            day -= 1


def is_matured(maturity_date: date | None, today: date) -> bool:
    """Выпуск погашен, если дата погашения строго раньше ``today``.

    Выпуск без известной даты погашения погашенным **не** считается: дата могла
    не извлечься из PDF решения о выпуске, и прятать такой выпуск из скринера
    нельзя. Домен не знает про «сегодня» — опорная дата приходит извне
    (``core.time.moscow_today`` для API).
    """
    return maturity_date is not None and maturity_date < today


def shift_to_business_day(value: date, *, convention: str = "previous") -> date:
    """Скорректировать дату по конвенции ``previous`` или ``following``."""
    if convention == "previous":
        return previous_business_day(value)
    if convention == "following":
        return next_business_day(value)
    msg = f"Неизвестная конвенция корректировки даты: {convention!r}"
    raise ValueError(msg)
