"""Рыночный барометр риска: медианный G-spread облигаций эмитента к кривой ОФЗ.

Сервис связывает уже загруженные данные (`moex_bonds`, `ofz_yield_curve`) и
чистый домен :func:`domain.market_risk.compute_issuer_gspread`:

1. читает эмитентов вместе с их биржевыми облигациями (сеть не используется —
   `sync-market` уже обновил `moex_bonds` и кривую ОФЗ);
2. считает медианный спред доходности бумаг эмитента к ОФЗ сопоставимого срока
   (только торгуемые бумаги с реальными сделками и правдоподобной YTM);
3. идемпотентно материализует результат в `issuers.moex_bond_gspread_bps`
   (+ `moex_bond_count`, `moex_bond_gspread_clamped`, `moex_bond_updated_at`) —
   источник для скоринга рисков и симуляции Монте-Карло.

Если у эмитента нет сопоставимых торгуемых бумаг, рыночная оценка сбрасывается
в ``NULL``: устаревший спред не должен влиять на риск. Флаг ``clamped``
показывает, что срок бумаги упирается в край кривой ОФЗ и спред приблизительный.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.time import moscow_today, now_utc
from db.models.issuer import Issuer
from db.models.moex import MoexBond
from domain.benchmark import BondCandidate
from domain.market_risk import compute_issuer_gspread
from services.metrics import load_market_context

logger = structlog.get_logger(__name__)

__all__ = ["IssuerGSpreadReport", "recompute_issuer_gspreads"]


@dataclass(frozen=True, slots=True)
class IssuerGSpreadReport:
    """Итог пересчёта рыночных G-spread эмитентов."""

    as_of: date
    issuers_total: int
    issuers_with_bonds: int
    issuers_with_gspread: int
    issuers_updated: int
    bonds_used: int
    curve_date: date | None
    issuers_clamped: int = 0

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        return [
            (
                f"рыночный G-spread: эмитентов {self.issuers_total}, "
                f"с облигациями {self.issuers_with_bonds}, "
                f"спред рассчитан у {self.issuers_with_gspread}, "
                f"обновлено {self.issuers_updated}"
            ),
            (
                f"кривая ОФЗ: {self.curve_date or 'нет данных'}, "
                f"бумаг в медиане: {self.bonds_used}, "
                f"с клэмпингом края кривой: {self.issuers_clamped}"
            ),
        ]


def bond_candidate(bond: MoexBond) -> BondCandidate:
    """ORM-строка `moex_bonds` → доменный кандидат (без I/O)."""
    return BondCandidate(
        secid=bond.secid,
        short_name=bond.short_name,
        ytm_percent=bond.ytm,
        maturity_date=bond.maturity_date,
        liquidity_tier=bond.liquidity_tier,
        is_traded=bond.is_traded,
        num_trades=bond.num_trades,
        turnover_rub=bond.turnover_rub,
    )


def _apply_gspread(
    issuer: Issuer,
    *,
    gspread_bps: Decimal | None,
    bond_count: int | None,
    clamped: bool | None,
    computed_at: datetime | None,
) -> bool:
    """Записать рыночный спред в эмитента; ``True`` — если что-то изменилось."""
    changed = (
        issuer.moex_bond_gspread_bps != gspread_bps
        or issuer.moex_bond_count != bond_count
        or issuer.moex_bond_gspread_clamped != clamped
        or issuer.moex_bond_updated_at != computed_at
    )
    if not changed:
        return False
    issuer.moex_bond_gspread_bps = gspread_bps
    issuer.moex_bond_count = bond_count
    issuer.moex_bond_gspread_clamped = clamped
    issuer.moex_bond_updated_at = computed_at
    return True


async def recompute_issuer_gspreads(
    session: AsyncSession, *, as_of: date | None = None
) -> IssuerGSpreadReport:
    """Идемпотентно пересчитать рыночные G-spread всех эмитентов с облигациями."""
    today = as_of or moscow_today()
    context = await load_market_context(session, as_of=today)
    issuers = list(
        (await session.scalars(select(Issuer).options(selectinload(Issuer.moex_bonds)))).all()
    )
    computed_at = now_utc()
    with_bonds = 0
    with_gspread = 0
    updated = 0
    bonds_used = 0
    clamped_issuers = 0

    for issuer in issuers:
        if not issuer.moex_bonds:
            if _apply_gspread(
                issuer,
                gspread_bps=None,
                bond_count=None,
                clamped=None,
                computed_at=None,
            ):
                updated += 1
            continue
        with_bonds += 1
        result = compute_issuer_gspread(
            [bond_candidate(bond) for bond in issuer.moex_bonds],
            context.ofz_curve,
            as_of=today,
            key_rate_percent=context.key_rate_percent,
        )
        if result is None:
            if _apply_gspread(
                issuer,
                gspread_bps=None,
                bond_count=None,
                clamped=None,
                computed_at=None,
            ):
                updated += 1
            continue
        with_gspread += 1
        bonds_used += result.bond_count
        if result.clamped:
            clamped_issuers += 1
        if _apply_gspread(
            issuer,
            gspread_bps=result.gspread_bps,
            bond_count=result.bond_count,
            clamped=result.clamped,
            computed_at=computed_at,
        ):
            updated += 1

    await session.flush()
    report = IssuerGSpreadReport(
        as_of=today,
        issuers_total=len(issuers),
        issuers_with_bonds=with_bonds,
        issuers_with_gspread=with_gspread,
        issuers_updated=updated,
        bonds_used=bonds_used,
        curve_date=context.curve_date,
        issuers_clamped=clamped_issuers,
    )
    logger.info(
        "issuer_gspreads_recomputed",
        as_of=str(report.as_of),
        issuers=report.issuers_total,
        with_bonds=report.issuers_with_bonds,
        with_gspread=report.issuers_with_gspread,
        updated=report.issuers_updated,
        bonds_used=report.bonds_used,
        issuers_clamped=report.issuers_clamped,
        curve_date=str(report.curve_date),
    )
    return report
