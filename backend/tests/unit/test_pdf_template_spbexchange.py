"""Тесты профиля разбора решений о выпуске ОИС «СПБ Биржа».

Фикстуры — урезанные фрагменты **реальных** PDF `ois.spbexchange.ru`
(декабрь 2026): решение о выпуске АО ИК «АКБФ» (фикс 17 %, один расчётный
период) и ООО «УРУС ПЛЮС» (фикс 20 %, таблица из 19 расчётных периодов).
Проверяется то, чего нет в каталоге ОИС: реквизиты эмитента без реквизитов
оператора, ставка, русские даты, график выплат и юридические оговорки.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.extraction import ExtractedIssueTerms, LegalClauseCode, validate_extracted_terms
from domain.types import CouponType, ExtractionStatus
from extraction.deterministic import DeterministicPdfExtractor, detect_template
from extraction.reader import PdfDocument
from extraction.templates.common import parse_ru_date
from extraction.templates.spbexchange import OPERATOR_INN, OPERATOR_OGRN, SpbexchangeProfile
from tests.pdf_helpers import SPBEXCHANGE_AKBF, SPBEXCHANGE_URUS, load_document


def extract(name: str, *, ois_name: str | None = "СПБ Биржа") -> ExtractedIssueTerms:
    """Извлечь условия из фикстуры профилем СПБ Биржи."""
    return DeterministicPdfExtractor().extract(load_document(name), ois_name=ois_name)


def test_detect_template_by_platform_marker() -> None:
    assert detect_template(load_document(SPBEXCHANGE_AKBF)) == "spbexchange_decision"
    assert detect_template(load_document(SPBEXCHANGE_URUS)) == "spbexchange_decision"
    assert load_document(SPBEXCHANGE_AKBF).page_count >= 5


def test_profile_name_is_source_template() -> None:
    assert extract(SPBEXCHANGE_AKBF).source_template == "spbexchange_decision"
    assert SpbexchangeProfile.name == "spbexchange_decision"


def test_issuer_requisites_ignore_operator_requisites() -> None:
    terms = validate_extracted_terms(extract(SPBEXCHANGE_AKBF)).terms

    assert terms.issuer_inn == "7706537061"
    assert terms.issuer_ogrn == "1047796383030"
    assert terms.issuer_name is not None and "АКБФ" in terms.issuer_name
    assert terms.issuer_short_name == "АО ИК «АКБФ»"
    # Реквизиты оператора ОИС (ПАО «СПБ Биржа») не должны попасть в эмитента.
    assert terms.issuer_inn != OPERATOR_INN
    assert terms.issuer_ogrn != OPERATOR_OGRN


def test_fixed_coupon_nominal_and_quantity() -> None:
    terms = validate_extracted_terms(extract(SPBEXCHANGE_AKBF)).terms

    assert terms.nominal == Decimal("1000")
    assert terms.quantity == 10_000
    assert terms.issue_volume == Decimal("10000000.00")  # quantity × nominal
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate is not None and terms.coupon_rate == Decimal("17")
    assert terms.placement_price_percent == Decimal("100")


def test_russian_dates_are_parsed() -> None:
    terms = validate_extracted_terms(extract(SPBEXCHANGE_AKBF)).terms

    # «…начинается в 09:30 по московскому времени «03» июня 2026 года».
    assert terms.placement_date == date(2026, 6, 3)
    # «Датой погашения ЦФА является 02 сентября 2026 года».
    assert terms.maturity_date == date(2026, 9, 2)


def test_single_period_is_bullet_payment_and_complete() -> None:
    verdict = validate_extracted_terms(extract(SPBEXCHANGE_AKBF))

    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.note_codes() == ("terms_complete",)
    assert verdict.terms.payment_dates == (date(2026, 9, 2),)
    assert verdict.terms.maturity_date == verdict.terms.payment_dates[-1]
    assert verdict.terms.is_qualified_only is True


def test_legal_clauses_of_akbf_with_quotes_and_pages() -> None:
    terms = validate_extracted_terms(extract(SPBEXCHANGE_AKBF)).terms

    assert terms.detected(LegalClauseCode.CALL_OPTION) is False
    assert terms.detected(LegalClauseCode.PUT_OPTION) is False
    assert terms.detected(LegalClauseCode.COLLATERAL_OR_GUARANTEE) is False
    assert terms.detected(LegalClauseCode.DEFAULT_TERMS) is True
    for code in (
        LegalClauseCode.CALL_OPTION,
        LegalClauseCode.PUT_OPTION,
        LegalClauseCode.COLLATERAL_OR_GUARANTEE,
        LegalClauseCode.DEFAULT_TERMS,
    ):
        flag = terms.clause(code)
        assert flag is not None
        assert flag.quote is not None and flag.quote
        assert flag.page is not None and flag.page >= 1
    collateral = terms.clause(LegalClauseCode.COLLATERAL_OR_GUARANTEE)
    assert collateral is not None and collateral.quote is not None
    assert "не предусмотрено" in collateral.quote.lower()


def test_period_table_builds_full_schedule() -> None:
    terms = validate_extracted_terms(extract(SPBEXCHANGE_URUS)).terms

    assert terms.issuer_inn == "9102284319"
    assert terms.issuer_ogrn == "1229100011689"
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate is not None and terms.coupon_rate == Decimal("20.00")
    assert len(terms.payment_dates) == 19
    assert terms.payment_dates[0] == date(2026, 3, 17)
    assert terms.maturity_date == date(2027, 9, 9)
    assert terms.payment_dates[-1] == terms.maturity_date


def test_structured_issue_is_not_guessed() -> None:
    """Доход от базового актива: ставки нет — числа не выдумываются."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № 01 "
            "(ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ ДЕНЕЖНЫЕ ТРЕБОВАНИЯ) "
            "Публичное акционерное общество «Тестовый Банк»",
            "5.3. Количество выпускаемых ЦФА Количество выпускаемых ЦФА составляет: 20 000 штук.",
            "5.4. Номинальная стоимость ЦФА Каждый ЦФА имеет фиксированную номинальную "
            "стоимость в размере 1 000 рублей.",
            "5.7. Срок и порядок погашения ЦФА Дата погашения ЦФА – 10.12.2026.",
            "8. Размер и порядок выплаты Дополнительного дохода 8.1.1. ЦФА предусматривают "
            "1 (Одну) выплату Дополнительного дохода в Дату погашения ЦФА. Дополнительный "
            "доход определяется с учетом стоимости базового актива.",
        ]
    )

    terms = SpbexchangeProfile().extract(document)
    verdict = validate_extracted_terms(terms)

    assert terms.nominal == Decimal("1000")
    assert terms.quantity == 20_000
    assert terms.coupon_type is None
    assert terms.coupon_rate is None
    assert verdict.status is ExtractionStatus.NEEDS_EXTRACTION
    assert "missing_coupon_type" in verdict.note_codes()


def test_ru_date_parser() -> None:
    assert parse_ru_date("«03» июня 2026 года") == date(2026, 6, 3)
    assert parse_ru_date("02 сентября 2026 года") == date(2026, 9, 2)
    assert parse_ru_date("9 мая 2027") == date(2027, 5, 9)
    assert parse_ru_date("нет даты") is None
    assert parse_ru_date("31 февраля 2026 года") is None
