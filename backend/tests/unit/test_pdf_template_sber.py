"""Тесты профиля разбора PDF «Решения о выпуске» Сбера (этап 4А).

Фикстуры — обезличенные фрагменты реальных документов витрины `dfa.sber.ru`:
однопериодный график (2 купонных периода) и таблица, разорванная страницей.
Проверяется то, чего нет в каталоге ОИС либо что каталог отдаёт иначе: ставка,
график выплат, реквизиты эмитента (не оператора), юридические оговорки и
отсутствие ложного «только для квалов».
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.extraction import ExtractedIssueTerms, LegalClauseCode, validate_extracted_terms
from domain.types import CouponType, ExtractionStatus
from extraction.deterministic import DeterministicPdfExtractor, detect_template, resolve_profile
from extraction.reader import PdfDocument
from extraction.templates import SLUG_TO_OIS_NAME, ois_names_for_slugs
from extraction.templates.sber import OPERATOR_INN, OPERATOR_OGRN, SberProfile
from tests.pdf_helpers import SBER_DECISION_KIB, SBER_DECISION_SPLIT, load_document

OIS = "Сбер (Цифровые активы)"


def extract(name: str) -> ExtractedIssueTerms:
    """Извлечь условия из фикстуры профилем Сбера."""
    return DeterministicPdfExtractor().extract(load_document(name), ois_name=OIS)


def test_detect_template_profile_and_slug() -> None:
    assert detect_template(load_document(SBER_DECISION_KIB)) == "sber_decision"
    assert detect_template(load_document(SBER_DECISION_SPLIT)) == "sber_decision"
    assert SberProfile.name == "sber_decision"
    # Площадка из каталога и шаблон документа приводят к одному профилю.
    assert isinstance(resolve_profile(load_document(SBER_DECISION_KIB), ois_name=OIS), SberProfile)
    assert isinstance(resolve_profile(load_document(SBER_DECISION_KIB)), SberProfile)
    assert SLUG_TO_OIS_NAME["sber"] == OIS
    assert ois_names_for_slugs("sber") == (OIS,)


def test_issuer_requisites_ignore_operator() -> None:
    terms = validate_extracted_terms(extract(SBER_DECISION_KIB)).terms

    assert terms.source_template == "sber_decision"
    assert terms.issuer_name == "Акционерное общество «ТЕСТ-КИБ»"
    assert terms.issuer_short_name == "АО «ТЕСТ-КИБ»"
    assert terms.issuer_inn == "7701234560"
    assert terms.issuer_ogrn == "1157746000004"
    assert terms.issuer_inn != OPERATOR_INN
    assert terms.issuer_ogrn != OPERATOR_OGRN


def test_operator_requisites_never_become_issuer() -> None:
    """Даже если в разделе 1 стоят реквизиты оператора — эмитентом они не станут."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ. "
            "Информационная система Сбера, веб-портал https://dfa.sber.ru. "
            "1. Сведения о лице, выпускающем ЦФА (Эмитенте) "
            "Полное наименование Эмитента: ООО «ТЕСТ» "
            f"ИНН {OPERATOR_INN} ОГРН {OPERATOR_OGRN} "
            "2. Сведения об Операторе Информационной системы. "
            "ПАО Сбербанк.",
        ]
    )

    terms = SberProfile().extract(document)

    assert terms.issuer_name == "ООО «ТЕСТ»"
    assert terms.issuer_inn is None
    assert terms.issuer_ogrn is None


def test_nominal_quantity_rate_and_schedule() -> None:
    terms = validate_extracted_terms(extract(SBER_DECISION_KIB)).terms

    assert terms.nominal == Decimal("1000")
    assert terms.quantity == 300_000
    assert terms.issue_volume == Decimal("300000000.00")  # quantity × nominal
    assert terms.placement_price_percent == Decimal("100")
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate == Decimal("13.70")
    assert terms.placement_date == date(2026, 12, 11)
    assert terms.maturity_date == date(2027, 6, 18)
    assert terms.payment_dates == (date(2027, 3, 18), date(2027, 6, 18))
    assert terms.payment_dates[-1] == terms.maturity_date
    # Флаг круга инвесторов приходит из каталога (qualifiedFlag), не из PDF.
    assert terms.is_qualified_only is None


def test_schedule_continues_across_pages_and_stops_at_appendices() -> None:
    terms = validate_extracted_terms(extract(SBER_DECISION_SPLIT)).terms

    assert terms.nominal == Decimal("1000000")
    assert terms.coupon_rate == Decimal("17")
    assert terms.maturity_date == date(2027, 6, 11)
    assert terms.payment_dates == (date(2027, 3, 11), date(2027, 6, 11))
    # Даты из «Приложения 2» (после стоп-маркера) в график не попадают.
    assert date(2027, 1, 1) not in terms.payment_dates
    assert date(2028, 1, 1) not in terms.payment_dates


def test_verdict_is_complete_for_both_fixtures() -> None:
    for name in (SBER_DECISION_KIB, SBER_DECISION_SPLIT):
        verdict = validate_extracted_terms(extract(name))

        assert verdict.status is ExtractionStatus.COMPLETE
        assert verdict.note_codes() == ("terms_complete",)
        assert verdict.terms.document_chars > 0
        assert verdict.terms.payment_dates


def test_legal_clauses_with_quotes() -> None:
    terms = validate_extracted_terms(extract(SBER_DECISION_KIB)).terms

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
        assert flag.quote and flag.page is not None and flag.page >= 1


def test_qualified_boilerplate_is_not_restriction() -> None:
    """«…только определённой категорией лиц, например квалифицированными…» ≠ квалы."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ. "
            "Информационная система Сбера, веб-портал https://dfa.sber.ru. "
            "10.3. ЦФА могут обладать признаками, при наличии которых приобретение "
            "может осуществляться только определенной категорией лиц, например, "
            "являющимися квалифицированными инвесторами, или только в установленных "
            "пределах. Приобретение ЦФА при их обращении возможно любым лицом, "
            "являющимся зарегистрированным Пользователем Информационной системы Сбера.",
        ]
    )

    assert SberProfile().extract(document).is_qualified_only is None


def test_floater_formula_with_key_rate() -> None:
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ. "
            "Информационная система Сбера, веб-портал https://dfa.sber.ru. "
            "Процентная ставка (С): Процентная ставка является переменной и составляет "
            "Ключевая ставка Банка России + 2,50% годовых.",
        ]
    )

    terms = SberProfile().extract(document)

    assert terms.coupon_type is CouponType.FLOATER
    assert terms.coupon_rate is None
    assert terms.floater_spread == Decimal("2.5")
