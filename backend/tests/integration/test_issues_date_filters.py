"""Интеграционные тесты фильтров по датам и жизненному циклу скринера (этап 4В)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from core.time import moscow_today
from services.issues import IssueFilters, IssueQuery, fetch_issues
from tests.integration.conftest import DbFactory


async def _seed(session: AsyncSession, factory: DbFactory) -> None:
    """Пять выпусков с разными датами размещения/погашения и статусами."""
    issuer = await factory.issuer(session)
    today = moscow_today()
    # Будущее размещение — upcoming по дате начала.
    await factory.issue(
        session,
        issuer,
        external_id="UPCOMING-FUTURE",
        placement_date=today + timedelta(days=30),
        maturity_date=today + timedelta(days=400),
    )
    # Открытое размещение — upcoming по статусу (дата старта уже прошла).
    await factory.issue(
        session,
        issuer,
        external_id="OPEN-NOW",
        placement_date=today - timedelta(days=5),
        maturity_date=today + timedelta(days=365),
        status="open",
    )
    # Действующий выпуск — active.
    await factory.issue(
        session,
        issuer,
        external_id="ACTIVE-REL",
        placement_date=today - timedelta(days=100),
        maturity_date=today + timedelta(days=200),
        status="released",
    )
    # Погашен по дате.
    await factory.issue(
        session,
        issuer,
        external_id="MATURED-DATE",
        placement_date=today - timedelta(days=400),
        maturity_date=today - timedelta(days=10),
    )
    # Погашен по статусу источника (дата погашения ещё в будущем).
    await factory.issue(
        session,
        issuer,
        external_id="BURNED",
        placement_date=today - timedelta(days=400),
        maturity_date=today + timedelta(days=50),
        status="burned",
    )


async def _ids(session: AsyncSession, filters: IssueFilters) -> set[str]:
    """Идентификаторы выпусков, попавших в выдачу по фильтру."""
    rows, total = await fetch_issues(session, IssueQuery(filters=filters, limit=50, offset=0))
    assert total == len(rows)
    return {row.issue.external_id for row in rows}


async def test_lifecycle_upcoming_returns_future_and_open(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    await _seed(db_session, factory)

    ids = await _ids(db_session, IssueFilters(lifecycle="upcoming"))

    assert ids == {"UPCOMING-FUTURE", "OPEN-NOW"}


async def test_lifecycle_active_returns_not_matured(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    await _seed(db_session, factory)

    ids = await _ids(db_session, IssueFilters(lifecycle="active"))

    # Действующие: дата погашения не в прошлом и статус не говорит о погашении.
    assert ids == {"UPCOMING-FUTURE", "OPEN-NOW", "ACTIVE-REL"}


async def test_lifecycle_matured_returns_by_date_or_status(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    await _seed(db_session, factory)

    ids = await _ids(db_session, IssueFilters(lifecycle="matured"))

    assert ids == {"MATURED-DATE", "BURNED"}


async def test_lifecycle_all_returns_everything(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    await _seed(db_session, factory)

    ids = await _ids(db_session, IssueFilters(lifecycle="all"))

    assert ids == {"UPCOMING-FUTURE", "OPEN-NOW", "ACTIVE-REL", "MATURED-DATE", "BURNED"}


async def test_placement_date_range_filters(db_session: AsyncSession, factory: DbFactory) -> None:
    await _seed(db_session, factory)
    today = moscow_today()

    ids = await _ids(
        db_session,
        IssueFilters(
            only_active=False,
            placement_from=today - timedelta(days=6),
            placement_to=today + timedelta(days=1),
        ),
    )

    assert ids == {"OPEN-NOW"}


async def test_maturity_date_range_filters(db_session: AsyncSession, factory: DbFactory) -> None:
    await _seed(db_session, factory)
    today = moscow_today()

    ids = await _ids(
        db_session,
        IssueFilters(
            only_active=False,
            maturity_from=today - timedelta(days=20),
            maturity_to=today + timedelta(days=100),
        ),
    )

    assert ids == {"MATURED-DATE", "BURNED"}


async def test_sort_by_placement_date_puts_freshest_first(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    await _seed(db_session, factory)

    rows, _ = await fetch_issues(
        db_session,
        IssueQuery(
            filters=IssueFilters(only_active=False),
            sort_by="placement_date",
            sort_order="desc",
            limit=50,
            offset=0,
        ),
    )

    assert rows[0].issue.external_id == "UPCOMING-FUTURE"


async def test_sort_by_maturity_date_puts_nearest_first(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    await _seed(db_session, factory)

    rows, _ = await fetch_issues(
        db_session,
        IssueQuery(
            filters=IssueFilters(only_active=False),
            sort_by="maturity_date",
            sort_order="asc",
            limit=50,
            offset=0,
        ),
    )

    assert rows[0].issue.external_id == "MATURED-DATE"
