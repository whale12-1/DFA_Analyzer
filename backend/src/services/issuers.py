"""Прикладной сценарий «карточка эмитента»: финансы, риски, выпуски, бенчмарки."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.metrics import IssueMetrics
from domain.scoring import IssuerRiskInput, RiskReason, assess_issuer_risk
from domain.types import RiskLevel
from services.issues import IssueRow


@dataclass(frozen=True, slots=True)
class IssuerCardData:
    """Данные карточки эмитента, подготовленные для презентации."""

    issuer: Issuer
    issue_rows: tuple[IssueRow, ...]
    risk_level: RiskLevel
    risk_score: int
    risk_reasons: tuple[RiskReason, ...]

    @property
    def reason_texts(self) -> tuple[str, ...]:
        """Причины риска в формате «формулировка (+балл)»."""
        return tuple(f"{reason.text} (+{reason.points})" for reason in self.risk_reasons)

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

    :returns: `None`, если эмитент с таким ИНН не найден.
    """
    stmt = (
        select(Issuer)
        .where(Issuer.inn == inn)
        .options(
            selectinload(Issuer.financials),
            selectinload(Issuer.moex_bonds),
            selectinload(Issuer.issues).options(selectinload(DfaIssue.cashflows)),
        )
    )
    issuer = await session.scalar(stmt)
    if issuer is None:
        return None

    latest_financials = issuer.financials[0] if issuer.financials else None
    risk_input = IssuerRiskInput(
        inn=issuer.inn,
        name=issuer.name,
        credit_rating=issuer.credit_rating,
        revenue=latest_financials.revenue if latest_financials else None,
        net_profit=latest_financials.net_profit if latest_financials else None,
        total_debt=latest_financials.total_debt if latest_financials else None,
        equity=latest_financials.equity if latest_financials else None,
        active_lawsuits_sum=latest_financials.active_lawsuits_sum if latest_financials else None,
    )
    assessment = assess_issuer_risk(risk_input)

    issues = sorted(
        issuer.issues,
        key=lambda item: (item.maturity_date is None, item.maturity_date or date.min),
    )
    metrics = await _load_metrics(session, [issue.id for issue in issues])
    issue_rows = tuple(IssueRow(issue=issue, metrics=metrics.get(issue.id)) for issue in issues)

    return IssuerCardData(
        issuer=issuer,
        issue_rows=issue_rows,
        risk_level=assessment.level,
        risk_score=assessment.score,
        risk_reasons=assessment.reasons,
    )
