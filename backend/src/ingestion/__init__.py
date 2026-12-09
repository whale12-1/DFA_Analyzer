"""Коннекторы официальных рыночных источников (этап 2А).

Слой `ingestion` — адаптеры к внешним API: транспорт (`http`), контур Raw
(`raw`), коннекторы ЦБ РФ (`cbr`) и MOEX ISS (`moex`), журнал запусков (`runs`).

Разрешённые зависимости: `ingestion → db, core, domain`. Бизнес-математика
живёт в `domain`, HTTP и SQL — здесь; API-схемы коннекторы не знают.
"""

from __future__ import annotations

from ingestion.http import HttpSettings, MarketHttpClient, MarketHttpError
from ingestion.raw import store_raw_document

__all__ = [
    "HttpSettings",
    "MarketHttpClient",
    "MarketHttpError",
    "store_raw_document",
]
