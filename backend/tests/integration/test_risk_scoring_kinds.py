"""Интеграция Блок Б: тип эмитента и пробелы данных в пересчёте рисков (отдельная БД).

Проверяется связка «БД → домен → материализация»: SPV («ГПБ Финанс») и
лизинговая компания не получают ``high`` за промышленные пороги, банк с
первоклассным рейтингом не становится ``high`` из-за рыночного спреда, а
сервис скринера различает пробелы данных (``missing_inn``, ``missing_metrics``,
``data_insufficient``, ``unknown``) и реальный риск.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import DfaIssue, Issuer
from domain.types import RiskLevel
from services.issues import IssueRow, issue_data_gaps, risk_data_status
from services.risks import recompute_risks
from tests.integration.conftest import DbFactory

AS_OF = date(2026, 12, 10)


async def _reload(session: AsyncSession, inn: str) -> Issuer:
    """Перечитать эмитента из БД, минуя состояние объектов в identity map."""
    statement = select(Issuer).where(Issuer.inn == inn).execution_options(populate_existing=True)
    issuer = await session.scalar(statement)
    assert issuer is not None
    return issuer


def _codes(issuer: Issuer) -> dict[str, dict[str, object]]:
    """Факторы риска эмитента по коду (JSONB ``risk_reasons``)."""
    return {str(item["code"]): item for item in issuer.risk_reasons}


async def _back_to_back_issues(session: AsyncSession, factory: DbFactory, issuer: Issuer) -> None:
    """Серия: рефинансирование встык + рост ставки 13% → 16%."""
    for external_id, placement, maturity, rate in (
        ("SPV-OLD", date(2025, 1, 15), date(2026, 1, 15), Decimal("13")),
        ("SPV-NEW", date(2026, 1, 20), date(2027, 1, 20), Decimal("16")),
        ("SPV-NEW-2", date(2026, 5, 20), date(2027, 5, 20), Decimal("16")),
        ("SPV-NEW-3", date(2026, 9, 20), date(2027, 9, 20), Decimal("16")),
    ):
        issue = await factory.issue(
            session,
            issuer,
            external_id=external_id,
            placement_date=placement,
            maturity_date=maturity,
            coupon_rate=rate,
        )
        issue.issue_volume = Decimal("30000000")
        issue.is_demo = False
    await session.flush()


async def test_recompute_spv_is_not_high(db_session: AsyncSession, factory: DbFactory) -> None:
    """«ГПБ Финанс»: символический капитал и сотни выпусков — не дефолт."""
    issuer = await factory.issuer(
        db_session,
        inn="9706046074",
        name='Общество с ограниченной ответственностью "ГПБ Финанс"',
        short_name='ООО "ГПБ Финанс"',
        credit_rating=None,
        risk_level=RiskLevel.HIGH,
    )
    await factory.financial(
        db_session,
        issuer,
        year=2025,
        revenue=Decimal("3966872000"),
        net_profit=Decimal("160377000"),
        total_debt=Decimal("90845104000"),
        short_term_debt=Decimal("845104000"),
        equity=Decimal("270677000"),
        cash=Decimal("27760000"),
        receivables=Decimal("234479000"),
    )
    await factory.financial(
        db_session,
        issuer,
        year=2024,
        revenue=Decimal("535661000"),
        net_profit=Decimal("20600000"),
        total_debt=Decimal("10503562000"),
        short_term_debt=Decimal("503562000"),
        equity=Decimal("120600000"),
        cash=Decimal("1148853000"),
        receivables=Decimal("30030000"),
    )
    await _back_to_back_issues(db_session, factory, issuer)

    await recompute_risks(db_session, as_of=AS_OF)
    reloaded = await _reload(db_session, issuer.inn)
    codes = _codes(reloaded)

    assert reloaded.risk_level is not RiskLevel.HIGH
    assert "leverage_critical" not in codes
    assert "debt_to_revenue_critical" not in codes
    assert "receivables_high" not in codes
    assert codes["issuer_kind"]["params"]["kind"] == "spv"  # type: ignore[index]
    assert codes["serial_borrowing"]["severity"] == "info"


async def test_recompute_leasing_is_not_high_on_factory_thresholds(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """«ИНТЕРЛИЗИНГ» (A): долг/капитал 4.3 и дебиторка 2.4× выручки — норма лизинга."""
    issuer = await factory.issuer(
        db_session,
        inn="7802131219",
        name='ООО "ИНТЕРЛИЗИНГ"',
        short_name='ООО "ИНТЕРЛИЗИНГ"',
        credit_rating=None,
        risk_level=RiskLevel.HIGH,
    )
    await factory.rating(db_session, issuer, agency="acra", rating="A(RU)", outlook="Стабильный")
    await factory.financial(
        db_session,
        issuer,
        year=2025,
        revenue=Decimal("13298365000"),
        net_profit=Decimal("2054964000"),
        total_debt=Decimal("62039148000"),
        short_term_debt=Decimal("31724431000"),
        equity=Decimal("14540434000"),
        cash=Decimal("2303549000"),
        interest_expense=Decimal("0"),
        profit_before_tax=Decimal("2078471000"),
        receivables=Decimal("31495400000"),
    )
    await factory.financial(
        db_session,
        issuer,
        year=2024,
        revenue=Decimal("8726247000"),
        net_profit=Decimal("3462416000"),
        total_debt=Decimal("46525602000"),
        short_term_debt=Decimal("19646123000"),
        equity=Decimal("8645555000"),
        cash=Decimal("1928972000"),
        receivables=Decimal("22724187000"),
    )
    for index, month in enumerate((1, 5, 9), start=1):
        await factory.issue(
            db_session,
            issuer,
            external_id=f"LEASE-{index}",
            placement_date=date(2026, month, 15),
            maturity_date=date(2027, month, 15),
            is_demo=False,
        )

    await recompute_risks(db_session, as_of=AS_OF)
    reloaded = await _reload(db_session, issuer.inn)
    codes = _codes(reloaded)

    assert reloaded.risk_level is not RiskLevel.HIGH
    assert "leverage_critical" not in codes
    assert "debt_to_revenue_critical" not in codes
    assert "receivables_high" not in codes
    assert codes["issuer_kind"]["params"]["kind"] == "leasing"  # type: ignore[index]


async def test_recompute_bank_with_prime_rating_is_low(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """«Сбербанк КИБ» (ruAAA): рыночный спред — info, БФО в ГИР БО не штраф."""
    issuer = await factory.issuer(
        db_session,
        inn="7710048970",
        name='АО "СБЕРБАНК КИБ"',
        short_name="АО Сбербанк КИБ",
        credit_rating=None,
        risk_level=RiskLevel.HIGH,
    )
    issuer.moex_bond_gspread_bps = Decimal("1200.00")
    issuer.moex_bond_count = 3
    await factory.rating(db_session, issuer, agency="raexpert", rating="ruAAA")
    for index, month in enumerate((1, 5, 9), start=1):
        await factory.issue(
            db_session,
            issuer,
            external_id=f"KIB-{index}",
            placement_date=date(2026, month, 15),
            maturity_date=date(2027, month, 15),
            is_demo=False,
        )
    await db_session.flush()

    await recompute_risks(db_session, as_of=AS_OF)
    reloaded = await _reload(db_session, issuer.inn)
    codes = _codes(reloaded)

    assert reloaded.risk_level is RiskLevel.LOW
    assert codes["issuer_kind"]["params"]["kind"] == "bank"  # type: ignore[index]
    assert codes["financials_not_disclosed_bank"]["severity"] == "info"
    assert codes["market_gspread_stress"]["severity"] == "info"


async def test_issue_data_status_distinguishes_gaps_from_real_risk(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Скринер видит missing_metrics / unknown / data_insufficient / assessed."""
    rated = await factory.issuer(
        db_session,
        inn="7701234001",
        name="ООО «Оценённый»",
        short_name="Оценённый",
        credit_rating=None,
    )
    await factory.financial(db_session, rated, revenue=Decimal("2000000000"))
    await factory.rating(db_session, rated, agency="acra", rating="AA(RU)")
    assessed_issue = await factory.issue(db_session, rated, external_id="ASSESSED-1", is_demo=False)
    empty = await factory.issuer(
        db_session,
        inn="7701234002",
        name="ООО «Без отчётности»",
        short_name="Без отчётности",
        credit_rating=None,
    )
    empty_issue = await factory.issue(db_session, empty, external_id="EMPTY-1", is_demo=False)

    await recompute_risks(db_session, as_of=AS_OF)
    loaded_assessed = await db_session.scalar(
        select(DfaIssue)
        .where(DfaIssue.id == assessed_issue.id)
        .execution_options(populate_existing=True)
    )
    loaded_empty = await db_session.scalar(
        select(DfaIssue)
        .where(DfaIssue.id == empty_issue.id)
        .execution_options(populate_existing=True)
    )
    assert loaded_assessed is not None and loaded_empty is not None

    # Без метрик — missing_metrics (и это важнее статуса эмитента).
    without_metrics = IssueRow(issue=loaded_assessed, metrics=None)
    assert without_metrics.risk_data_status == "missing_metrics"
    assert "missing_metrics" in without_metrics.data_gaps

    metrics = await factory.metrics(db_session, assessed_issue, gross_xirr=Decimal("18.5"))
    loaded_assessed = await db_session.scalar(
        select(DfaIssue)
        .where(DfaIssue.id == assessed_issue.id)
        .execution_options(populate_existing=True)
    )
    assert loaded_assessed is not None
    assessed_row = IssueRow(issue=loaded_assessed, metrics=metrics)
    assert assessed_row.risk_data_status == "assessed"
    assert assessed_row.data_gaps == ()

    # Эмитент есть, но нет ни отчётности, ни рейтинга — только пробелы данных.
    empty_metrics = await factory.metrics(db_session, empty_issue, gross_xirr=Decimal("17.0"))
    loaded_empty = await db_session.scalar(
        select(DfaIssue)
        .where(DfaIssue.id == empty_issue.id)
        .execution_options(populate_existing=True)
    )
    assert loaded_empty is not None
    empty_row = IssueRow(issue=loaded_empty, metrics=empty_metrics)
    assert empty_row.risk_data_status == "data_insufficient"
    assert "data_insufficient" in empty_row.data_gaps

    # Нет связанного эмитента по ИНН — unknown; без ИНН — missing_inn.
    assert issue_data_gaps(loaded_empty, empty_metrics, None) == ("unknown",)
    no_inn = DfaIssue(
        ois_name="Атомайз",
        external_id="NO-INN",
        issuer_inn=None,
        issuer_name="Без ИНН",
        title="Выпуск без ИНН",
    )
    assert "missing_inn" in issue_data_gaps(no_inn, None, None)
    assert risk_data_status(no_inn, None, None) == "missing_inn"
