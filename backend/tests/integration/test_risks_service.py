"""Интеграционные тесты пересчёта рисков и карточки эмитента (отдельная БД).

Проверяется материализация «светофора» в `issuers.risk_level` /
`issuers.risk_reasons` (`services.risks.recompute_risks`, идемпотентность) и
ответ `GET /api/v1/issuers/{inn}`: полные строки отчётности с `null` вместо
фиктивных нулей, блок коэффициентов, структурированные факторы риска и сигналы
долговой спирали.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_session
from api.main import create_app
from core.config import Settings
from db.models import Issuer
from domain.types import RiskLevel
from services.risks import recompute_risks
from tests.integration.conftest import DbFactory

AS_OF = date(2026, 12, 10)


async def _reload(session: AsyncSession, inn: str) -> Issuer:
    """Перечитать эмитента из БД, минуя состояние объектов в identity map."""
    statement = select(Issuer).where(Issuer.inn == inn).execution_options(populate_existing=True)
    issuer = await session.scalar(statement)
    assert issuer is not None
    return issuer


async def test_recompute_sets_high_risk_for_overleveraged_issuer(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    issuer = await factory.issuer(
        db_session,
        inn="9715335241",
        name="ООО «ТАЛЬВЕН»",
        short_name="Тальвен",
        credit_rating=None,
    )
    await factory.financial(
        db_session,
        issuer,
        revenue=Decimal("897385000"),
        net_profit=Decimal("50793000"),
        total_debt=Decimal("6776421000"),
        short_term_debt=Decimal("528407000"),
        long_term_debt=Decimal("6248014000"),
        equity=Decimal("494985000"),
        cash=Decimal("10208000"),
    )

    report = await recompute_risks(db_session, as_of=AS_OF)
    reloaded = await _reload(db_session, issuer.inn)

    assert report.issuers_updated >= 1
    assert reloaded.risk_level == RiskLevel.HIGH
    codes = {item["code"] for item in reloaded.risk_reasons}
    assert {"leverage_critical", "debt_to_revenue_critical"} <= codes
    payload_keys = {"text", "points", "severity", "title", "detail"}
    assert all(payload_keys <= set(item) for item in reloaded.risk_reasons)


async def test_recompute_marks_bank_info_and_sme_medium(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    bank = await factory.issuer(
        db_session,
        inn="7702045051",
        name="Публичное акционерное общество «МТС-Банк»",
        short_name="МТС Банк",
        credit_rating=None,
    )
    sme = await factory.issuer(
        db_session,
        inn="5074092492",
        name="ООО «ВБ ИНВЕСТ»",
        short_name="ВБ Инвест",
        credit_rating=None,
    )

    await recompute_risks(db_session, as_of=AS_OF)

    bank_reloaded = await _reload(db_session, bank.inn)
    sme_reloaded = await _reload(db_session, sme.inn)
    assert bank_reloaded.risk_level != RiskLevel.HIGH
    assert any(
        item["code"] == "financials_not_disclosed_bank" for item in bank_reloaded.risk_reasons
    )
    assert sme_reloaded.risk_level == RiskLevel.MEDIUM
    assert any(item["code"] == "financials_missing" for item in sme_reloaded.risk_reasons)


async def test_recompute_is_idempotent(db_session: AsyncSession, factory: DbFactory) -> None:
    issuer = await factory.issuer(
        db_session,
        inn="7017461443",
        name="ООО «ТЕХНОПРОМ»",
        short_name="Технопром",
        credit_rating=None,
    )
    await factory.financial(
        db_session,
        issuer,
        revenue=Decimal("2204754000"),
        net_profit=Decimal("192501000"),
        total_debt=Decimal("6995000"),
        short_term_debt=Decimal("6995000"),
        equity=Decimal("250413000"),
        cash=Decimal("9183000"),
    )

    first = await recompute_risks(db_session, as_of=AS_OF)
    second = await recompute_risks(db_session, as_of=AS_OF)
    reloaded = await _reload(db_session, issuer.inn)

    assert first.issuers_updated >= 1
    assert second.issuers_updated == 0
    assert reloaded.risk_level == RiskLevel.LOW
    assert first.with_financials >= 1


async def test_issuer_card_api_returns_ratios_and_null_lines(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    issuer = await factory.issuer(
        db_session,
        inn="3666141120",
        name="ООО «ИНТЕГРА»",
        short_name="Интегра",
        credit_rating=None,
    )
    await factory.financial(
        db_session,
        issuer,
        year=2025,
        revenue=Decimal("1100393000"),
        net_profit=Decimal("88138000"),
        total_debt=Decimal("328705000"),
        short_term_debt=None,
        long_term_debt=None,
        equity=Decimal("215302000"),
        cash=None,
        current_assets=Decimal("624492000"),
        total_assets=Decimal("770050000"),
    )
    await factory.financial(
        db_session,
        issuer,
        year=2024,
        revenue=Decimal("1253667000"),
        net_profit=Decimal("9220000"),
        total_debt=Decimal("433323000"),
        equity=Decimal("127164000"),
    )
    await factory.issue(
        db_session,
        issuer,
        external_id="INTEG1",
        placement_date=date(2026, 9, 21),
        maturity_date=date(2030, 9, 21),
    )

    app = create_app(Settings(environment="ci"))

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _session_override

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get(f"/api/v1/issuers/{issuer.inn}")

    assert response.status_code == 200
    payload = response.json()
    latest = payload["financials"][0]
    assert latest["year"] == 2025
    assert latest["revenue"] == "1100393000.00"
    # Отсутствующие строки формы не подменяются фиктивными нулями.
    assert latest["short_term_debt"] is None
    assert latest["long_term_debt"] is None
    assert latest["cash"] is None
    assert latest["source"] == "girbo"
    assert latest["fetched_at"] is not None

    ratios = payload["financial_ratios"]
    assert ratios["year"] == 2025
    assert ratios["debt_to_equity"] is not None
    assert ratios["debt_to_revenue"] is not None
    assert ratios["revenue_yoy_percent"] is not None
    assert ratios["years_available"] == 2

    assert payload["debt_spiral"]["active_dfa_volume"] == "300000000.00"
    assert isinstance(payload["risk_reasons"], list)
    assert payload["risk_reasons"]
    assert payload["risk_factors"]
    assert {"code", "severity", "title", "detail"} <= set(payload["risk_factors"][0])
    assert payload["risk_assessment"]["level"] == payload["risk_level"]
