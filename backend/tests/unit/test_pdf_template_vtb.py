"""Тесты профиля разбора решений о выпуске ОИС «ВТБ».

Фикстура — урезанный фрагмент **реального** PDF `vtb.ru` (декабрь 2026):
«ЦФА ВТБ 9» (номинал 23 млрд ₽, один ЦФА, фикс 21,5 %, выплата в дату
погашения). Проверяется, что реквизиты оператора (ООО «ВТБ Капитал Трейдинг»)
не подменяют эмитента, что дата размещения не выдумывается (её нет в
документе — приходит из каталога ОИС) и что все оговорки сохраняются с цитатой.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from db.models import DfaIssue
from domain.extraction import ExtractedIssueTerms, LegalClauseCode, validate_extracted_terms
from domain.types import CouponType, ExtractionStatus
from extraction.deterministic import DeterministicPdfExtractor, detect_template
from extraction.service import with_catalog_defaults
from extraction.templates.vtb import OPERATOR_OGRN, VtbProfile
from tests.pdf_helpers import VTB_VTBFI9, load_document


def extract_vtb() -> ExtractedIssueTerms:
    """Условия выпуска «ЦФА ВТБ 9» из фикстуры."""
    return DeterministicPdfExtractor().extract(load_document(VTB_VTBFI9), ois_name="ВТБ")


def test_detect_template_by_platform_marker() -> None:
    assert detect_template(load_document(VTB_VTBFI9)) == "vtb_decision"
    assert VtbProfile.name == "vtb_decision"


def test_issuer_is_vtb_bank_not_operator() -> None:
    terms = validate_extracted_terms(extract_vtb()).terms

    assert terms.issuer_name == "Банк ВТБ (ПАО)"
    assert terms.issuer_ogrn == "1027739609391"
    # ИНН в решении не публикуется: восстанавливается из ГИР БО ФНС по ОГРН.
    assert terms.issuer_inn is None
    assert all(terms.issuer_ogrn != operator for operator in OPERATOR_OGRN)


def test_nominal_quantity_and_fixed_rate() -> None:
    terms = validate_extracted_terms(extract_vtb()).terms

    assert terms.nominal == Decimal("23000000000")
    assert terms.quantity == 1
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate is not None and terms.coupon_rate == Decimal("21.50")
    assert terms.issue_volume == Decimal("23000000000.00")  # quantity × nominal


def test_single_payment_at_maturity() -> None:
    terms = validate_extracted_terms(extract_vtb()).terms

    assert terms.maturity_date == date(2025, 6, 25)
    assert terms.payment_dates == (date(2025, 6, 25),)


def test_placement_date_is_not_invented() -> None:
    """В решении ВТБ нет даты начала размещения — её добираем из каталога ОИС."""
    terms = extract_vtb()
    verdict = validate_extracted_terms(terms)

    assert terms.placement_date is None
    assert verdict.status is ExtractionStatus.NEEDS_EXTRACTION
    assert verdict.note_codes() == ("missing_placement_date",)

    issue = DfaIssue(
        ois_name="ВТБ",
        external_id="VTBFI9",
        title="ЦФА ВТБ 9",
        placement_date=date(2025, 5, 16),
    )
    merged = with_catalog_defaults(terms, issue)
    verdict_with_catalog = validate_extracted_terms(merged)

    assert verdict_with_catalog.status is ExtractionStatus.COMPLETE
    assert verdict_with_catalog.terms.placement_date == date(2025, 5, 16)


def test_legal_clauses_with_quotes() -> None:
    terms = validate_extracted_terms(extract_vtb()).terms

    call = terms.clause(LegalClauseCode.CALL_OPTION)
    assert call is not None and call.detected is True
    assert call.quote is not None and "Выкуп ЦФА Эмитентом" in call.quote

    collateral = terms.clause(LegalClauseCode.COLLATERAL_OR_GUARANTEE)
    assert collateral is not None and collateral.detected is False
    assert collateral.quote is not None and "Отсутствует" in collateral.quote

    default = terms.clause(LegalClauseCode.DEFAULT_TERMS)
    assert default is not None and default.detected is True
    assert default.quote is not None and "ответственности Эмитента" in default.quote

    assert terms.detected(LegalClauseCode.PUT_OPTION) is None
    for flag in terms.legal_clauses:
        assert flag.page is not None and flag.page >= 1
        assert flag.quote is not None
        assert 100 <= len(flag.quote) <= 400
