"""Тесты привязки выпусков к эмитентам по наименованию (чистые функции)."""

from __future__ import annotations

from domain.names import clean_issuer_name
from ingestion.issuer_linking import IssuerRef, find_issuer_ref, issuer_names

VTB = IssuerRef(inn="7702070139", name="БАНК ВТБ (ПАО)", short_name="Банк ВТБ")
MTS = IssuerRef(
    inn="7702045051",
    name='Публичное акционерное общество "МТС-Банк"',
    short_name="МТС Банк",
)


def test_find_issuer_ref_matches_full_and_short_name() -> None:
    found, candidates = find_issuer_ref('ПАО "Банк ВТБ"', [VTB, MTS])
    assert candidates == 1
    assert found is not None
    assert found.inn == "7702070139"

    found, candidates = find_issuer_ref('ПАО "МТС-Банк"', [VTB, MTS])
    assert candidates == 1
    assert found is not None
    assert found.inn == "7702045051"


def test_find_issuer_ref_reports_no_match() -> None:
    found, candidates = find_issuer_ref(
        "Общество с ограниченной ответственностью «Цифровые активы»", [VTB, MTS]
    )
    assert found is None
    assert candidates == 0


def test_find_issuer_ref_is_ambiguous_with_two_candidates() -> None:
    first = IssuerRef(inn="7714835008", name='ООО "ГЛОБАЛ ФАКТОРИНГ НЕТВОРК РУС"', short_name=None)
    second = IssuerRef(inn="7708683999", name='ООО "ГЛОБАЛ ФАКТОРИНГ НЕТВОРК РУС"', short_name=None)
    found, candidates = find_issuer_ref('ООО "ГЛОБАЛ ФАКТОРИНГ НЕТВОРК РУС"', [first, second])
    assert found is None
    assert candidates == 2


def test_issuer_names_skips_blank_and_deduplicates() -> None:
    assert issuer_names(IssuerRef(inn="1", name="ПАО «Газпром»", short_name="  ")) == (
        "ПАО «Газпром»",
    )
    assert issuer_names(IssuerRef(inn="2", name="ПАО «Газпром»", short_name="Газпром")) == (
        "ПАО «Газпром»",
        "Газпром",
    )


def test_clean_issuer_name_strips_cfarf_issue_suffix_and_reg_tail() -> None:
    assert clean_issuer_name('АО "АЛЬФА-БАНК" №353') == 'АО "АЛЬФА-БАНК"'
    assert clean_issuer_name('АО "Банк ДОМ.РФ"№1') == 'АО "Банк ДОМ.РФ"'
    assert clean_issuer_name('ПАО "Банк "Санкт-Петербург"№1') == 'ПАО "Банк "Санкт-Петербург"'
    assert clean_issuer_name('ООО "А СПЭЙС"№1') == 'ООО "А СПЭЙС"'
    assert clean_issuer_name('АО "Дельта-Агро"№ 4') == 'АО "Дельта-Агро"'
    assert (
        clean_issuer_name(
            "ООО «Карбон Зиро» Дата государственной регистрации 02.03.2022 "
            "Наименование регистрирующего органа МИФНС № 46 по г. Москве"
        )
        == "ООО «Карбон Зиро»"
    )
    # Легитимный номер внутри кавычек сохраняется.
    clinic = 'ООО "ДИСТАНЦИОННАЯ МНОГОПРОФИЛЬНАЯ КЛИНИКА № 1", ООО "ДМК № 1"'
    assert clean_issuer_name(clinic) == clinic


def test_find_issuer_ref_matches_cfarf_issue_numbered_names() -> None:
    alfa = IssuerRef(
        inn="7728168971", name='АКЦИОНЕРНОЕ ОБЩЕСТВО "АЛЬФА-БАНК"', short_name='АО "АЛЬФА-БАНК"'
    )
    mts_telecom = IssuerRef(
        inn="7740000076", name='ПАО "Мобильные ТелеСистемы"', short_name='ПАО "МТС"'
    )
    found, candidates = find_issuer_ref('АО "АЛЬФА-БАНК" №353', [VTB, MTS, alfa, mts_telecom])
    assert candidates == 1
    assert found is not None and found.inn == "7728168971"

    found, candidates = find_issuer_ref('ПАО "МТС" №1', [VTB, MTS, alfa, mts_telecom])
    assert candidates == 1
    assert found is not None and found.inn == "7740000076"


def test_clean_and_match_block2_aliases_suffixes_and_homoglyphs() -> None:
    assert clean_issuer_name('АО "Медскан" №7DD8348F') == 'АО "Медскан"'
    assert clean_issuer_name("Акционерное общество «ЮЖМОРРЫБФЛОТ» №YMRF-1-DTPB-072027-00004") == (
        "Акционерное общество «ЮЖМОРРЫБФЛОТ»"
    )
    assert clean_issuer_name('ООО "А7" №2-2') == 'ООО "А7"'
    assert clean_issuer_name('ПАО "ПСБ"№') == 'ПАО "ПСБ"'

    psb = IssuerRef(
        inn="7744000912",
        name='Публичное акционерное общество "Банк ПСБ"',
        short_name='ПАО "БАНК ПСБ"',
    )
    akbars = IssuerRef(inn="1653001805", name='ПАО "АК БАРС" БАНК', short_name="ПАО «АК БАРС» БАНК")
    rosatom = IssuerRef(inn="7706413348", name='ГОСКОРПОРАЦИЯ "РОСАТОМ"', short_name=None)
    termoland = IssuerRef(inn="9719007379", name='ООО "УК "ТЕРМОЛЭНД"', short_name=None)
    zhelezno = IssuerRef(inn="4345298272", name='ООО СПЕЦЗАСТРОЙЩИК "ЖЕЛЕЗНО"', short_name=None)
    ymrf = IssuerRef(inn="2508098600", name='АО "ЮЖМОРРЫБФЛОТ"', short_name=None)
    pool = [VTB, psb, akbars, rosatom, termoland, zhelezno, ymrf]

    for raw, expected in [
        ('ПАО "Промсвязьбанк"', "7744000912"),
        ('ПАО "ПСБ"№28', "7744000912"),
        ('ПАО "ВТБ" №17', "7702070139"),
        ('ПАО "АК БАРС"№1', "1653001805"),
        (
            "Государственная корпорация по атомной энергии «Росатом» №RATM-1-DTPB-012027-00001",
            "7706413348",
        ),
        ('ООО "Управляющая компания «Термолэнд"', "9719007379"),
        ('ООО СЗ "ЖЕЛЕЗНО" №094CAB7C', "4345298272"),
        # Латинская O в ОПФ АO
        ('АO "ЮЖМОРРЫБФЛОТ"№2', "2508098600"),
    ]:
        found, candidates = find_issuer_ref(raw, pool)
        assert candidates == 1, f"{raw!r} -> candidates={candidates}"
        assert found is not None and found.inn == expected


def test_two_letter_acronym_does_not_false_positive_subset() -> None:
    from domain.names import company_names_match

    assert company_names_match('ПК "Даймонд Клаб Москва"', 'ООО "АВТОЗАВОД "ГАЗ"') is False
    assert (
        company_names_match(
            'ООО "ВОЛЬГИНСКИЙ ЗАВОД ЛИТЬЕВЫХ ПЛАСТМАСС"',
            'ООО " ВИНОКОНЬЯЧНЫЙ ЗАВОД " АЛЬЯНС - 1892"',
        )
        is False
    )
