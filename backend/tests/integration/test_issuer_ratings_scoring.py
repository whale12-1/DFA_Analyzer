"""Интеграция кредитных рейтингов в риск-скоринг и API (этап 3Б-2).

Проверяется связка «БД → домен → API»: `recompute_risks` подгружает
`issuer_ratings`, калибрует «светофор» (первоклассный рейтинг не даёт `high` за
серийные выпуски), а карточка эмитента и скринер отдают рейтинг и его группу.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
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


@asynccontextmanager
async def _client(session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """HTTP-клиент поверх ASGI-приложения с подменённой сессией БД."""
    app = create_app(Settings(environment="ci"))

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def test_recompute_uses_ratings_and_calms_prime_issuer(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """ВТБ с AAA и тремя серийными выпусками — не `high`."""
    issuer = await factory.issuer(
        db_session,
        inn="7702070139",
        name="БАНК ВТБ (ПАО)",
        short_name="ВТБ",
        credit_rating=None,
        risk_level=RiskLevel.HIGH,
    )
    await factory.rating(db_session, issuer, agency="acra", rating="AAA(RU)")
    await factory.rating(db_session, issuer, agency="raexpert", rating="ruAAA")
    for index, placement in enumerate((date(2026, 1, 15), date(2026, 5, 15), date(2026, 9, 15))):
        await factory.issue(
            db_session,
            issuer,
            external_id=f"VTBR-{index}",
            placement_date=placement,
            maturity_date=date(2027, 1, 15),
            is_demo=False,
        )

    report = await recompute_risks(db_session, as_of=AS_OF)
    reloaded = await _reload(db_session, issuer.inn)

    assert report.with_ratings >= 1
    assert reloaded.risk_level is not RiskLevel.HIGH
    codes = {item["code"] for item in reloaded.risk_reasons}
    assert "rating_investment_grade" in codes
    assert "debt_spiral_combination" not in codes
    serial = next(item for item in reloaded.risk_reasons if item["code"] == "serial_borrowing")
    assert serial["severity"] == "info"


async def test_recompute_keeps_high_for_issuer_without_rating(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """ООО «Тальвен» без рейтинга остаётся `high` после интеграции рейтингов."""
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

    await recompute_risks(db_session, as_of=AS_OF)
    reloaded = await _reload(db_session, issuer.inn)

    assert reloaded.risk_level == RiskLevel.HIGH
    assert {item["code"] for item in reloaded.risk_reasons} >= {
        "leverage_critical",
        "debt_to_revenue_critical",
    }


async def test_issuer_card_api_exposes_ratings_and_best_rating(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Карточка эмитента отдаёт массив `ratings` и актуальный `best_rating`."""
    issuer = await factory.issuer(
        db_session,
        inn="7702045051",
        name="Публичное акционерное общество «МТС-Банк»",
        short_name="МТС Банк",
        credit_rating=None,
    )
    await factory.rating(db_session, issuer, agency="acra", rating="A(RU)", outlook="Позитивный")
    await factory.rating(
        db_session,
        issuer,
        agency="raexpert",
        rating="ruA",
        outlook="Стабильный",
    )

    async with _client(db_session) as client:
        response = await client.get(f"/api/v1/issuers/{issuer.inn}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["best_rating"] == "A(RU)"
    assert len(payload["ratings"]) == 2
    assert [item["agency"] for item in payload["ratings"]] == ["acra", "raexpert"]
    assert all(item["is_withdrawn"] is False for item in payload["ratings"])
    assert all(item["quality"] == "investment_mid" for item in payload["ratings"])
    assert payload["ratings"][0]["rating_date"] is not None
    assert payload["ratings"][0]["fetched_at"] is not None


async def test_issuer_card_ignores_withdrawn_rating(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Отозванный рейтинг остаётся в истории, но не становится `best_rating`."""
    issuer = await factory.issuer(
        db_session,
        inn="7831000122",
        name="Акционерное общество «Акционерный Банк «РОССИЯ»»",
        short_name="АО «АБ «РОССИЯ»»",
        credit_rating=None,
    )
    await factory.rating(
        db_session,
        issuer,
        agency="acra",
        rating="AAA(RU)",
        outlook=None,
        is_withdrawn=True,
    )

    async with _client(db_session) as client:
        response = await client.get(f"/api/v1/issuers/{issuer.inn}")

    assert response.status_code == 200
    payload = response.json()
    assert payload["best_rating"] is None
    assert len(payload["ratings"]) == 1
    assert payload["ratings"][0]["is_withdrawn"] is True
    assert payload["ratings"][0]["quality"] is None


async def test_issues_api_exposes_issuer_rating(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Скринер отдаёт актуальный рейтинг эмитента в каждой строке."""
    rated = await factory.issuer(
        db_session,
        inn="4401116480",
        name="ПАО «Совкомбанк»",
        short_name="Совкомбанк",
        credit_rating=None,
    )
    await factory.rating(db_session, rated, agency="acra", rating="AA(RU)")
    await factory.rating(db_session, rated, agency="raexpert", rating="ruAA")
    unrated = await factory.issuer(
        db_session,
        inn="5074092492",
        name="ООО «ВБ ИНВЕСТ»",
        short_name="ВБ Инвест",
        credit_rating=None,
    )
    await factory.issue(db_session, rated, external_id="SOVCOM-1", is_demo=False)
    await factory.issue(db_session, unrated, external_id="VB-1", is_demo=False)

    async with _client(db_session) as client:
        response = await client.get("/api/v1/issues", params={"data_scope": "live"})

    assert response.status_code == 200
    items = {item["external_id"]: item for item in response.json()["items"]}
    assert items["SOVCOM-1"]["issuer_rating"] == "AA(RU)"
    assert items["VB-1"]["issuer_rating"] is None


async def test_market_meta_counts_issuers_with_ratings(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Шапка UI видит число эмитентов с действующим рейтингом."""
    issuer = await factory.issuer(
        db_session,
        inn="7720261827",
        name="АО «ГТЛК»",
        short_name="ГТЛК",
        credit_rating=None,
    )
    await factory.rating(db_session, issuer, agency="acra", rating="AA-(RU)")

    async with _client(db_session) as client:
        response = await client.get("/api/v1/meta/market")

    assert response.status_code == 200
    payload = response.json()
    assert payload["issuers_with_ratings_count"] >= 1
    assert "last_ratings_acra_sync" in payload
    assert "last_ratings_raexpert_sync" in payload
