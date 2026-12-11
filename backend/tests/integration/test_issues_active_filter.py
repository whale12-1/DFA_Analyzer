"""Интеграционные тесты фильтра `only_active` (погашенные выпуски в скринере)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from core.time import moscow_today
from services.issues import IssueFilters, IssueQuery, fetch_issues
from tests.integration.conftest import DbFactory


async def _seed(session: AsyncSession, factory: DbFactory) -> None:
    """Действующий, погашенный и выпуск без даты погашения."""
    issuer = await factory.issuer(session)
    today = moscow_today()
    await factory.issue(
        session,
        issuer,
        external_id="ACTIVE-1",
        maturity_date=today + timedelta(days=30),
    )
    await factory.issue(
        session,
        issuer,
        external_id="MATURED-1",
        maturity_date=today - timedelta(days=1),
    )
    unknown = await factory.issue(session, issuer, external_id="NO-DATE-1")
    unknown.maturity_date = None
    await session.flush()


async def test_only_active_is_default_and_hides_matured(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """По умолчанию скринер отдаёт только действующие выпуски."""
    await _seed(db_session, factory)

    rows, total = await fetch_issues(db_session, IssueQuery(limit=10, offset=0))

    assert total == 2
    assert sorted(row.issue.external_id for row in rows) == ["ACTIVE-1", "NO-DATE-1"]


async def test_only_active_false_returns_matured(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """`only_active=false` возвращает погашенные выпуски вместе с действующими."""
    await _seed(db_session, factory)

    rows, total = await fetch_issues(
        db_session,
        IssueQuery(filters=IssueFilters(only_active=False), limit=10, offset=0),
    )

    assert total == 3
    assert {row.issue.external_id for row in rows} == {"ACTIVE-1", "MATURED-1", "NO-DATE-1"}
    assert next(row for row in rows if row.issue.external_id == "MATURED-1").issue.maturity_date
