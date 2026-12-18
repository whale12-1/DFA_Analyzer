"""Тесты детерминированного извлечения условий выпуска из PDF.

Покрывают три слоя:

* ``extraction.reader`` — PyMuPDF-чтение (нумерация страниц, нормализация,
  распознавание скана без текстового слоя);
* ``extraction.deterministic`` — правила под реальные шаблоны ЦФА Хаб и
  Токеон (цифры, ИНН, цитаты и страницы юридических оговорок);
* ``domain.extraction.validate_extracted_terms`` — вердикты ``complete`` /
  ``needs_review`` / ``needs_extraction``.

Фикстуры в ``tests/fixtures/*.txt`` — реалистичные фрагменты решений о выпуске
двух ОИС (разделитель страниц ``=== PAGE ===``). Для проверки PDF-пути
кириллический текст рендерится в PDF встроенным шрифтом PyMuPDF.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pymupdf
import pytest

from domain.extraction import (
    ExtractedIssueTerms,
    LegalClauseCode,
    ogrn_checksum_valid,
    validate_extracted_terms,
)
from domain.types import CouponType, ExtractionStatus
from extraction.deterministic import DeterministicPdfExtractor, detect_template
from extraction.reader import PdfReader, PdfReaderError
from extraction.schemas import ExtractedPdfResult
from tests.pdf_helpers import load_document, load_pages, render_pdf


def extract_terms(name: str) -> ExtractedIssueTerms:
    """Извлечь условия из текстовой фикстуры детерминированным экстрактором."""
    return DeterministicPdfExtractor().extract(load_document(name))


def test_reader_numbers_pages_and_normalizes_text() -> None:
    data = render_pdf(
        [
            "Первая страница решения о выпуске\n\nс   лишними   пробелами и текстом",
            "Вторая страница решения о выпуске цифровых финансовых активов",
        ]
    )

    document = PdfReader().read(data)

    assert document.page_count == 2
    assert document.is_scanned is False
    assert document.total_chars > 0
    assert document.page_text(1).startswith("Первая страница")
    assert "лишними пробелами" in document.page_text(1)
    assert document.page_text(2) == "Вторая страница решения о выпуске цифровых финансовых активов"


def test_reader_detects_scanned_pdf_without_text_layer() -> None:
    document = pymupdf.open()
    page = document.new_page()
    page.draw_rect(pymupdf.Rect(50, 50, 400, 300), color=None, fill=(0.8, 0.8, 0.8))
    data = document.tobytes()
    document.close()

    parsed = PdfReader().read(data)

    assert parsed.is_scanned is True
    assert parsed.total_chars == 0


def test_reader_rejects_non_pdf_bytes() -> None:
    with pytest.raises(PdfReaderError, match="сигнатуры"):
        PdfReader().read(b"<html>not a pdf</html>")


def test_pdf_pipeline_extracts_terms_from_rendered_pdf() -> None:
    pages = load_pages("cfahub_decision_wbi.txt")

    document = PdfReader().read(render_pdf(pages))
    terms = DeterministicPdfExtractor().extract(document)
    verdict = validate_extracted_terms(terms)

    assert document.page_count == len(pages)
    assert terms.source_template == "cfahub_decision"
    assert verdict.status is ExtractionStatus.COMPLETE
    assert terms.nominal == 1000
    assert terms.quantity == 100000
    assert terms.coupon_rate == 16


def test_cfahub_terms_are_complete_and_consistent() -> None:
    terms = validate_extracted_terms(extract_terms("cfahub_decision_wbi.txt")).terms
    verdict = validate_extracted_terms(terms)

    assert verdict.status is ExtractionStatus.COMPLETE
    assert terms.source_template == "cfahub_decision"
    assert terms.nominal is not None and terms.nominal == 1000
    assert terms.quantity == 100000
    assert terms.issue_volume == 100_000_000  # досчитано как quantity × nominal
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate is not None and terms.coupon_rate == 16
    assert terms.issuer_ogrn == "1255000000122"
    assert terms.placement_date is not None
    assert terms.placement_date.isoformat() == "2026-11-30"
    assert terms.maturity_date is not None
    assert terms.maturity_date.isoformat() == "2027-03-09"
    assert len(terms.payment_dates) == 2


def test_cfahub_ignores_rating_agency_inn() -> None:
    terms = extract_terms("cfahub_decision_wbi.txt")

    # В шаблоне ЦФА Хаб ИНН публикуется только у рейтингового агентства —
    # принимать его за ИНН эмитента нельзя.
    assert terms.issuer_inn is None
    assert terms.issuer_name is not None and "ВБ ИНВЕСТ" in terms.issuer_name


def test_cfahub_no_collateral_and_default_terms_with_quote() -> None:
    terms = extract_terms("cfahub_decision_wbi.txt")

    collateral = terms.clause(LegalClauseCode.COLLATERAL_OR_GUARANTEE)
    default = terms.clause(LegalClauseCode.DEFAULT_TERMS)
    assert collateral is not None and collateral.detected is False
    assert collateral.quote is not None and "необеспеченными" in collateral.quote
    assert collateral.page is not None and collateral.page >= 5
    assert default is not None and default.detected is True
    assert default.quote is not None and "Ответственность" in default.quote
    assert default.page is not None and default.page >= 9


def test_ozon_style_document_is_complete_bullet_and_flags_put_option() -> None:
    terms = extract_terms("cfahub_decision_ozon.txt")
    verdict = validate_extracted_terms(terms)

    assert verdict.status is ExtractionStatus.COMPLETE
    assert terms.nominal is not None and terms.nominal == 1000
    assert terms.quantity == 4_000_000
    assert terms.coupon_rate is not None and terms.coupon_rate == 18.5
    # «Период обращения: 365 календарных дней» + дата размещения → дата погашения и bullet-выплата.
    assert terms.maturity_date is not None
    assert terms.maturity_date.isoformat() == "2027-11-27"
    assert terms.payment_dates == (date(2027, 11, 27),)
    assert terms.detected(LegalClauseCode.PUT_OPTION) is False
    assert terms.detected(LegalClauseCode.COLLATERAL_OR_GUARANTEE) is False
    assert terms.detected(LegalClauseCode.DEFAULT_TERMS) is True


def test_tokeon_floater_call_option_and_issuer_inn() -> None:
    terms = validate_extracted_terms(extract_terms("tokeon_decision_gtlk.txt")).terms
    verdict = validate_extracted_terms(terms)

    assert detect_template(load_document("tokeon_decision_gtlk.txt")) == "tokeon_decision"
    assert verdict.status is ExtractionStatus.COMPLETE
    # ИНН эмитента из раздела 2, а не ИНН оператора (9722023772) из раздела 1.
    assert terms.issuer_inn == "7720261827"
    assert terms.issuer_ogrn == "1027739407189"
    assert terms.coupon_type is CouponType.FLOATER
    assert terms.floater_spread is not None and terms.floater_spread == 3.5
    assert terms.nominal is not None and terms.nominal == 1_000_000
    assert terms.quantity == 2000
    assert terms.issue_volume == 2_000_000_000
    assert terms.placement_date is not None and terms.placement_date.isoformat() == "2026-11-11"
    assert terms.maturity_date is not None and terms.maturity_date.isoformat() == "2027-02-09"
    assert len(terms.payment_dates) == 3

    call = terms.clause(LegalClauseCode.CALL_OPTION)
    assert call is not None and call.detected is True
    assert call.quote is not None and "вправе заявить" in call.quote
    assert call.page == 7

    collateral = terms.clause(LegalClauseCode.COLLATERAL_OR_GUARANTEE)
    assert collateral is not None and collateral.detected is False
    assert collateral.quote is not None and "не обеспечены" in collateral.quote


def test_tokeon_special_conditions_fixed_coupon_without_options() -> None:
    terms = extract_terms("tokeon_special_medbank.txt")
    verdict = validate_extracted_terms(terms)

    assert verdict.status is ExtractionStatus.COMPLETE
    assert terms.source_template == "tokeon_special_conditions"
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate is not None and terms.coupon_rate == 24
    assert terms.nominal is not None and terms.nominal == 1000
    assert terms.quantity == 20000
    assert terms.placement_date is not None and terms.placement_date.isoformat() == "2026-09-03"
    assert terms.maturity_date is not None and terms.maturity_date.isoformat() == "2027-09-03"
    assert len(terms.payment_dates) == 12
    assert terms.payment_dates[-1] == terms.maturity_date
    assert terms.is_qualified_only is False
    assert terms.detected(LegalClauseCode.CALL_OPTION) is False
    assert terms.detected(LegalClauseCode.PUT_OPTION) is False
    assert terms.detected(LegalClauseCode.COLLATERAL_OR_GUARANTEE) is False
    assert terms.detected(LegalClauseCode.DEFAULT_TERMS) is True


def test_broken_document_requires_review() -> None:
    terms = extract_terms("cfahub_decision_broken.txt")
    verdict = validate_extracted_terms(terms)

    assert verdict.status is ExtractionStatus.NEEDS_REVIEW
    codes = set(verdict.note_codes())
    assert {"invalid_inn", "volume_mismatch", "dates_order"} <= codes
    # Невалидный ИНН не должен попадать в нормализованные условия.
    assert verdict.terms.issuer_inn is None


def test_scanned_document_requires_review() -> None:
    terms = ExtractedIssueTerms(is_scanned=True, document_chars=0, document_pages=1)

    verdict = validate_extracted_terms(terms)

    assert verdict.status is ExtractionStatus.NEEDS_REVIEW
    assert verdict.note_codes() == ("scanned_document",)


def test_missing_schedule_keeps_issue_in_needs_extraction() -> None:
    terms = ExtractedIssueTerms(
        document_chars=1000,
        document_pages=5,
        nominal=Decimal("1000"),
        quantity=1000,
        coupon_type=CouponType.FIXED,
        coupon_rate=Decimal("16"),
        placement_date=date(2026, 1, 10),
        maturity_date=date(2027, 1, 10),
    )

    verdict = validate_extracted_terms(terms)

    assert verdict.status is ExtractionStatus.NEEDS_EXTRACTION
    assert "missing_schedule" in verdict.note_codes()
    assert verdict.terms.issue_volume == Decimal("1000000.00")


def test_schema_roundtrip_and_structured_output_schema() -> None:
    terms = extract_terms("tokeon_decision_gtlk.txt")

    schema_model = ExtractedPdfResult.from_terms(terms)
    restored = schema_model.to_terms()

    assert restored.nominal == terms.nominal
    assert restored.coupon_type is terms.coupon_type
    assert restored.placement_date == terms.placement_date
    assert restored.payment_dates == terms.payment_dates
    assert restored.legal_clauses[0].code is terms.legal_clauses[0].code

    json_schema = schema_model.json_schema_for_llm()
    assert json_schema["additionalProperties"] is False
    assert "legal_clauses" in json_schema["properties"]


def test_ogrn_checksum_validation() -> None:
    assert ogrn_checksum_valid("1255000000122") is True
    assert ogrn_checksum_valid("1027739407189") is True
    assert ogrn_checksum_valid("1255000000123") is False
    assert ogrn_checksum_valid("123") is False
    assert ogrn_checksum_valid("abcdefghijklm") is False


def test_quantity_limit_accepts_up_to_one_billion_and_flags_above() -> None:
    base = ExtractedIssueTerms(
        document_chars=1000,
        document_pages=5,
        nominal=Decimal("1000"),
        coupon_type=CouponType.FIXED,
        coupon_rate=Decimal("14"),
        placement_date=date(2026, 12, 11),
        maturity_date=date(2026, 12, 14),
        payment_dates=(date(2026, 12, 14),),
    )
    assert (
        validate_extracted_terms(replace(base, quantity=11_000_000)).status
        is ExtractionStatus.COMPLETE
    )
    assert (
        validate_extracted_terms(replace(base, quantity=1_000_000_000)).status
        is ExtractionStatus.COMPLETE
    )

    excessive = validate_extracted_terms(replace(base, quantity=10_000_000_000))
    assert excessive.status is ExtractionStatus.NEEDS_REVIEW
    assert "quantity_out_of_range" in excessive.note_codes()
