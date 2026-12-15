"""Интеграционный тест Cbonds в радаре `/upcoming` (этап 7.2).

Проверяется сквозной путь: синхронизация `web:cbonds` со структурированными
анонсами → матчинг эмитентов (в т.ч. `Termoland` ↔ `ООО "УК "ТЕРМОЛЭНД"`) и
дедупликация с выпуском ОИС → выдача `GET /api/v1/upcoming`: подтверждённый
анонс приходит ссылкой в карточке выпуска и не дублируется отдельной строкой.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_session
from api.main import create_app
from core.config import Settings
from core.time import MOSCOW_TZ, now_utc
from domain.types import AnnouncementStage
from ingestion.announcements import sync_upcoming
from ingestion.announcements.cbonds import CBONDS_CFA_ASSETS_URL
from tests.integration.conftest import DbFactory

SETTINGS = Settings(
    environment="local",
    storage_dir="storage",
    upcoming_tg_channels=[],
    upcoming_rss_feeds=[],
    upcoming_cbonds_enabled=True,
    upcoming_cbonds_url=CBONDS_CFA_ASSETS_URL,
)


@asynccontextmanager
async def _api_client(db_session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(SETTINGS)
    app.state.settings = SETTINGS

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _session_override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


class _FakeResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self.status_code = 200
        self.text = json.dumps(payload, ensure_ascii=False)
        self.headers: Mapping[str, str] = {}


class _FakeClient:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload
        self.urls: list[str] = []

    async def get_response(
        self,
        url: str,
        *,
        params: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        raise_for_status: bool = True,
    ) -> _FakeResponse:
        _ = (params, headers, raise_for_status)
        self.urls.append(url)
        return _FakeResponse(self._payload)


def _cbonds_item(
    *,
    item_id: int,
    document: str,
    end_day: str,
    maturity_day: str,
    operator: str,
    amount: str,
) -> dict[str, object]:
    return {
        "id": item_id,
        "document": document,
        "date_of_end_placing": end_day,
        "maturity_date": maturity_day,
        "remaining_outstand_amount": amount,
        "status_id": 256,
        "status_name": "Размещается",
        "information_system_operator_name": operator,
    }


async def test_cbonds_sync_matches_issuer_and_deduplicates_issue(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    now = now_utc()
    today = now.astimezone(MOSCOW_TZ).date()
    end_day = today + timedelta(days=3)
    maturity_day = today + timedelta(days=120)
    end_text = end_day.strftime("%d.%m.%Y")
    maturity_text = maturity_day.strftime("%d.%m.%Y")

    issuer = await factory.issuer(
        db_session,
        inn="7702043149",
        name="ПАО «Сегежа Групп»",
        short_name="Сегежа",
    )
    issue = await factory.issue(
        db_session,
        issuer,
        external_id="SEGEZHA-CBONDS-01",
        placement_date=end_day,
        maturity_date=maturity_day,
        coupon_rate=Decimal("22"),
        issuer_name="ПАО «Сегежа Групп»",
        is_demo=False,
        status="open",
    )
    issue.ois_name = "ЦФА Хаб"
    termoland = await factory.issuer(
        db_session,
        inn="9719007379",
        name='ООО "УК "ТЕРМОЛЭНД"',
        short_name="",
    )
    await db_session.flush()

    payload: dict[str, object] = {
        "heading": [],
        "tabs": [],
        "body": [
            _cbonds_item(
                item_id=900001,
                document="Сегежа Групп, 22% 14mar2027, RUB (ЦФА, 7)",
                end_day=end_text,
                maturity_day=maturity_text,
                operator="ЦФА Хаб",
                amount="300 000 000,00",
            ),
            _cbonds_item(
                item_id=900002,
                document="Termoland, 22.5% 20dec2027, RUB (ЦФА, 12)",
                end_day=end_text,
                maturity_day=maturity_text,
                operator="А-Токен",
                amount="50 000 000,00",
            ),
        ],
    }
    fake = _FakeClient(payload)

    report = await sync_upcoming(
        db_session,
        SETTINGS,
        sources=("web:cbonds",),
        now=now,
        client=fake,  # type: ignore[arg-type]
    )
    await db_session.flush()

    assert fake.urls == [CBONDS_CFA_ASSETS_URL]
    assert len(report.sources) == 1
    source = report.sources[0]
    assert source.available is True
    assert source.source_name == "web:cbonds"
    assert source.source_kind.value == "web"
    assert source.posts_checked == 2
    assert source.announcements == 2
    assert source.matched_issuers == 2
    assert source.matched_issues == 1

    async with _api_client(db_session) as client:
        response = await client.get("/api/v1/upcoming")
        web_only = await client.get("/api/v1/upcoming", params={"source_kind": "web"})

    assert response.status_code == 200
    items = response.json()["items"]

    issue_item = next(item for item in items if item["issue_id"] == issue.id)
    assert issue_item["source_kind"] == "ois"
    assert issue_item["stage"] == AnnouncementStage.OPEN_BOOK.value
    links = issue_item["announcement_links"]
    assert len(links) == 1
    assert links[0]["source_kind"] == "web"
    assert links[0]["source_name"] == "web:cbonds"
    assert links[0]["source_url"] == "https://cbonds.ru/dfa/"
    # Подтверждённый анонс не дублируется отдельной строкой ленты.
    assert sum(1 for item in items if item["source_name"] == "web:cbonds") == 1

    announcement_item = next(
        item
        for item in items
        if item["source_kind"] == "web" and item["source_name"] == "web:cbonds"
    )
    assert announcement_item["stage"] == AnnouncementStage.OPEN_BOOK.value
    assert announcement_item["announcement_id"] is not None
    assert "Termoland" in announcement_item["title"]
    # Транслитерация сработала: латинский бренд сматчился с русским эмитентом.
    assert announcement_item["issuer"]["issuer_inn"] == termoland.inn
    assert announcement_item["issuer"]["issuer_name"] == 'ООО "УК "ТЕРМОЛЭНД"'
    assert announcement_item["volume_rub"] is not None

    assert web_only.status_code == 200
    web_items = web_only.json()["items"]
    assert len(web_items) == 1
    assert all(item["source_kind"] == "web" for item in web_items)
