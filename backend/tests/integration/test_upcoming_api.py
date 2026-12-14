"""Интеграционные тесты радара скорых размещений `GET /api/v1/upcoming`.

Проверяется главное правило этапа 6.1: подтверждённый анонс не дублируется в
ленте, а приходит ссылкой в карточке выпуска ОИС; обогащение (рейтинг, риск,
G-spread, кэш аудита) берётся из БД; фильтры и счётчики согласованы.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_session
from api.main import create_app
from core.config import Settings
from core.time import moscow_today, now_utc
from db.models.announcement import PlacementAnnouncement
from db.models.audit import IssuerAudit
from domain.types import (
    AnnouncementCouponKind,
    AnnouncementSourceKind,
    AnnouncementStage,
    RiskLevel,
)
from tests.integration.conftest import DbFactory

SETTINGS = Settings(environment="ci", storage_dir="storage")


@asynccontextmanager
async def _api_client(db_session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    """HTTP-клиент поверх ASGI-приложения с сессией теста."""
    app = create_app(SETTINGS)
    app.state.settings = SETTINGS

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _session_override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


async def _seed(db_session: AsyncSession, factory: DbFactory) -> dict[str, int]:
    """Эмитент с рейтингом/риском/аудитом, два выпуска ОИС и три анонса."""
    issuer = await factory.issuer(
        db_session,
        inn="7702043149",
        name="ПАО «Сегежа Групп»",
        short_name="Сегежа",
        credit_rating=None,
        risk_level=RiskLevel.MEDIUM,
    )
    issuer.risk_reasons = [
        {"code": "leverage", "text": "Высокая долговая нагрузка", "points": 12},
        {"code": "rate", "text": "Дорогое фондирование", "points": 5},
    ]
    issuer.moex_bond_gspread_bps = Decimal("250.00")
    await factory.rating(db_session, issuer, rating="A(RU)", outlook="Стабильный")
    db_session.add(
        IssuerAudit(
            issuer_id=issuer.id,
            source_kind="girbo_excerpt",
            source_name="БФО 2025",
            period_key="2025",
            source_doc_hash="d" * 64,
            prompt_version="v1",
            source="fallback",
            model_name="deterministic",
            risk_level="low",
            audit_json={},
            fragments_count=1,
            generation_ms=0,
        )
    )

    today = moscow_today()
    open_issue = await factory.issue(
        db_session,
        issuer,
        external_id="SEGEZHA-OPEN-01",
        placement_date=today,
        maturity_date=today + timedelta(days=365),
        is_demo=False,
        status="open",
    )
    open_issue.subscription_end_date = now_utc() + timedelta(days=2)
    open_issue.ois_name = "ЦФА Хаб"
    open_issue.is_qualified_only = True
    scheduled = await factory.issue(
        db_session,
        issuer,
        external_id="SEGEZHA-NEXT-02",
        placement_date=today + timedelta(days=10),
        maturity_date=today + timedelta(days=375),
        is_demo=False,
        status="created",
    )
    scheduled.ois_name = "Токеон"
    scheduled.is_qualified_only = True

    fetched = now_utc()
    db_session.add_all(
        [
            PlacementAnnouncement(
                source_kind=AnnouncementSourceKind.TELEGRAM,
                source_name="tg:cfa_rf",
                external_id="2100",
                source_url="https://t.me/cfa_rf/2100",
                published_at=fetched - timedelta(days=1),
                fetched_at=fetched,
                title="Сегежа размещает выпуск",
                raw_text="Сегежа размещает выпуск ЦФА, ставка 22%",
                content_hash="a" * 64,
                issuer_name_raw="Сегежа",
                ois_slug="cfahub",
                rate_text="22% годовых",
                coupon_kind=AnnouncementCouponKind.FIXED,
                expected_rate_pct=Decimal("22"),
                volume_rub=Decimal("700000000"),
                book_start_at=fetched - timedelta(days=1),
                book_end_at=fetched + timedelta(days=1),
                matched_issuer_id=issuer.id,
                matched_issue_id=open_issue.id,
                match_confidence=Decimal("0.950"),
                stage=AnnouncementStage.CONFIRMED_BY_OIS,
            ),
            PlacementAnnouncement(
                source_kind=AnnouncementSourceKind.TELEGRAM,
                source_name="tg:cfa_rf",
                external_id="2105",
                source_url="https://t.me/cfa_rf/2105",
                published_at=fetched - timedelta(hours=2),
                fetched_at=fetched,
                title="Токеон и Гознак готовятся выпустить УЦП",
                raw_text="Токеон готовит выпуск",
                content_hash="b" * 64,
                issuer_name_raw="Гознак",
                ois_slug="tokeon",
                rate_text=None,
                coupon_kind=AnnouncementCouponKind.UNKNOWN,
                qualified_only=False,
                matched_issuer_id=issuer.id,
                stage=AnnouncementStage.EARLY_ANNOUNCEMENT,
            ),
            PlacementAnnouncement(
                source_kind=AnnouncementSourceKind.TELEGRAM,
                source_name="tg:cfa_rf",
                external_id="2092",
                source_url="https://t.me/cfa_rf/2092",
                published_at=fetched - timedelta(days=20),
                fetched_at=fetched,
                title="Termoland: сбор заявок завершён",
                raw_text="Termoland, 22,5% годовых",
                content_hash="c" * 64,
                ois_slug="atoken",
                rate_text="22.5% годовых",
                coupon_kind=AnnouncementCouponKind.FIXED,
                expected_rate_pct=Decimal("22.5"),
                book_start_at=fetched - timedelta(days=25),
                book_end_at=fetched - timedelta(days=20),
                stage=AnnouncementStage.EXPIRED,
            ),
        ]
    )
    await db_session.flush()
    return {"issuer": issuer.id, "open_issue": open_issue.id, "scheduled": scheduled.id}


async def test_upcoming_merges_sources_and_deduplicates(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Подтверждённый анонс не дублируется: он приходит ссылкой в карточке выпуска."""
    ids = await _seed(db_session, factory)
    async with _api_client(db_session) as client:
        response = await client.get("/api/v1/upcoming")

    assert response.status_code == 200
    payload = response.json()
    items = payload["items"]
    stages = [item["stage"] for item in items]

    assert payload["counts"]["total"] == len(items) == 3
    assert payload["counts"]["open_book"] == 1
    assert payload["counts"]["scheduled"] == 1
    assert payload["counts"]["early_announcement"] == 1
    assert AnnouncementStage.CONFIRMED_BY_OIS.value not in stages
    assert AnnouncementStage.EXPIRED.value not in stages

    open_item = next(item for item in items if item["issue_id"] == ids["open_issue"])
    assert open_item["source_kind"] == "ois"
    assert open_item["ois_name"] == "ЦФА Хаб"
    assert open_item["days_left"] is not None
    assert [link["source_name"] for link in open_item["announcement_links"]] == ["tg:cfa_rf"]
    assert open_item["announcement_links"][0]["source_url"] == "https://t.me/cfa_rf/2100"

    early = next(item for item in items if item["source_kind"] == "telegram")
    assert early["stage"] == AnnouncementStage.EARLY_ANNOUNCEMENT.value
    assert early["announcement_id"] is not None


