"""Интеграционные тесты привязки выпусков к эмитентам по наименованию."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from ingestion.issuer_linking import clean_polluted_issuer_names, link_issues_by_name
from tests.integration.conftest import DbFactory

INTERLEASING_INN = "7802131219"


async def test_link_issues_by_name_links_only_unambiguous_live_issuers(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    issuer = await factory.issuer(
        db_session,
        inn=INTERLEASING_INN,
        name='Общество с ограниченной ответственностью "Интерлизинг"',
        short_name="Интерлизинг",
    )
    demo = await factory.issuer(
        db_session, inn="8401005730", name='ООО "РОМАШКА И ЛЮТИК"', short_name="Ромашка"
    )
    demo.is_demo = True

    matched_issue = await factory.issue(
        db_session,
        issuer,
        external_id="LINK-1",
        issuer_name="Общество с ограниченной ответственностью «ИНТЕРЛИЗИНГ»",
    )
    demo_issue = await factory.issue(
        db_session, demo, external_id="LINK-2", issuer_name='ООО "РОМАШКА И ЛЮТИК"'
    )
    unknown_issue = await factory.issue(
        db_session, issuer, external_id="LINK-3", issuer_name='ООО "НЕИЗВЕСТНАЯ КОМПАНИЯ"'
    )
    for issue in (matched_issue, demo_issue, unknown_issue):
        issue.issuer_inn = None
    await db_session.flush()

    report = await link_issues_by_name(db_session)
    assert report.names_linked == 1
    assert report.issues_linked == 1
    assert report.unmatched == 2  # демо-эмитент не кандидат + неизвестное имя
    assert report.ambiguous == ()

    await db_session.refresh(matched_issue)
    await db_session.refresh(demo_issue)
    await db_session.refresh(unknown_issue)
    assert matched_issue.issuer_inn == INTERLEASING_INN
    assert demo_issue.issuer_inn is None
    assert unknown_issue.issuer_inn is None

    # Повторный прогон идемпотентен: связывать больше нечего.
    repeat = await link_issues_by_name(db_session)
    assert repeat.names_linked == 0
    assert repeat.issues_linked == 0


async def test_link_issues_by_name_skips_ambiguous_names(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    first = await factory.issuer(
        db_session,
        inn="7714835008",
        name='ООО "ГЛОБАЛ ФАКТОРИНГ НЕТВОРК РУС"',
        short_name="Глобал Факторинг",
    )
    await factory.issuer(
        db_session,
        inn="7708683999",
        name='ООО "ГЛОБАЛ ФАКТОРИНГ НЕТВОРК РУС"',
        short_name="Глобал Факторинг",
    )
    issue = await factory.issue(
        db_session,
        first,
        external_id="AMB-1",
        issuer_name='ООО "ГЛОБАЛ ФАКТОРИНГ НЕТВОРК РУС"',
    )
    issue.issuer_inn = None
    await db_session.flush()

    report = await link_issues_by_name(db_session)
    assert report.names_linked == 0
    assert report.issues_linked == 0
    assert report.ambiguous == ('ООО "ГЛОБАЛ ФАКТОРИНГ НЕТВОРК РУС"',)

    await db_session.refresh(issue)
    assert issue.issuer_inn is None


async def test_clean_polluted_issuer_names_is_idempotent_and_preserves_valid_numbers(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    alfa = await factory.issuer(
        db_session,
        inn="7728168971",
        name='АКЦИОНЕРНОЕ ОБЩЕСТВО "АЛЬФА-БАНК"',
        short_name='АО "АЛЬФА-БАНК" №353',
    )
    carbon = await factory.issuer(
        db_session,
        inn="9703075944",
        name="Общество с ограниченной ответственностью «Карбон Зиро»",
        short_name=(
            "ООО «Карбон Зиро» Дата государственной регистрации 02.03.2022 "
            "Наименование регистрирующего органа МИФНС № 46"
        ),
    )
    clinic = await factory.issuer(
        db_session,
        inn="7713426475",
        name='ООО "ДИСТАНЦИОННАЯ МНОГОПРОФИЛЬНАЯ КЛИНИКА № 1", ООО "ДМК № 1"',
        short_name='ООО "ДМК № 1"',
    )
    await db_session.flush()

    updated = await clean_polluted_issuer_names(db_session)
    assert updated == 2
    await db_session.refresh(alfa)
    await db_session.refresh(carbon)
    await db_session.refresh(clinic)
    assert alfa.short_name == 'АО "АЛЬФА-БАНК"'
    assert carbon.short_name == "ООО «Карбон Зиро»"
    assert clinic.short_name == 'ООО "ДМК № 1"'

    assert await clean_polluted_issuer_names(db_session) == 0
