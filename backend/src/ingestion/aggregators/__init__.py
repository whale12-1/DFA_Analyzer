"""Агрегаторы рынка ЦФА (сверка полноты и добор пробелов, этап 7.3)."""

from __future__ import annotations

from ingestion.aggregators.cfarf import (
    CFARF_API_URL,
    CFARF_BAZA_PAGE,
    PLATFORM_TO_OIS,
    CfarfClient,
    CfarfError,
    CfarfPage,
    CfarfRecord,
    CfarfSnapshot,
    ExistingDocumentLink,
    ExistingIssue,
    PlatformStat,
    ReconcileReport,
    normalize_url,
    parse_baza_payload,
    parse_rate,
    parse_row,
    platform_ois_name,
    raw_issue_from_record,
    reconcile_records,
)

__all__ = [
    "CFARF_API_URL",
    "CFARF_BAZA_PAGE",
    "PLATFORM_TO_OIS",
    "CfarfClient",
    "CfarfError",
    "CfarfPage",
    "CfarfRecord",
    "CfarfSnapshot",
    "ExistingDocumentLink",
    "ExistingIssue",
    "PlatformStat",
    "ReconcileReport",
    "normalize_url",
    "parse_baza_payload",
    "parse_rate",
    "parse_row",
    "platform_ois_name",
    "raw_issue_from_record",
    "reconcile_records",
]
