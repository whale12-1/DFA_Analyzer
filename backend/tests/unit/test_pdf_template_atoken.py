"""Тесты профиля разбора PDF «Решения о выпуске» А-Токена (этап 4Б).

Фикстуры — обезличенные фрагменты реальных PDF ленты: короткий фикс-выпуск
(Альфа-Факторинг), амортизируемый выпуск (Термолэнд) и флоатер «КС + 1,35%»
(АЛРОСА). Проверяются: определение шаблона, реквизиты эмитента из раздела 2.1
(реквизиты оператора в 2.2 не подмешиваются), ставка/график/даты, честный
`needs_extraction` для амортизации и сохранение ИНН Альфа-Банка, когда банк
сам является эмитентом.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.extraction import ExtractedIssueTerms, LegalClauseCode, validate_extracted_terms
from domain.types import CouponType, ExtractionStatus
from extraction.deterministic import DeterministicPdfExtractor, detect_template, resolve_profile
from extraction.reader import PdfDocument
from extraction.templates import SLUG_TO_OIS_NAME, ois_names_for_slugs
from extraction.templates.atoken import OPERATOR_INN, OPERATOR_OGRN, AtokenProfile
from tests.pdf_helpers import (
    ATOKEN_ALFAFACTORING,
    ATOKEN_ALROSA,
    ATOKEN_TERMOLAND,
    load_document,
)

OIS = "А-Токен (Альфа-Банк)"


def extract(name: str) -> ExtractedIssueTerms:
    """Извлечь условия из фикстуры профилем А-Токена."""
    return DeterministicPdfExtractor().extract(load_document(name), ois_name=OIS)


def test_detect_template_profile_and_slug() -> None:
    for name in (ATOKEN_ALFAFACTORING, ATOKEN_TERMOLAND, ATOKEN_ALROSA):
        assert detect_template(load_document(name)) == "atoken_decision"
        assert isinstance(resolve_profile(load_document(name), ois_name=OIS), AtokenProfile)
    assert AtokenProfile.name == "atoken_decision"
    assert SLUG_TO_OIS_NAME["atoken"] == OIS
    assert ois_names_for_slugs("atoken") == (OIS,)


def test_issuer_requisites_come_from_issuer_section_only() -> None:
    terms = validate_extracted_terms(extract(ATOKEN_ALFAFACTORING)).terms

    assert terms.issuer_name == "ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ «АЛЬФА-ФАКТОРИНГ»"
    assert terms.issuer_short_name == "ООО «АЛЬФА-ФАКТОРИНГ»"
    assert terms.issuer_ogrn == "1247700598881"
    # ИНН в решении не публикуется, а ИНН/ОГРН оператора (Альфа-Банк) — не эмитента.
    assert terms.issuer_inn is None
    assert terms.issuer_ogrn != OPERATOR_OGRN


def test_operator_as_issuer_keeps_alfa_bank_inn() -> None:
    """Эмитентом может быть сам Альфа-Банк — его ИНН не отсекается глобально."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ № ALFF-1-DTPB-012027-00001 О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ "
            "АКТИВОВ (цифровых прав, удостоверяющих денежные требования). "
            "Сайт Оператора: https://alfabank.ru/corporate/a-token/. "
            "2.1. Сведения об Эмитенте "
            "Полное наименование Эмитента на русском языке: АКЦИОНЕРНОЕ ОБЩЕСТВО «АЛЬФА-БАНК». "
            "Сокращенное наименование Эмитента на русском языке: АО «АЛЬФА-БАНК». "
            f"ИНН {OPERATOR_INN}. "
            f"Сведения о государственной регистрации Эмитента: ОГРН {OPERATOR_OGRN}. "
            "2.2. Оператор информационной системы, в которой осуществляется Размещение ЦФА "
            "АКЦИОНЕРНОЕ ОБЩЕСТВО «АЛЬФА-БАНК», ОГРН 1027700067328, ИНН 7728168971.",
        ]
    )

    terms = AtokenProfile().extract(document)

    assert terms.issuer_short_name == "АО «АЛЬФА-БАНК»"
    assert terms.issuer_inn == OPERATOR_INN
    assert terms.issuer_ogrn == OPERATOR_OGRN


def test_fixed_issue_is_complete() -> None:
    verdict = validate_extracted_terms(extract(ATOKEN_ALFAFACTORING))
    terms = verdict.terms

    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.note_codes() == ("terms_complete",)
    assert terms.nominal == Decimal("1000.00")
    assert terms.quantity == 38_000
    assert terms.issue_volume == Decimal("38000000.00")
    assert terms.placement_price_percent == Decimal("100")
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate == Decimal("14.00")
    assert terms.floater_spread is None
    assert terms.placement_date == date(2026, 12, 7)
    assert terms.maturity_date == date(2026, 12, 21)
    assert terms.payment_dates == (date(2026, 12, 21),)
    assert terms.is_qualified_only is None


def test_amortizing_issue_stays_needs_extraction() -> None:
    """Частичное погашение домен пока не умеет — доходность не считаем."""
    verdict = validate_extracted_terms(extract(ATOKEN_TERMOLAND))
    terms = verdict.terms

    assert verdict.status is ExtractionStatus.NEEDS_EXTRACTION
    assert "missing_maturity_date" in verdict.note_codes()
    assert "missing_schedule" in verdict.note_codes()
    assert terms.payment_dates == ()
    assert terms.maturity_date is None
    assert terms.placement_date == date(2026, 12, 2)
    assert terms.nominal == Decimal("1000.00")
    assert terms.quantity == 250_000
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate == Decimal("22.50")


