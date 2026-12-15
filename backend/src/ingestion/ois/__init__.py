"""Живые коннекторы ОИС (этапы 2Б, 3А-2, 3А-4, 3Г-2, 3Г-4, 4А и 4Б).

Реестр площадок: «Токеон» (публичный JSON + PDF решений), «ЦФА Хаб» (каталог
эмиссий + подписанные PDF), «СПБ Биржа» и «ВТБ» (статические страницы раскрытия,
решения в `.zip`, PDF распаковывается), «Атомайз» (открытый JSON-каталог
эмиссий, подписанные ссылки на zip с PDF решения), «Банк Уралсиб» (список
прямых PDF решений), «ВТБ Капитал Трейдинг» (PDF + `.zip`, `.rar` пропускается),
«Лайтхаус» (PDF + `.zip` в блоках раскрытия), «МРЦ» (таблица раскрытия +
решения в `.zip`), «Мадригал ОИС» (таблица раскрытия + прямые PDF решений),
«Сбер (Цифровые активы)» (внутренний JSON-каталог витрины + PDF решения в
`multipart/form-data`) и «А-Токен» (Альфа-Банк: ссылки на ZIP/PDF из публичной
ленты `t.me/s/cfa_rf`). Все источники не требуют авторизации.
"""

from __future__ import annotations

from collections.abc import Sequence

from ingestion.ois.atoken import AtokenConnector
from ingestion.ois.atomyze import AtomyzeConnector
from ingestion.ois.base import BaseOisConnector, DocumentRef, OisCatalog, OisParseError, RawOisIssue
from ingestion.ois.cfahub import CfahubConnector
from ingestion.ois.documents import ArchiveDocumentConnector
from ingestion.ois.efbank import EfbankConnector
from ingestion.ois.gazprombank import GazprombankConnector
from ingestion.ois.lighthouse import LighthouseConnector
from ingestion.ois.madrigal import MadrigalConnector
from ingestion.ois.masterchain import MasterchainConnector
from ingestion.ois.mrz import MrzConnector
from ingestion.ois.normalizer import NormalizedIssue, NormalizeReport, normalize_raw_issue
from ingestion.ois.rostatus import RostatusConnector
from ingestion.ois.sber import SberConnector
from ingestion.ois.spbexchange import SpbExchangeConnector
from ingestion.ois.sputnik import SputnikConnector
from ingestion.ois.sync import OisSyncResult, sync_ois_connector
from ingestion.ois.tokeon import TokeonConnector
from ingestion.ois.uralsib import UralsibConnector
from ingestion.ois.vtb import VtbConnector
from ingestion.ois.vtbcapital import VtbCapitalConnector

#: Порядок подключения площадок в `scripts.sync_ois`.
CONNECTOR_TYPES: tuple[type[BaseOisConnector], ...] = (
    TokeonConnector,
    CfahubConnector,
    SpbExchangeConnector,
    VtbConnector,
    AtomyzeConnector,
    UralsibConnector,
    VtbCapitalConnector,
    LighthouseConnector,
    MrzConnector,
    MadrigalConnector,
    SberConnector,
    AtokenConnector,
    GazprombankConnector,
    RostatusConnector,
    MasterchainConnector,
    EfbankConnector,
    SputnikConnector,
)


def connector_types_for(slugs: Sequence[str] = ()) -> tuple[type[BaseOisConnector], ...]:
    """Отобрать коннекторы по слагам (пустой список — все подключённые).

    :raises ValueError: слаг не соответствует ни одной подключённой площадке.
    """
    if not slugs:
        return CONNECTOR_TYPES
    wanted = {slug.strip().lower() for slug in slugs if slug.strip()}
    known = {connector.slug for connector in CONNECTOR_TYPES}
    unknown = wanted - known
    if unknown:
        available = ", ".join(sorted(known))
        msg = f"неизвестные площадки: {', '.join(sorted(unknown))}; доступны: {available}"
        raise ValueError(msg)
    return tuple(connector for connector in CONNECTOR_TYPES if connector.slug in wanted)


__all__ = [
    "CONNECTOR_TYPES",
    "ArchiveDocumentConnector",
    "AtokenConnector",
    "AtomyzeConnector",
    "BaseOisConnector",
    "CfahubConnector",
    "DocumentRef",
    "EfbankConnector",
    "GazprombankConnector",
    "LighthouseConnector",
    "MadrigalConnector",
    "MasterchainConnector",
    "MrzConnector",
    "NormalizeReport",
    "NormalizedIssue",
    "OisCatalog",
    "OisParseError",
    "OisSyncResult",
    "RawOisIssue",
    "RostatusConnector",
    "SberConnector",
    "SpbExchangeConnector",
    "SputnikConnector",
    "TokeonConnector",
    "UralsibConnector",
    "VtbCapitalConnector",
    "VtbConnector",
    "connector_types_for",
    "normalize_raw_issue",
    "sync_ois_connector",
]
