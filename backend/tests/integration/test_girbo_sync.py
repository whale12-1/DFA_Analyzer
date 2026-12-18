"""Интеграционные тесты записи отчётности ГИР БО (нужен PostgreSQL)."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import LocalFileStorage
from core.time import now_utc
from db.models.issue import DfaIssue
from db.models.issuer import Issuer, IssuerFinancial
from db.models.raw import RawDocument
from domain.issuer_kind import IssuerKind
from ingestion.girbo import (
    GIRBO_SOURCE,
    GirboGapReason,
    load_issuer_financials,
    parse_bfo_reports,
    sync_girbo,
    upsert_issuer_financials,
)
from ingestion.http import HttpSettings, MarketHttpClient
from ingestion.raw import SOURCE_GIRBO_BFO, SOURCE_GIRBO_SEARCH
from tests.integration.conftest import DbFactory

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
STG_INN = "9704168849"
STG_OGRN = "1227700632752"
EMPTY_OGRN = "1255000000122"


def _load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class StubGirboClient(MarketHttpClient):
    """HTTP-клиент без сети: отдаёт сохранённые ответы ГИР БО по запросу."""

    def __init__(self) -> None:
        super().__init__(HttpSettings(timeout_seconds=1.0, max_retries=1))
        self._search_stg = json.dumps(_load("girbo_search_stg.json"), ensure_ascii=False)
        self._search_empty = json.dumps(_load("girbo_search_wbi.json"), ensure_ascii=False)
        self._bfo = json.dumps(_load("girbo_bfo_stg.json"), ensure_ascii=False)
        self.requests: list[str] = []

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        self.requests.append(url)
        if "advanced-search/organizations/search" in url:
            query = (params or {}).get("query")
            return self._search_stg if query in (STG_INN, STG_OGRN) else self._search_empty
        if "/bfo/" in url:
            return self._bfo
        msg = f"Неожиданный URL ГИР БО: {url}"
        raise AssertionError(msg)


async def _issuer_financials_count(session: AsyncSession, inn: str) -> int:
    count = await session.scalar(
        select(func.count()).select_from(IssuerFinancial).where(IssuerFinancial.issuer_inn == inn)
    )
    return int(count or 0)


async def test_upsert_issuer_financials_is_idempotent(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    issuer = await factory.issuer(
        db_session, inn=STG_INN, name="ПАО «СмартТехГрупп»", short_name="ПАО «СТГ»"
    )
    reports = parse_bfo_reports(_load("girbo_bfo_stg.json"))
    fetched_at = now_utc()

    for report in reports:
        assert await upsert_issuer_financials(
            db_session, issuer_inn=issuer.inn, financials=report, fetched_at=fetched_at
        )
    assert await _issuer_financials_count(db_session, STG_INN) == 2

    # Повторный upsert не создаёт дублей по (issuer_inn, year).
    for report in reports:
        await upsert_issuer_financials(
            db_session, issuer_inn=issuer.inn, financials=report, fetched_at=fetched_at
        )
    assert await _issuer_financials_count(db_session, STG_INN) == 2

    row = await db_session.scalar(
        select(IssuerFinancial).where(
            IssuerFinancial.issuer_inn == STG_INN, IssuerFinancial.year == 2025
        )
    )
    assert row is not None
    assert row.revenue == Decimal("310000000.00")
    assert row.total_debt == Decimal("0.00")
    assert row.total_assets == Decimal("4173977000.00")
    assert row.source == GIRBO_SOURCE
    assert row.fetched_at is not None


async def _raw_documents_count(session: AsyncSession) -> int:
    count = await session.scalar(select(func.count()).select_from(RawDocument))
    return int(count or 0)


async def test_sync_girbo_links_inn_by_ogrn_and_loads_financials(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    storage = LocalFileStorage(tmp_path)
    issuer = await factory.issuer(
        db_session, inn=STG_INN, name="ПАО «СмартТехГрупп»", short_name="ПАО «СТГ»"
    )
    issue = await factory.issue(db_session, issuer, issuer_name="ВБ Инвест")
    issue.issuer_inn = None
    issue.issuer_ogrn = STG_OGRN  # ОГРН из PDF «Решение о выпуске»
    await db_session.flush()

    client = StubGirboClient()
    try:
        report = await sync_girbo(db_session, storage, client=client, request_pause_seconds=0.0)
        assert report.issuers_linked == 1
        assert report.issuers_with_financials == 1
        assert report.financials_written == 2
        assert report.failures == ()
        assert [item.years for item in report.loaded] == [(2025, 2024)]

        await db_session.refresh(issue)
        linked_inn = await db_session.scalar(
            select(DfaIssue.issuer_inn).where(DfaIssue.id == issue.id)
        )
        assert linked_inn == STG_INN
        assert await _issuer_financials_count(db_session, STG_INN) == 2

        linked_issuer = await db_session.scalar(select(Issuer).where(Issuer.inn == STG_INN))
        assert linked_issuer is not None
        assert linked_issuer.is_demo is False

        sources = set((await db_session.scalars(select(RawDocument.source))).all())
        assert SOURCE_GIRBO_SEARCH in sources
        assert SOURCE_GIRBO_BFO in sources
        raw_after_first_run = await _raw_documents_count(db_session)

        # Повторный прогон идемпотентен: ИНН уже проставлен, снимки Raw не дублируются.
        repeat = await sync_girbo(db_session, storage, client=client, request_pause_seconds=0.0)
        assert repeat.issuers_linked == 0
        assert repeat.financials_written == 2
        assert await _issuer_financials_count(db_session, STG_INN) == 2
        assert await _raw_documents_count(db_session) == raw_after_first_run
    finally:
        await client.aclose()


async def test_sync_girbo_isolates_failures_per_issuer(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Ошибка источника по одному эмитенту не валит прогон по остальным."""
    storage = LocalFileStorage(tmp_path)
    await factory.issuer(db_session, inn=STG_INN, name="ПАО «СмартТехГрупп»")
    other = await factory.issuer(db_session, inn="7702045051", name="ПАО «МТС-Банк»")
    other.is_demo = False
    await db_session.flush()

    class BrokenBfoClient(StubGirboClient):
        async def get_text(
            self,
            url: str,
            *,
            params: dict[str, str] | None = None,
            headers: dict[str, str] | None = None,
        ) -> str:
            if "/bfo/" in url:
                return "не json"
            return await super().get_text(url, params=params, headers=headers)

    client = BrokenBfoClient()
    try:
        report = await sync_girbo(db_session, storage, client=client, request_pause_seconds=0.0)
    finally:
        await client.aclose()

    assert report.issuers_checked == 2
    assert report.issuers_with_financials == 0
    # СТГ нашлась в поиске, но битый ответ БФО стал ошибкой только по ней;
    # отсутствие организации по ИНН МТС-Банка (в заглушке) — не ошибка, а «нет данных».
    assert len(report.failures) == 1
    assert "9704168849" in report.failures[0]
    assert await _issuer_financials_count(db_session, STG_INN) == 0


