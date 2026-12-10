"""Вспомогательные функции разбора текста PDF (чистые, без I/O).

Здесь живут только работа со строками: нормализация, поиск сумм/дат по подписи
поля, построение короткой цитаты и определение отрицания («не предусмотрено»).
Правила под конкретные шаблоны ОИС — в :mod:`extraction.deterministic`.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from domain.extraction import QUOTE_MAX_CHARS, QUOTE_MIN_CHARS
from domain.money import ensure_decimal

DATE_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})\.(\d{4})\b")
#: Число с пробелами-разделителями разрядов (ровно по 3 цифры) и запятой/точкой.
#: Жадный `\d[\d\s]*` склеивал соседние числа («2 000 3.8» → 20003.8), поэтому
#: группы разрядов жёстко по три цифры.
AMOUNT_RE = re.compile(r"\d{1,3}(?:[ \u00a0\u2007\u202f]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?")
PERCENT_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")

#: Отрицательные формулировки: оговорка прямо отсутствует.
NEGATION_MARKERS = (
    "не предусмотрен",
    "не предусматрива",
    "отсутству",
    "не вправе",
    "не допускается",
    "не может",
    "не обеспечен",
    "не является",
)


def flatten(text: str) -> str:
    """Схлопнуть текст в одну строку (подписи и значения таблиц рядом)."""
    return re.sub(r"\s+", " ", text).strip()


def parse_date(raw: str) -> date | None:
    """Разобрать дату ``dd.mm.yyyy`` (год вне 1990–2100 отбрасывается)."""
    match = DATE_RE.search(raw)
    if match is None:
        return None
    day, month, year = (int(part) for part in match.groups())
    try:
        parsed = date(year, month, day)
    except ValueError:
        return None
    return parsed if 1990 <= year <= 2100 else None


def find_dates(text: str) -> list[date]:
    """Все даты ``dd.mm.yyyy`` в порядке появления.

    Дубликаты **не удаляются**: в таблицах процентных периодов окончание
    периода i совпадает с началом периода i+1, и именно позиция в списке
    определяет, какая дата — выплата (чётные/нечётные индексы).
    """
    result: list[date] = []
    for match in DATE_RE.finditer(text):
        parsed = parse_date(match.group(0))
        if parsed is not None:
            result.append(parsed)
    return result


def parse_amount(raw: str) -> Decimal | None:
    """Разобрать денежную/процентную величину из фрагмента текста."""
    match = AMOUNT_RE.search(raw)
    if match is None:
        return None
    cleaned = re.sub(r"[\s\u00a0\u2007\u202f]", "", match.group(0)).replace(",", ".")
    try:
        return ensure_decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None


def parse_percent(raw: str) -> Decimal | None:
    """Разобрать процент из фрагмента (``16,0%`` → ``16.0``)."""
    match = PERCENT_RE.search(raw)
    if match is None:
        return None
    return parse_amount(match.group(1))


def text_after(text: str, label: str, *, window: int = 160) -> str | None:
    """Фрагмент текста сразу после подписи поля (``label`` — регулярное выражение)."""
    match = re.search(label, text, re.IGNORECASE)
    if match is None:
        return None
    return text[match.end() : match.end() + window]


def amount_after(text: str, label: str, *, window: int = 160) -> Decimal | None:
    """Первая сумма после подписи поля."""
    fragment = text_after(text, label, window=window)
    return None if fragment is None else parse_amount(fragment)


def percent_after(text: str, label: str, *, window: int = 160) -> Decimal | None:
    """Первый процент после подписи поля."""
    fragment = text_after(text, label, window=window)
    return None if fragment is None else parse_percent(fragment)


def date_after(text: str, label: str, *, window: int = 160) -> date | None:
    """Первая дата после подписи поля."""
    fragment = text_after(text, label, window=window)
    return None if fragment is None else parse_date(fragment)


def first_amount_after(text: str, labels: tuple[str, ...], *, window: int = 160) -> Decimal | None:
    """Первая сумма по списку возможных подписей (шаблоны ОИС отличаются)."""
    for label in labels:
        value = amount_after(text, label, window=window)
        if value is not None:
            return value
    return None


def first_date_after(text: str, labels: tuple[str, ...], *, window: int = 160) -> date | None:
    """Первая дата по списку возможных подписей."""
    for label in labels:
        value = date_after(text, label, window=window)
        if value is not None:
            return value
    return None


def is_negated(fragment: str, *, markers: tuple[str, ...] = NEGATION_MARKERS) -> bool:
    """Есть ли в фрагменте отрицание («не предусмотрено», «отсутствует»).

    :param markers: набор формулировок отрицания; для разных типов оговорок он
        отличается («не может» — ограничение права, а не его отсутствие).
    """
    lowered = fragment.lower()
    return any(marker in lowered for marker in markers)


def quote_around(text: str, start: int, end: int) -> str:
    """Короткая точная цитата 150–300 символов вокруг найденного фрагмента.

    Цитата расширяется до границ предложений: начинается не позже чем за
    ``QUOTE_MIN_CHARS // 3`` символов до совпадения и обрезается на конце
    предложения, если удаётся уложиться в ``QUOTE_MAX_CHARS``. Если ближайшая
    граница предложения даёт цитату короче ``QUOTE_MIN_CHARS`` (в PDF сразу за
    формулировкой идёт номер пункта — «… Не предусмотрено. 8. Ограничение …»),
    цитата не обрезается: берётся окно ``QUOTE_MAX_CHARS`` целиком.
    """
    left = max(0, start - QUOTE_MIN_CHARS // 3)
    window = text[left : left + QUOTE_MAX_CHARS]
    if len(window) <= QUOTE_MIN_CHARS:
        return window.strip()
    min_cut = QUOTE_MIN_CHARS - 40
    boundary = max(window.rfind(". "), window.rfind("; "), window.rfind(": "))
    if boundary >= min_cut and boundary + 1 >= QUOTE_MIN_CHARS:
        return window[: boundary + 1].strip()
    return window.strip()[:QUOTE_MAX_CHARS]


def payment_dates_from_block(block: str, *, max_dates: int = 96) -> tuple[date, ...]:
    """Даты выплат из таблицы процентных периодов.

    Таблицы ЦФА Хаб и Токеон перечисляют даты парами «начало периода — окончание
    периода» (иногда с номером периода перед парой). Поэтому даты выплат — это
    каждая вторая дата блока, начиная с индекса 1.
    """
    dates = find_dates(block)[:max_dates]
    return tuple(dates[1::2])


def period_starts_from_block(block: str, *, max_dates: int = 96) -> tuple[date, ...]:
    """Даты начала процентных периодов — каждая первая дата пары."""
    dates = find_dates(block)[:max_dates]
    return tuple(dates[0::2])


def payments_per_year(payment_dates: tuple[date, ...]) -> int | None:
    """Оценить периодичность выплат по числу дат за календарный год."""
    if not payment_dates:
        return None
    span_days = (payment_dates[-1] - payment_dates[0]).days
    if span_days <= 0:
        return None
    per_year = round(len(payment_dates) * 365 / span_days)
    return per_year if per_year in (1, 2, 4, 12) else None


__all__ = [
    "AMOUNT_RE",
    "DATE_RE",
    "NEGATION_MARKERS",
    "amount_after",
    "date_after",
    "find_dates",
    "first_amount_after",
    "first_date_after",
    "flatten",
    "is_negated",
    "parse_amount",
    "parse_date",
    "parse_percent",
    "payment_dates_from_block",
    "payments_per_year",
    "percent_after",
    "period_starts_from_block",
    "quote_around",
    "text_after",
]
