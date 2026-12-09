"""Интеграционные тесты фильтра `data_scope` и статуса полноты данных."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from domain.types import ExtractionStatus
from services.issues import IssueFilters, IssueQuery, fetch_issues
from tests.integration.conftest import DbFactory


async def test_data_scope_separates_live_and_demo(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    issuer = await factory.issuer(db_session)
    await factory.issue(db_session, issuer, external_id="DEMO-1", is_demo=True)
    live = await factory.issue(db_session, issuer, external_id="LIVE-1", is_demo=False)
    live.extraction_status = ExtractionStatus.NEEDS_EXTRACTION
    await db_session.flush()

    all_rows, total_all = await fetch_issues(
        db_session, IssueQuery(filters=IssueFilters(data_scope="all"), limit=10, offset=0)
    )
    live_rows, total_live = await fetch_issues(
        db_session, IssueQuery(filters=IssueFilters(data_scope="live"), limit=10, offset=0)
    )
    demo_rows, total_demo = await fetch_issues(
        db_session, IssueQuery(filters=IssueFilters(data_scope="demo"), limit=10, offset=0)
    )
    needs_rows, total_needs = await fetch_issues(
        db_session,
        IssueQuery(
            filters=IssueFilters(extraction_status=ExtractionStatus.NEEDS_EXTRACTION),
            limit=10,
            offset=0,
        ),
    )

    assert total_all == 2
    assert [row.issue.external_id for row in all_rows] == ["DEMO-1", "LIVE-1"]
    assert total_live == 1
    assert live_rows[0].issue.external_id == "LIVE-1"
    assert total_demo == 1
    assert demo_rows[0].issue.external_id == "DEMO-1"
    assert total_needs == 1
    assert needs_rows[0].issue.external_id == "LIVE-1"


async def test_issue_without_issuer_is_returned(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Выпуск ОИС без сопоставленного ИНН остаётся в выборке (внешнее соединение)."""
    issuer = await factory.issuer(db_session)
    linked = await factory.issue(db_session, issuer, external_id="LINKED-1")
    orphan = await factory.issue(db_session, issuer, external_id="ORPHAN-1")
    orphan.issuer_inn = None
    orphan.issuer_name = "Эмитент без ИНН"
    await db_session.flush()

    rows, total = await fetch_issues(
        db_session,
        IssueQuery(filters=IssueFilters(search="без ИНН"), limit=10, offset=0),
    )

    assert total == 1
    assert rows[0].issue.id == orphan.id
    assert rows[0].issue.issuer is None
    assert linked.id != orphan.id