async def test_load_issuer_financials_prioritizes_issuers_without_financials(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """``limit`` добирает пробелы: первым берётся эмитент без БФО, а не первый по ИНН."""
    storage = LocalFileStorage(tmp_path)
    # ИНН банка «меньше» по алфавиту, но отчётность у него уже есть.
    bank = await factory.issuer(db_session, inn="7702045051", name="ПАО «МТС-Банк»")
    await factory.financial(db_session, bank, year=2025)
    # У СТГ отчётности нет — при limit=1 обрабатываться должен именно он.
    await factory.issuer(db_session, inn=STG_INN, name="ПАО «СмартТехГрупп»")
    await db_session.flush()

    client = StubGirboClient()
    try:
        result = await load_issuer_financials(
            db_session,
            storage,
            client=client,
            limit=1,
            request_pause_seconds=0.0,
        )
    finally:
        await client.aclose()

    assert result.issuers_checked == 1
    assert [item.inn for item in result.loaded] == [STG_INN]
    assert result.failures == ()
    assert result.gaps == ()


async def test_girbo_gaps_separate_bank_from_not_found(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Банк (не сдаёт БФО в ГИР БО) и «просто не найдено» — разные причины."""
    storage = LocalFileStorage(tmp_path)
    await factory.issuer(db_session, inn="7702045051", name="ПАО «МТС-Банк»")
    await factory.issuer(
        db_session,
        inn="7812016906",
        name='"СОВКОМБАНК СТРАХОВАНИЕ" (АО)',
        short_name="Совкомбанк Страхование",
    )
    await db_session.flush()

    client = StubGirboClient()
    try:
        result = await load_issuer_financials(
            db_session, storage, client=client, request_pause_seconds=0.0
        )
    finally:
        await client.aclose()

    assert result.issuers_checked == 2
    assert result.failures == ()
    assert result.loaded == ()
    assert {gap.inn: gap.reason for gap in result.gaps} == {
        "7702045051": GirboGapReason.NOT_DISCLOSED_BY_KIND,
        "7812016906": GirboGapReason.NOT_IN_GIRBO,
    }
    assert {gap.inn: gap.kind for gap in result.gaps} == {
        "7702045051": IssuerKind.BANK,
        "7812016906": IssuerKind.CORPORATE,
    }


async def test_sync_girbo_links_issues_by_issuer_name(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Выпуск без ОГРН и ИНН связывается с живым эмитентом по наименованию."""
    storage = LocalFileStorage(tmp_path)
    issuer = await factory.issuer(
        db_session, inn=STG_INN, name='ПАО "СмартТехГрупп"', short_name="ПАО «СТГ»"
    )
    issue = await factory.issue(
        db_session, issuer, external_id="CFARF-1", issuer_name="ПАО «СмартТехГрупп»"
    )
    issue.issuer_inn = None
    issue.issuer_ogrn = None
    await db_session.flush()

    client = StubGirboClient()
    try:
        report = await sync_girbo(db_session, storage, client=client, request_pause_seconds=0.0)
    finally:
        await client.aclose()

    assert report.issuers_linked == 0  # ОГРН у выпуска нет
    assert report.issues_linked_by_name == 1
    assert report.financials_written == 2
    linked_inn = await db_session.scalar(select(DfaIssue.issuer_inn).where(DfaIssue.id == issue.id))
    assert linked_inn == STG_INN
