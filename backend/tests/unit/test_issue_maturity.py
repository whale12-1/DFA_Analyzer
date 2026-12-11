"""Юнит-тесты признака погашенного выпуска (`domain.calendar.is_matured`)."""

from __future__ import annotations

from datetime import date

from domain.calendar import is_matured


def test_is_matured_compares_maturity_with_today() -> None:
    """Дата погашения в прошлом — погашен; сегодня и в будущем — действующий."""
    today = date(2026, 12, 11)

    assert is_matured(date(2026, 12, 10), today) is True
    assert is_matured(today, today) is False
    assert is_matured(date(2027, 1, 20), today) is False


def test_is_matured_ignores_unknown_maturity() -> None:
    """Без даты погашения выпуск погашенным не считается (дата могла не извлечься)."""
    assert is_matured(None, date(2026, 12, 11)) is False
