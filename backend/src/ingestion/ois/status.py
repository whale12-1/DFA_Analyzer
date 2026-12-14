"""Нормализация текстовых статусов выпусков из таблиц раскрытия (этап 6.1).

Часть площадок (МРЦ, Мадригал ОИС) публикует статус выпуска свободным текстом
(«В обороте», «Погашен», «Сбор заявок»). В `dfa_issues.status` хранится
машинный код (`open` / `released` / `burned`), на котором работают фильтры
жизненного цикла скринера. Исходный текст остаётся в `raw_payload`, поэтому
перевод — чистая функция без потери информации.
"""

from __future__ import annotations

from typing import Final

#: Правила перевода: маркеры текста → код статуса (порядок важен).
_STATUS_RULES: Final[tuple[tuple[tuple[str, ...], str], ...]] = (
    (
        (
            "сбор заявок",
            "размещение заявок",
            "идёт размещение",
            "идет размещение",
            "в процессе размещения",
            "приём заявок",
            "прием заявок",
            "book building",
        ),
        "open",
    ),
    (("погашен", "погашено", "погашена", "исключен из обращения"), "burned"),
    (("в обороте", "размещен", "размещён", "выпущен", "действует"), "released"),
)


def normalize_disclosure_status(value: str | None) -> str | None:
    """Перевести текст статуса площадки в код (`open`/`released`/`burned`)."""
    if not value:
        return None
    lowered = value.casefold()
    for markers, code in _STATUS_RULES:
        if any(marker in lowered for marker in markers):
            return code
    return None


__all__ = ["normalize_disclosure_status"]
