"""Кириллица → латиница для стабильных машинных кодов выпусков (этап 7.3).

Коды выпусков в `dfa_issues.external_id` — ASCII, даже если площадка называет
документ по-русски (`Решение о выпуске ЦФА_НОВИКОМ_191224.doc`). Транслитерация
детерминированная и без внешних зависимостей, чтобы повторный синк давал тот же
``external_id``.
"""

from __future__ import annotations

import re
from typing import Final

_TRANSLIT: Final[dict[str, str]] = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}


def transliterate(text: str) -> str:
    """Перевести кириллицу в латиницу (остальные символы — как есть)."""
    return "".join(_TRANSLIT.get(char.lower(), char) for char in text)


def ascii_code(text: str, *, max_length: int = 96) -> str:
    """Стабильный ASCII-код из произвольной подписи: пробелы/разделители → `-`."""
    transliterated = transliterate(text).upper()
    slug = re.sub(r"[^A-Z0-9.]+", "-", transliterated).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:max_length].strip("-")


__all__ = ["ascii_code", "transliterate"]
