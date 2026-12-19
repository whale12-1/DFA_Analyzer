"""Прикладной сценарий «карточка эмитента»: финансы, риски, выпуски, бенчмарки."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.time import moscow_today
from db.models.bank_metrics import IssuerBankMetrics
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.litigation import IssuerLitigationSnapshot
from db.models.metrics import IssueMetrics
from domain.scoring import NEUTRAL_FACTOR_CODES, IssuerRiskScoring, score_issuer
from domain.types import RiskLevel
from services.issues import IssueRow
from services.risks import (
    issuer_profile,
    load_issuer_bank_metrics,
    load_issuer_latest_litigation,
)


@dataclass(frozen=True, slots=True)
class IssuerCardData:
    """Данные карточки эмитента, подготовленные для презентации."""

    issuer: Issuer
    issue_rows: tuple[IssueRow, ...]
    scoring: IssuerRiskScoring
    bank_metrics: tuple[IssuerBankMetrics, ...] = ()
    litigation_snapshot: IssuerLitigationSnapshot | None = None

    @property
    def risk_data_status(self) -> str:
        """Достаточность данных о риске: ``assessed`` / ``data_insufficient`` / ``unknown``."""
        codes = {factor.code for factor in self.scoring.factors}
        if not codes:
            return "unknown"
        if codes <= NEUTRAL_FACTOR_CODES:
            return "data_insufficient"
        return "assessed"

    @property
    def risk_level(self) -> RiskLevel:
        """Уровень риска («светофор»), пересчитанный на запросе."""
        return self.scoring.level

    @property
    def risk_score(self) -> int:
        """Балл скоринга 0..100 (совместимость с UI)."""
        return self.scoring.score

    @property
    def reason_texts(self) -> tuple[str, ...]:
        """Человекочитаемые причины риска."""
        return self.scoring.reason_texts

    @property
    def benchmark_map(self) -> dict[str, tuple[str, ...]]:
        """`SECID` облигации → выпуски ЦФА, для которых она выбрана бенчмарком."""
        mapping: dict[str, list[str]] = {}
        for row in self.issue_rows:
            secid = row.metrics.moex_benchmark_secid if row.metrics is not None else None
            if secid:
                mapping.setdefault(secid, []).append(row.issue.external_id)
        return {secid: tuple(issues) for secid, issues in mapping.items()}


async def _load_metrics(session: AsyncSession, issue_ids: list[int]) -> dict[int, IssueMetrics]:
    """Прочитать материализованные метрики выпусков одним запросом."""
    if not issue_ids:
        return {}
    rows = await session.scalars(select(IssueMetrics).where(IssueMetrics.issue_id.in_(issue_ids)))
    return {row.issue_id: row for row in rows}


async def fetch_issuer_card(session: AsyncSession, inn: str) -> IssuerCardData | None:
    """Загрузить эмитента со всеми зависимостями и пересчитать риск.

    Риск считается доменом на каждый запрос (отчётность и выпуски уже в памяти),
    поэтому карточка показывает актуальный «светофор» даже до пересчёта пайплайна.

    :returns: `None`, если эмитент с таким ИНН не найден.
    """
    stmt = (
        select(Issuer)
        .where(Issuer.inn == inn)
        .options(
            selectinload(Issuer.financials),
            selectinload(Issuer.moex_bonds),
            selectinload(Issuer.ratings),
            selectinload(Issuer.issues).options(selectinload(DfaIssue.cashflows)),
        )
    )
    issuer = await session.scalar(stmt)
    if issuer is None:
        return None

    bank_metrics = await load_issuer_bank_metrics(session, issuer.inn)
    litigation = await load_issuer_latest_litigation(session, issuer.inn)
    scoring = score_issuer(
        issuer_profile(
            issuer,
            reference_date=moscow_today(),
            bank_metrics=bank_metrics[0] if bank_metrics else None,
            litigation=litigation,
        )
    )

    issues = sorted(
        issuer.issues,
        key=lambda item: (item.maturity_date is None, item.maturity_date or date.min),
    )
    metrics = await _load_metrics(session, [issue.id for issue in issues])
    issue_rows = tuple(IssueRow(issue=issue, metrics=metrics.get(issue.id)) for issue in issues)

    return IssuerCardData(
        issuer=issuer,
        issue_rows=issue_rows,
        scoring=scoring,
        bank_metrics=bank_metrics,
        litigation_snapshot=litigation,
    )
