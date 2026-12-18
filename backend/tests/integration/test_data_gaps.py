"""Интеграционный тест среза пробелов данных (нужен PostgreSQL)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from domain.issuer_kind import IssuerKind
from domain.types import ExtractionStatus, MetricsSkipReason
from scripts.data_gaps import collect_data_gaps
from tests.integration.conftest import DbFactory

BANK_INN = "4401116480"
CORP_INN = "1433000147"


async def test_collect_data_gaps_reports_issuers_issues_and_metrics(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    await factory.issuer(
        db_session,
        inn=BANK_INN,
        name="Публичное акционерное общество «Совкомбанк»",
        short_name="ПАО «Совкомбанк»",
    )
    corp = await factory.issuer(db_session, inn=CORP_INN, name="ПАО «АЛРОСА»", short_name="АЛРОСА")
    await factory.financial(db_session, corp, year=2025)
    await factory.rating(db_session, corp, agency="acra", rating="AAA(RU)")

    linked = await factory.issue(db_session, corp, external_id="GAP-1", is_demo=False)
    unlinked = await factory.issue(
        db_session,
        corp,
        external_id="CFARF-77",
        issuer_name="ПАО «Промсвязьбанк»",
        is_demo=False,
        extraction_status=ExtractionStatus.NEEDS_EXTRACTION,
    )
    unlinked.issuer_inn = None
    await db_session.flush()

    await factory.metrics(db_session, linked, gross_xirr=Decimal("18.4200"))
    needy = await factory.metrics(db_session, unlinked)
    needy.metrics_skip_reason = MetricsSkipReason.NEEDS_EXTRACTION
    await db_session.flush()

    report = await collect_data_gaps(db_session, as_of=date(2026, 12, 18))

    assert report.as_of == date(2026, 12, 18)
    assert report.live_issuers == 2
    assert report.issuers_with_financials == 1
    assert report.issuers_with_ratings == 1
    assert [gap.inn for gap in report.issuers_without_financials] == [BANK_INN]
    assert report.issuers_without_financials[0].kind is IssuerKind.BANK
    assert report.issues_total == 2
    assert report.issues_without_inn == 1
    assert report.issues_without_inn_cfarf == 1
    assert report.unlinked_names[0].issuer_name == "ПАО «Промсвязьбанк»"
    assert report.skip_reason_map == {"computed": 1, "needs_extraction": 1}

    ois = report.ois_gaps[0]
    assert (ois.issues, ois.without_inn, ois.needs_extraction, ois.with_metrics) == (2, 1, 1, 1)