def test_floater_formula_with_key_rate() -> None:
    verdict = validate_extracted_terms(extract(ATOKEN_ALROSA))
    terms = verdict.terms

    assert verdict.status is ExtractionStatus.COMPLETE
    assert terms.coupon_type is CouponType.FLOATER
    assert terms.coupon_rate is None
    assert terms.floater_spread == Decimal("1.35")
    assert terms.nominal == Decimal("10000.00")
    assert terms.quantity == 25_000
    assert terms.issue_volume == Decimal("250000000.00")
    assert terms.placement_date == date(2026, 12, 7)
    assert terms.maturity_date == date(2027, 5, 31)
    assert terms.payment_dates == (date(2027, 5, 31),)


def test_legal_clauses_reflect_decision_text() -> None:
    fixed = validate_extracted_terms(extract(ATOKEN_ALFAFACTORING)).terms
    assert fixed.detected(LegalClauseCode.CALL_OPTION) is True
    assert fixed.detected(LegalClauseCode.PUT_OPTION) is False
    assert fixed.detected(LegalClauseCode.COLLATERAL_OR_GUARANTEE) is False
    assert fixed.detected(LegalClauseCode.DEFAULT_TERMS) is True
    for code in (
        LegalClauseCode.CALL_OPTION,
        LegalClauseCode.PUT_OPTION,
        LegalClauseCode.COLLATERAL_OR_GUARANTEE,
        LegalClauseCode.DEFAULT_TERMS,
    ):
        flag = fixed.clause(code)
        assert flag is not None
        assert flag.quote and flag.page is not None and flag.page >= 1

    amortizing = validate_extracted_terms(extract(ATOKEN_TERMOLAND)).terms
    assert amortizing.detected(LegalClauseCode.CALL_OPTION) is False
    assert amortizing.detected(LegalClauseCode.PUT_OPTION) is False
    assert amortizing.detected(LegalClauseCode.COLLATERAL_OR_GUARANTEE) is True


def test_redemption_only_issue_gets_maturity_but_not_rate() -> None:
    """Благотворительный выпуск: погашение 0,01 ₽, купона нет — дата видна, доходность нет."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ № KHD-1-DTPB-122026-00001 О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ "
            "(цифровых прав, удостоверяющих денежные требования). "
            "Сайт Оператора: https://alfabank.ru/corporate/a-token/. "
            "2.1. Сведения об Эмитенте Полное наименование Эмитента на русском языке: "
            "Межрегиональная общественная организация «Чужих детей не бывает». "
            "Сокращенное наименование Эмитента на русском языке: МОО «Чужих детей не бывает». "
            "Сведения о государственной регистрации Эмитента: ОГРН 1207700327735. "
            "2.2. Оператор информационной системы, в которой осуществляется Размещение ЦФА "
            "АКЦИОНЕРНОЕ ОБЩЕСТВО «АЛЬФА-БАНК», ОГРН 1027700067328. "
            "2.4. Цена приобретения ЦФА при их размещении Цена приобретения ЦФА в течение "
            "Периода сбора заявок на участие в Размещении ЦФА является фиксированной и "
            "составляет: 100,00 Сто 00/100 российских рублей. "
            "2.6. Максимальное значение (Hardcap) Предельное (максимальное) количество "
            "размещаемых ЦФА 60 000 Шестьдесят тысяч штук. "
            "2.7. Дата Размещения ЦФА: 4 декабря 2026 г. "
            "2.11. Сроки, порядок и условия исполнения обязательств. "
            "Выплаты по ЦФА в размере Суммы погашения осуществляются в соответствии с "
            "Графиком выплаты Суммы погашения: Дата Выплаты по ЦФА Размер Выплаты по ЦФА "
            "на 1 (Один) ЦФА 21.12.2026 г. 0,01 (ноль рублей 1/100 копеек). "
            "Условия досрочного исполнения обязательств: Досрочное исполнение обязательств "
            "Решением о выпуске ЦФА не предусмотрено.",
        ]
    )

    verdict = validate_extracted_terms(AtokenProfile().extract(document))

    assert verdict.status is ExtractionStatus.NEEDS_EXTRACTION
    assert verdict.terms.maturity_date == date(2026, 12, 21)
    assert verdict.terms.placement_date == date(2026, 12, 4)
    assert verdict.terms.nominal == Decimal("100.00")
    assert verdict.terms.coupon_type is None
    assert "missing_coupon_type" in verdict.note_codes()


def test_scanned_pdf_is_reported_without_fields() -> None:
    scanned = PdfDocument.from_text_pages(["   ", "   "])

    terms = AtokenProfile().extract(scanned)
    verdict = validate_extracted_terms(terms)

    assert terms.source_template == "atoken_decision"
    assert terms.nominal is None
    assert terms.issuer_inn is None
    assert verdict.status is ExtractionStatus.NEEDS_REVIEW
    assert verdict.note_codes() == ("scanned_document",)
