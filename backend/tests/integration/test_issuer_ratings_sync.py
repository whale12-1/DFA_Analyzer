"""Интеграционные тесты записи кредитных рейтингов (нужен PostgreSQL)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.storage import LocalFileStorage
from core.time import now_utc
from db.models.rating import IssuerRating
from db.models.raw import RawDocument
from db.models.sync import SyncRun
from domain.types import MarketSource, SyncStatus
from ingestion.http import HttpSettings, MarketHttpClient, MarketHttpError
from ingestion.ratings import acra, raexpert
from ingestion.ratings.base import (
    SOURCE_RATINGS_ACRA,
    SOURCE_RATINGS_RAEXPERT,
    RatingRecord,
    upsert_issuer_rating,
)
from ingestion.ratings.sync import sync_acra, sync_raexpert
from scripts.sync_ratings import run_agency_step
from tests.integration.conftest import DbFactory

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
VTB_INN = "7702070139"
SOVCOM_INN = "4401116480"


def _fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _fixture_json(name: str) -> Any:
    return json.loads(_fixture_text(name))


class StubAcraClient(MarketHttpClient):
    """HTTP-клиент без сети: страница реестра с токеном + фикстура ответа поиска."""

    def __init__(self, response_text: str | None = None) -> None:
        super().__init__(HttpSettings(timeout_seconds=1.0, max_retries=1))
        self._response = response_text or json.dumps(
            _fixture_json("acra_rate_person_vtb.json"), ensure_ascii=False
        )
        self.requests: list[str] = []

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        self.requests.append(url)
        if url != acra.ACRA_REGISTRY_URL:
            msg = f"Неожиданный URL АКРА: {url}"
            raise AssertionError(msg)
        return '<html><head><meta name="api-token" content="test-token"></head></html>'

    async def post_text(
        self,
        url: str,
        *,
        content: str,
        headers: dict[str, str] | None = None,
    ) -> str:
        self.requests.append(url)
        if url != acra.ACRA_SEARCH_URL:
            msg = f"Неожиданный URL АКРА: {url}"
            raise AssertionError(msg)
        return self._response


class StubRaexClient(MarketHttpClient):
    """HTTP-клиент без сети: страница поиска компаний и карточка компании."""

    def __init__(self, card_html: str | None = None) -> None:
        super().__init__(HttpSettings(timeout_seconds=1.0, max_retries=1))
        self._search = _fixture_text("raex_companies_search_sovcom.html")
        self._card = card_html or _fixture_text("raex_company_card_sovcom.html")
        self.requests: list[str] = []

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        self.requests.append(url)
        if url == raexpert.RAEX_COMPANIES_URL:
            return self._search
        if "/database/companies/" in url:
            return self._card
        msg = f"Неожиданный URL Эксперт РА: {url}"
        raise AssertionError(msg)

    async def post_text(
        self,
        url: str,
        *,
        content: str,
        headers: dict[str, str] | None = None,
    ) -> str:
        self.requests.append(url)
        if url != raexpert.RAEX_COMPANIES_URL:
            msg = f"Неожиданный URL Эксперт РА: {url}"
            raise AssertionError(msg)
        return self._search


async def _ratings_count(session: AsyncSession, inn: str) -> int:
    count = await session.scalar(
        select(func.count()).select_from(IssuerRating).where(IssuerRating.issuer_inn == inn)
    )
    return int(count or 0)


async def _raw_count(session: AsyncSession, source: str) -> int:
    count = await session.scalar(
        select(func.count()).select_from(RawDocument).where(RawDocument.source == source)
    )
    return int(count or 0)


async def test_upsert_issuer_rating_is_idempotent(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    issuer = await factory.issuer(db_session, inn=SOVCOM_INN, name='ПАО "Совкомбанк"')
    record = RatingRecord(
        agency="raexpert",
        rating="ruAA",
        outlook="Стабильный",
        rating_date=date(2026, 6, 19),
        source_url="https://raexpert.ru/database/companies/sovkombank",
    )

    await upsert_issuer_rating(
        db_session, issuer_inn=issuer.inn, record=record, fetched_at=now_utc()
    )
    await upsert_issuer_rating(
        db_session, issuer_inn=issuer.inn, record=record, fetched_at=now_utc()
    )
    assert await _ratings_count(db_session, SOVCOM_INN) == 1

    # Новое рейтинговое действие обновляет ту же строку (upsert по ключу).
    changed = RatingRecord(
        agency="raexpert",
        rating="ruAA-",
        outlook="Негативный",
        rating_date=date(2026, 12, 1),
        is_withdrawn=False,
    )
    await upsert_issuer_rating(
        db_session, issuer_inn=issuer.inn, record=changed, fetched_at=now_utc()
    )
    assert await _ratings_count(db_session, SOVCOM_INN) == 1

    row = await db_session.scalar(select(IssuerRating).where(IssuerRating.issuer_inn == SOVCOM_INN))
    assert row is not None
    assert row.agency == "raexpert"
    assert row.rating == "ruAA-"
    assert row.outlook == "Негативный"
    assert row.rating_date == date(2026, 12, 1)
    assert row.is_withdrawn is False


async def test_sync_acra_writes_rating_and_raw_snapshot(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    await factory.issuer(db_session, inn=VTB_INN, name="БАНК ВТБ (ПАО)", short_name="Банк ВТБ")
    client = StubAcraClient()
    try:
        report = await sync_acra(db_session, storage, client=client, request_pause_seconds=0.0)
        assert report.issuers_checked == 1
        assert report.ratings_stored == 1
        assert report.failures == ()
        assert report.records_processed == 1

        row = await db_session.scalar(
            select(IssuerRating).where(IssuerRating.issuer_inn == VTB_INN)
        )
        assert row is not None
        assert row.agency == "acra"
        assert row.rating == "AAA(RU)"
        assert row.outlook == "Стабильный"
        assert row.rating_date == date(2026, 8, 18)
        assert row.is_withdrawn is False
        assert row.source_url == "https://www.acra-ratings.ru/ratings/issuers/365/"
        assert await _raw_count(db_session, SOURCE_RATINGS_ACRA) == 1

        # Повторный прогон идемпотентен: строка одна, снимок Raw не дублируется.
        repeat = await sync_acra(db_session, storage, client=client, request_pause_seconds=0.0)
        assert repeat.ratings_stored == 1
        assert await _ratings_count(db_session, VTB_INN) == 1
        assert await _raw_count(db_session, SOURCE_RATINGS_ACRA) == 1
    finally:
        await client.aclose()


async def test_sync_acra_isolates_failures_per_issuer(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    await factory.issuer(db_session, inn=VTB_INN, name="БАНК ВТБ (ПАО)")
    client = StubAcraClient(response_text="не json")
    try:
        report = await sync_acra(db_session, storage, client=client, request_pause_seconds=0.0)
    finally:
        await client.aclose()

    assert report.issuers_checked == 1
    assert report.ratings_stored == 0
    assert len(report.failures) == 1
    assert VTB_INN in report.failures[0]
    assert await _ratings_count(db_session, VTB_INN) == 0


async def test_sync_raexpert_accepts_only_matching_inn(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    await factory.issuer(
        db_session, inn=SOVCOM_INN, name='ПАО "Совкомбанк"', short_name="Совкомбанк"
    )
    # Эмитент с похожим названием, но другим ИНН: карточка Совкомбанка ему не подходит.
    await factory.issuer(db_session, inn=VTB_INN, name="БАНК ВТБ (ПАО)", short_name="Совкомбанк")

    client = StubRaexClient()
    try:
        report = await sync_raexpert(db_session, storage, client=client, request_pause_seconds=0.0)
        assert report.issuers_checked == 2
        assert report.ratings_stored == 1
        assert report.issuers_without_rating == 1
        assert report.failures == ()

        row = await db_session.scalar(
            select(IssuerRating).where(IssuerRating.issuer_inn == SOVCOM_INN)
        )
        assert row is not None
        assert row.agency == "raexpert"
        assert row.rating == "ruAA"
        assert row.outlook == "Стабильный"
        assert row.rating_date == date(2026, 6, 19)
        assert row.source_url == "https://raexpert.ru/database/companies/sovkombank"
        assert await _ratings_count(db_session, VTB_INN) == 0
        assert await _raw_count(db_session, SOURCE_RATINGS_RAEXPERT) >= 2

        repeat = await sync_raexpert(db_session, storage, client=client, request_pause_seconds=0.0)
        assert repeat.ratings_stored == 1
        assert await _ratings_count(db_session, SOVCOM_INN) == 1
    finally:
        await client.aclose()

    assert row.fetched_at is not None


async def test_run_agency_step_retries_transient_source_failure(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Временная ошибка источника не роняет шаг: вторая попытка проходит."""
    calls = {"count": 0}

    async def flaky(session: AsyncSession) -> int:
        calls["count"] += 1
        if calls["count"] == 1:
            raise MarketHttpError("GET https://www.acra-ratings.ru/ratings/issuers/: 502")
        return 3

    step = await run_agency_step(
        session_factory,
        source=MarketSource.RATINGS_ACRA,
        action=flaky,
        attempts=2,
        retry_pause_seconds=0.0,
    )

    assert calls["count"] == 2
    assert step.ok is True
    assert step.records_processed == 3

    async with session_factory() as session:
        rows = (
            await session.scalars(
                select(SyncRun)
                .where(SyncRun.source == MarketSource.RATINGS_ACRA.value)
                .order_by(SyncRun.started_at)
            )
        ).all()
    # Честный след: неудачная попытка и успешная — две разные строки журнала.
    assert [row.status for row in rows] == [SyncStatus.FAILED, SyncStatus.SUCCESS]


async def test_run_agency_step_stops_after_attempts_exhausted(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    calls = {"count": 0}

    async def broken(session: AsyncSession) -> int:
        calls["count"] += 1
        raise MarketHttpError("GET https://raexpert.ru/: таймаут")

    step = await run_agency_step(
        session_factory,
        source=MarketSource.RATINGS_RAEXPERT,
        action=broken,
        attempts=2,
        retry_pause_seconds=0.0,
    )

    assert calls["count"] == 2
    assert step.ok is False
    assert "MarketHttpError" in (step.error_message or "")
