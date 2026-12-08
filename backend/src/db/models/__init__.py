"""ORM-модели. Импорт модуля регистрирует все таблицы в `Base.metadata`."""

from __future__ import annotations

from db.models.cashflow import CashFlowRecord
from db.models.issue import DfaIssue
from db.models.issuer import Issuer, IssuerFinancial
from db.models.moex import MoexBond
from db.models.raw import RawDocument

__all__ = [
    "CashFlowRecord",
    "DfaIssue",
    "Issuer",
    "IssuerFinancial",
    "MoexBond",
    "RawDocument",
]
