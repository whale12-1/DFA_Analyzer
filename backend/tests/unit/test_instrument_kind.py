"""Unit-тесты консервативной классификации типа инструмента ЦФА."""

from __future__ import annotations

from domain.instrument_kind import classify_instrument_kind
from domain.types import InstrumentKind


def test_minetoken_and_hybrid_classified_as_commodity_hybrid() -> None:
    assert (
        classify_instrument_kind(
            external_id="MINETOKEN_69",
            title="Решение о выпуске (MINETOKEN_69)",
        )
        is InstrumentKind.COMMODITY_HYBRID
    )
    assert (
        classify_instrument_kind(
            title="Для «Селигдара» гибридный формат",
            text="Выпуск удостоверяет гибридные цифровые права на поставку золота.",
        )
        is InstrumentKind.COMMODITY_HYBRID
    )


def test_equity_like_and_charity_classified() -> None:
    assert (
        classify_instrument_kind(
            title="Выпуск цифровых акций АО «Пример»",
            text="Настоящее решение регулирует выпуск цифровых акций.",
        )
        is InstrumentKind.EQUITY_LIKE
    )
    assert (
        classify_instrument_kind(
            title='БФ "Линия Жизни" №7 — 2026-02-12',
            issuer_name="Благотворительный фонд «Линия Жизни»",
        )
        is InstrumentKind.CHARITY_OR_NON_DEBT
    )


def test_structured_payoff_classified() -> None:
    text = (
        "Размер дополнительного дохода определяется в зависимости от значения "
        "базового актива (индекса МосБиржи IMOEX) на дату наблюдения."
    )
    assert classify_instrument_kind(title="Структурный выпуск", text=text) is (
        InstrumentKind.STRUCTURED
    )


def test_amortizing_classified_only_when_schedule_missing() -> None:
    text = "Предусмотрено частичное погашение номинальной стоимости по графику."
    assert (
        classify_instrument_kind(
            title="Обычный выпуск",
            text=text,
            note_codes={"missing_schedule"},
        )
        is InstrumentKind.AMORTIZING
    )
    assert (
        classify_instrument_kind(
            title="Обычный выпуск",
            text=text,
            note_codes={"missing_coupon_type"},
        )
        is None
    )


def test_standard_debt_issue_returns_none() -> None:
    text = (
        "Номинальная стоимость одного ЦФА составляет 1 000 рублей. "
        "Ставка процентного дохода фиксированная — 21,5% годовых. "
        "Выплата процентного дохода осуществляется ежемесячно."
    )
    assert (
        classify_instrument_kind(
            external_id="DEBT-01",
            title="ООО «Промышленная компания» — Выпуск №1",
            issuer_name="ООО «Промышленная компания»",
            text=text,
            note_codes={"missing_coupon_type"},
        )
        is None
    )
