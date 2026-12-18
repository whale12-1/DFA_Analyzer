"""Классификация типа эмитента: bank / spv / leasing / corporate (Блок Б).

Проверяются правила по названию, справочник ИНН, приоритет явного
переопределения и защита от ложных срабатываний (дочерние структуры банка —
не банк, финансовая корпорация — не SPV).
"""

from __future__ import annotations

import pytest

from domain.issuer_kind import (
    BANK_INNS,
    LEASING_INNS,
    SPV_INNS,
    IssuerKind,
    classify_issuer,
    issuer_kind,
    parse_issuer_kind,
)


def test_bank_is_recognised_by_name_and_inn() -> None:
    assert issuer_kind(name="Публичное акционерное общество «МТС-Банк»") is IssuerKind.BANK
    assert issuer_kind(inn="7702070139", name="БАНК ВТБ (ПАО)") is IssuerKind.BANK
    assert issuer_kind(inn="7702070139", name="Неизвестное название") is IssuerKind.BANK
    assert issuer_kind(name="ПАО «Совкомбанк»") is IssuerKind.BANK
    assert issuer_kind(name='АО "СБЕРБАНК КИБ"') is IssuerKind.BANK
    assert issuer_kind(name='АО КБ "ХЛЫНОВ"') is IssuerKind.BANK
    assert issuer_kind(name='ПАО "ТРАНСКАПИТАЛБАНК"') is IssuerKind.BANK
    assert issuer_kind(name="АО «Фондсервисбанк»") is IssuerKind.BANK
    assert issuer_kind(inn="4346013603", name="Неизвестное название") is IssuerKind.BANK
    assert issuer_kind(inn="7709129705", name="Неизвестное название") is IssuerKind.BANK
    assert issuer_kind(inn="7710048970", name="Неизвестное название") is IssuerKind.BANK
    assert "7710048970" in BANK_INNS
    assert "4346013603" in BANK_INNS
    assert "7709129705" in BANK_INNS


def test_leasing_is_recognised_by_name_and_inn() -> None:
    assert issuer_kind(name='ООО "ИНТЕРЛИЗИНГ"') is IssuerKind.LEASING
    assert issuer_kind(name='ООО "Балтийский лизинг"') is IssuerKind.LEASING
    assert issuer_kind(name="ООО «СОЮЗ ЛИЗИНГ»") is IssuerKind.LEASING
    assert issuer_kind(inn="7802131219", name="Неизвестное название") is IssuerKind.LEASING
    assert "7802131219" in LEASING_INNS


def test_spv_is_recognised_by_name_and_inn() -> None:
    assert issuer_kind(name='Общество с ограниченной ответственностью "ГПБ Финанс"') is (
        IssuerKind.SPV
    )
    assert issuer_kind(name='Акционерное общество "Эталон-Финанс"') is IssuerKind.SPV
    assert issuer_kind(name='ООО "ОЗОН КАПИТАЛ"') is IssuerKind.SPV
    assert issuer_kind(inn="9706046074", name="Неизвестное название") is IssuerKind.SPV
    assert "9706046074" in SPV_INNS


def test_corporate_is_default_and_excludes_false_positives() -> None:
    assert issuer_kind(name="ООО «ТАЛЬВЕН»") is IssuerKind.CORPORATE
    assert issuer_kind(name="ООО «Технопром»") is IssuerKind.CORPORATE
    # Финансовая корпорация / холдинг — не SPV.
    assert (
        issuer_kind(name='Публичное акционерное общество "Акционерная финансовая корпорация"')
        is IssuerKind.CORPORATE
    )
    # Дочерние структуры банка (страхование, товарный бизнес, факторинг, ИТ-дочка) — не банк.
    assert issuer_kind(name="ООО «Совкомбанк Товарный»") is IssuerKind.CORPORATE
    assert issuer_kind(name="ООО «ВТБ Факторинг»") is IssuerKind.CORPORATE
    assert issuer_kind(inn="7703807111", name="ООО ВТБ ЦИФРОВЫЕ ПРОДУКТЫ") is IssuerKind.CORPORATE
    assert issuer_kind(name="«СОВКОМБАНК СТРАХОВАНИЕ» (АО)") is IssuerKind.CORPORATE
    assert issuer_kind(name="ООО «ВТБ Капитал Трейдинг»") is IssuerKind.SPV
    # Некоммерческий фонд с ОПФ «НКО» — не кредитная организация.
    assert (
        issuer_kind(name='НКО "ФОНД СОДЕЙСТВИЯ РАЗВИТИЮ ГОРОДА ГРОЗНОГО"') is IssuerKind.CORPORATE
    )
    # Конструкторское бюро внутри кавычек — не коммерческий банк.
    assert issuer_kind(name='АО "КБ Приборостроения"') is IssuerKind.CORPORATE
    # Написание «бэнк» через «э» — не признак банка.
    assert issuer_kind(name="АО «МЕДБЭНК»") is IssuerKind.CORPORATE


def test_explicit_override_beats_name_and_inn() -> None:
    classification = classify_issuer(
        inn="9706046074", name="ООО «ГПБ Финанс»", override=IssuerKind.CORPORATE
    )
    assert classification.kind is IssuerKind.CORPORATE
    assert "явно" in classification.reason

    assert issuer_kind(inn="7710048970", name="БАНК ВТБ (ПАО)", override="leasing") is (
        IssuerKind.LEASING
    )


def test_empty_override_means_auto_detection() -> None:
    assert parse_issuer_kind(None) is None
    assert parse_issuer_kind("  ") is None
    assert issuer_kind(name="БАНК ВТБ (ПАО)", override="") is IssuerKind.BANK


def test_unknown_override_is_domain_error() -> None:
    with pytest.raises(ValueError, match="issuer_kind"):
        parse_issuer_kind("ипотечная_организация")


def test_classification_reason_is_human_readable() -> None:
    classification = classify_issuer(inn="7802131219", name='ООО "ИНТЕРЛИЗИНГ"')
    assert classification.kind is IssuerKind.LEASING
    assert "справочник" in classification.reason
    assert classify_issuer(name="ООО «Простое»").reason
