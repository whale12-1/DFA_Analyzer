"""Интеграционные тесты рыночного G-spread и его влияния на «светофор» (отдельная БД)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Issuer
from domain.types import LiquidityTier, RiskLevel
from services.market_risk import recompute_issuer_gspreads
from services.risks import recompute_risks
from tests.integration.conftest import DbFactory

AS_OF = date(2026, 12, 10)


async def _reload(session: AsyncSession, inn: str) -> Issuer:
    """Перечитать эмитента из БД, минуя состояние identity map."""
    statement = select(Issuer).where(Issuer.inn == inn).execution_options(populate_existing=True)
    issuer = await session.scalar(statement)
    assert issuer is not None
    return issuer


async def test_gspread_is_materialized_and_drives_issuer_risk(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Bond YTM 21.6974% при ОФЗ 14.6974% → 700 б.п. → medium риск."""
    issuer = await factory.issuer(
        db_session,
        inn="7702070139",
        name="БАНК ВТБ (ПАО)",
        short_name="ВТБ",
        credit_rating=None,
    )
    await factory.ofz_curve(db_session)
    await factory.bond(
        db_session,
        issuer,
        secid="RU000TESTVTB",
        ytm=Decimal("21.697400"),
        maturity_date=date(2027, 12, 10),
        liquidity_tier=LiquidityTier.HIGH,
    )

    report = await recompute_issuer_gspreads(db_session, as_of=AS_OF)
    reloaded = await _reload(db_session, issuer.inn)

    assert report.issuers_with_gspread == 1
    assert report.bonds_used == 1
    assert reloaded.moex_bond_gspread_bps == Decimal("700")
    assert reloaded.moex_bond_count == 1
    assert reloaded.moex_bond_updated_at is not None

    await recompute_risks(db_session, as_of=AS_OF)
    scored = await _reload(db_session, issuer.inn)
    codes = {item["code"] for item in scored.risk_reasons}

    assert "market_gspread_elevated" in codes
    assert scored.risk_level == RiskLevel.MEDIUM


async def test_stale_gspread_is_cleared_when_no_comparable_bonds(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Погашенная бумага — рыночной оценки нет, старый спред сбрасывается в NULL."""
    issuer = await factory.issuer(
        db_session,
        inn="7702070140",
        name="ООО «Погашенный выпуск»",
        short_name="Погашенный",
        credit_rating=None,
    )
    issuer.moex_bond_gspread_bps = Decimal("900")
    issuer.moex_bond_count = 1
    await factory.ofz_curve(db_session)
    await factory.bond(
        db_session,
        issuer,
        secid="RU000TESTOLD",
        ytm=Decimal("20.000000"),
        maturity_date=date(2026, 12, 1),
    )
    await db_session.flush()

    await recompute_issuer_gspreads(db_session, as_of=AS_OF)
    reloaded = await _reload(db_session, issuer.inn)

    assert reloaded.moex_bond_gspread_bps is None
    assert reloaded.moex_bond_count is None
    assert reloaded.moex_bond_updated_at is None
