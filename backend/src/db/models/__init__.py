"""ORM-модели. Импорт модуля регистрирует все таблицы в `Base.metadata`."""

from __future__ import annotations

from db.models.announcement import PlacementAnnouncement
from db.models.audit import IssuerAudit
from db.models.bank_metrics import IssuerBankMetrics
from db.models.cashflow import CashFlowRecord
from db.models.issue import DfaIssue
from db.models.issuer import Issuer, IssuerFinancial
from db.models.litigation import IssuerLitigationSnapshot
from db.models.metrics import IssueMetrics
from db.models.moex import MoexBond
from db.models.profile import IssuerProfileRecord
from db.models.rates import CbrKeyRate, OfzYieldCurve
from db.models.rating import IssuerRating
from db.models.raw import RawDocument
from db.models.report import IssueReport
from db.models.sync import SyncRun

__all__ = [
    "CashFlowRecord",
    "CbrKeyRate",
    "DfaIssue",
    "IssueMetrics",
    "IssueReport",
    "Issuer",
    "IssuerAudit",
    "IssuerBankMetrics",
    "IssuerFinancial",
    "IssuerLitigationSnapshot",
    "IssuerProfileRecord",
    "IssuerRating",
    "MoexBond",
    "OfzYieldCurve",
    "PlacementAnnouncement",
    "RawDocument",
    "SyncRun",
]