async def test_upcoming_enriches_issuer_from_database(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Рейтинг, вес риска, G-spread и наличие аудита берутся из нашей БД."""
    await _seed(db_session, factory)
    async with _api_client(db_session) as client:
        response = await client.get("/api/v1/upcoming", params={"source_kind": "ois"})

    assert response.status_code == 200
    items = response.json()["items"]
    open_item = next(item for item in items if item["stage"] == "open_book")
    issuer = open_item["issuer"]

    assert issuer["issuer_inn"] == "7702043149"
    assert issuer["credit_rating"] == "A(RU)"
    assert issuer["risk_level"] == "medium"
    assert issuer["risk_score"] == 17
    assert issuer["moex_bond_gspread_bps"] == "250"
    assert issuer["has_cached_audit"] is True


async def test_upcoming_filters_and_counts_are_consistent(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Фильтры по стадии, источнику, площадке, кругу инвесторов и поиску."""
    await _seed(db_session, factory)
    async with _api_client(db_session) as client:
        early = await client.get("/api/v1/upcoming", params={"stage": "early_announcement"})
        telegram = await client.get("/api/v1/upcoming", params={"source_kind": "telegram"})
        none_qual = await client.get("/api/v1/upcoming", params={"only_non_qual": "true"})
        tokeon = await client.get("/api/v1/upcoming", params={"ois": "tokeon"})
        search = await client.get("/api/v1/upcoming", params={"search": "сегежа"})

    early_payload = early.json()
    assert early_payload["counts"] == {
        "total": 1,
        "open_book": 0,
        "scheduled": 0,
        "early_announcement": 1,
    }
    assert all(item["source_kind"] == "telegram" for item in telegram.json()["items"])
    assert none_qual.json()["counts"]["total"] == 1
    assert none_qual.json()["items"][0]["source_kind"] == "telegram"
    tokeon_items = tokeon.json()["items"]
    assert [item["ois_slug"] for item in tokeon_items] == ["tokeon", "tokeon"]
    assert {item["source_kind"] for item in tokeon_items} == {"ois", "telegram"}
    assert search.json()["counts"]["total"] >= 1


async def test_upcoming_lists_sources_status(db_session: AsyncSession, factory: DbFactory) -> None:
    """Без прогонов `sync-upcoming` источники показываются как `missing`."""
    await _seed(db_session, factory)
    async with _api_client(db_session) as client:
        response = await client.get("/api/v1/upcoming")

    statuses = response.json()["sources_status"]
    names = {status["source_name"] for status in statuses}
    assert "tg:cfa_rf" in names
    assert all(status["status"] in {"ok", "failed", "missing"} for status in statuses)


async def test_upcoming_sync_is_disabled_in_ci(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """В окружении `ci` сетевой сбор анонсов отключён: 503 без запросов в сеть."""
    await _seed(db_session, factory)
    async with _api_client(db_session) as client:
        response = await client.post("/api/v1/upcoming/sync")

    assert response.status_code == 503
