"""Работа со временем: UTC в БД, Europe/Moscow в бизнес-расчётах.

Правило проекта (см. `.clinerules/01-architecture.md`):
* всё, что пишется в БД, — `datetime` с `tzinfo=UTC`;
* графики платежей и «календарные» бизнес-правила считаются в московском времени.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

MOSCOW_TZ = ZoneInfo("Europe/Moscow")
UTC_TZ = UTC


def now_utc() -> datetime:
    """Текущий момент в UTC (aware)."""
    return datetime.now(tz=UTC_TZ)


def ensure_utc(value: datetime) -> datetime:
    """Привести `datetime` к UTC. Naive-значения считаются UTC (так их отдаёт asyncpg)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC_TZ)
    return value.astimezone(UTC_TZ)


def to_moscow(value: datetime) -> datetime:
    """Перевести момент времени в Europe/Moscow (aware)."""
    return ensure_utc(value).astimezone(MOSCOW_TZ)


def moscow_today() -> date:
    """Текущая календарная дата по Москве (для отсечения прошедших выплат)."""
    return datetime.now(tz=MOSCOW_TZ).date()


def moscow_date_to_utc_midnight(value: date) -> datetime:
    """Полночь календарной даты по Москве, выраженная в UTC.

    Используется, чтобы «дата выплаты» из решения о выпуске (МСК) корректно
    ложилась в БД, где все моменты времени хранятся в UTC.
    """
    local_midnight = datetime.combine(value, time.min, tzinfo=MOSCOW_TZ)
    return local_midnight.astimezone(UTC_TZ)
