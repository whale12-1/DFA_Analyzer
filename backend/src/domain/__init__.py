"""Чистое ядро предметной области DFA Analyzer.

Правила модуля (см. `.clinerules/01-architecture.md`):

* никаких импортов `sqlalchemy`, `fastapi`, `httpx`, `redis`, `asyncpg`;
* никакого ввода-вывода (файлы, сеть, БД) — только вычисления;
* все денежные величины — ``decimal.Decimal``; ``float`` запрещён;
* функции детерминированы и покрыты юнит-тестами.
"""

from __future__ import annotations

__all__ = [
    "cashflow",
    "inn",
    "money",
    "returns",
    "schedule",
    "scoring",
    "tax",
    "types",
    "xirr",
]
