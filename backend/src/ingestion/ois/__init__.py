"""Живые коннекторы ОИС (этап 2Б).

Реестр площадок: «Токеон» (публичный JSON + PDF решений) и «ЦФА Хаб»
(каталог эмиссий + подписанные PDF). Оба источника не требуют авторизации
и не используют капчу.
"""

from __future__ import annotations

from ingestion.ois.base import BaseOisConnector, DocumentRef, OisCatalog, OisParseError, RawOisIssue
from ingestion.ois.cfahub import CfahubConnector
from ingestion.ois.normalizer import NormalizedIssue, NormalizeReport, normalize_raw_issue
from ingestion.ois.sync import OisSyncResult, sync_ois_connector
from ingestion.ois.tokeon import TokeonConnector

#: Порядок подключения площадок в `scripts.sync_ois`.
CONNECTOR_TYPES: tuple[type[BaseOisConnector], ...] = (TokeonConnector, CfahubConnector)

__all__ = [
    "CONNECTOR_TYPES",
    "BaseOisConnector",
    "CfahubConnector",
    "DocumentRef",
    "NormalizeReport",
    "NormalizedIssue",
    "OisCatalog",
    "OisParseError",
    "OisSyncResult",
    "RawOisIssue",
    "TokeonConnector",
    "normalize_raw_issue",
    "sync_ois_connector",
]
