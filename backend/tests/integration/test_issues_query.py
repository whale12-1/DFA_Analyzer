"""Интеграционные тесты серверной сортировки (NULLS LAST) и пагинации скринера."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from domain.types import RiskLevel
from services.issues import IssueFilters, IssueQuery, fetch_issues


async def _seed(session: AsyncSession, factory: Any) -> None:
    low = await factory.issuer(session, inn="8401005730", short_name="Норникель")
    medium = await factory.issuer(
        session, inn="3528000597", short_name="Северсталь", risk_level=RiskLevel.MEDIUM
    )
    high = await factory.issuer(
        session,
        inn="7736050003",
        short_name="Газпром",
        credit_rating=None,
        risk_level=RiskLevel.HIGH,
    )

    first = await factory.issue(session, low, external_id="BEST-01")
    await factory.metrics(
        session, first, net_xirr_13=Decimal("22.7118"), spread_to_ofz_bps=Decimal("742")
    )
    second = await factory.issue(session, medium, external_id="MID-02")
    await factory.metrics(
        session, second, net_xirr_13=Decimal("19.9024"), spread_to_ofz_bps=Decimal("264")
    )
    third = await factory.issue(session, high, external_id="NO-BENCH-03")
    # Без метрик: проверяем, что сортировка по спреду отправляет такие строки в конец.
    _ = third


async def test_sort_by_spread_puts_nulls_last(db_session: AsyncSession, factory: Any) -> None:
    await _seed(db_session, factory)
    await db_session.flush()

    rows, total = await fetch_issues(
        db_session,
        IssueQuery(sort_by="spread_to_ofz_bps", sort_order="desc", limit=10, offset=0),
    )

    assert total == 3
    assert [row.issue.external_id for row in rows] == ["BEST-01", "MID-02", "NO-BENCH-03"]
    assert rows[0].metrics is not None
    assert rows[0].metrics.spread_to_ofz_bps == Decimal("742")
    assert rows[-1].metrics is None


async def test_sort_asc_also_keeps_nulls_last(db_session: AsyncSession, factory: Any) -> None:
    await _seed(db_session, factory)
    await db_session.flush()

    rows, _ = await fetch_issues(
        db_session,
        IssueQuery(sort_by="net_xirr_13", sort_order="asc", limit=10, offset=0),
    )

    assert [row.issue.external_id for row in rows] == ["MID-02", "BEST-01", "NO-BENCH-03"]


async def test_pagination_returns_page_and_total(db_session: AsyncSession, factory: Any) -> None:
    await _seed(db_session, factory)
    await db_session.flush()

    first_page, total = await fetch_issues(
        db_session,
        IssueQuery(sort_by="spread_to_ofz_bps", sort_order="desc", limit=2, offset=0),
    )
    second_page, _ = await fetch_issues(
        db_session,
        IssueQuery(sort_by="spread_to_ofz_bps", sort_order="desc", limit=2, offset=2),
    )

    assert total == 3
    assert [row.issue.external_id for row in first_page] == ["BEST-01", "MID-02"]
    assert [row.issue.external_id for row in second_page] == ["NO-BENCH-03"]


async def test_sort_by_risk_level_uses_semantic_order(
    db_session: AsyncSession, factory: Any
) -> None:
    await _seed(db_session, factory)
    await db_session.flush()

    ascending, _ = await fetch_issues(
        db_session, IssueQuery(sort_by="risk_level", sort_order="asc", limit=10, offset=0)
    )
    descending, _ = await fetch_issues(
        db_session, IssueQuery(sort_by="risk_level", sort_order="desc", limit=10, offset=0)
    )

    assert [row.issue.issuer.short_name for row in ascending] == [
        "Норникель",
        "Северсталь",
        "Газпром",
    ]
    assert [row.issue.issuer.short_name for row in descending] == [
        "Газпром",
        "Северсталь",
        "Норникель",
    ]


async def test_filters_by_risk_level_and_search(db_session: AsyncSession, factory: Any) -> None:
    await _seed(db_session, factory)
    await db_session.flush()

    rows, total = await fetch_issues(
        db_session,
        IssueQuery(filters=IssueFilters(risk_level=RiskLevel.HIGH), limit=10, offset=0),
    )
    assert total == 1
    assert rows[0].issue.external_id == "NO-BENCH-03"

    rows, total = await fetch_issues(
        db_session,
        IssueQuery(filters=IssueFilters(search="северсталь"), limit=10, offset=0),
    )
    assert total == 1
    assert rows[0].issue.external_id == "MID-02"
