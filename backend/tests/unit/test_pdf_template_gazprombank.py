"""Тесты профиля разбора PDF «Решения о выпуске» Газпромбанка (этап 7.2).

Фикстура `gazprombank_decision_sample.txt` — фрагмент реального PDF
`GPBF-365-16122026-00002` (разделы 1–3.13 и юридические оговорки): ставка
записана как «14,60 (Четырнадцать целых…) % годовых», дата размещения — в
длинной скобке «Дата начала сбора Заявок (…): 16.12.2026», а в таблице графика
даты повторяются (начало/окончание/фиксация/начисление).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.extraction import ExtractedIssueTerms, LegalClauseCode, validate_extracted_terms
from domain.types import CouponType, ExtractionStatus
from extraction.deterministic import DeterministicPdfExtractor, detect_template, resolve_profile
from extraction.reader import PdfDocument
from extraction.templates import SLUG_TO_OIS_NAME, ois_names_for_slugs
from extraction.templates.gazprombank import (
    OPERATOR_INN,
    OPERATOR_OGRN,
    GazprombankProfile,
)
from tests.pdf_helpers import load_document

OIS = "Газпромбанк"
FIXTURE = "gazprombank_decision_sample.txt"


def _extract(name: str = FIXTURE) -> ExtractedIssueTerms:
    return DeterministicPdfExtractor().extract(load_document(name), ois_name=OIS)


def test_detect_template_profile_and_slug() -> None:
    document = load_document(FIXTURE)

    assert detect_template(document) == "gazprombank_decision"
    assert GazprombankProfile.name == "gazprombank_decision"
    assert isinstance(resolve_profile(document, ois_name=OIS), GazprombankProfile)
    assert isinstance(resolve_profile(document), GazprombankProfile)
    assert SLUG_TO_OIS_NAME["gazprombank"] == OIS
    assert ois_names_for_slugs("gazprombank,rostatus") == (OIS, "СТАТУС")


def test_issuer_requisites_ignore_operator() -> None:
    terms = validate_extracted_terms(_extract()).terms

    assert terms.source_template == "gazprombank_decision"
    assert terms.issuer_name == "Общество с ограниченной ответственностью «ГПБ Финанс»"
    assert terms.issuer_ogrn == "1247700405413"
    assert terms.issuer_inn is None
    assert terms.issuer_inn != OPERATOR_INN
    assert terms.issuer_ogrn != OPERATOR_OGRN


def test_operator_requisites_never_become_issuer() -> None:
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ "
            "(ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ ДЕНЕЖНЫЕ ТРЕБОВАНИЯ). "
            "1. Сведения об Эмитенте Полное фирменное наименование "
            f"ООО «ТЕСТ» ОГРН {OPERATOR_OGRN} "
            "2. Сведения об Операторе «Газпромбанк» (Акционерное общество) "
            f"ОГРН {OPERATOR_OGRN} ИНН {OPERATOR_INN}",
        ]
    )

    terms = GazprombankProfile().extract(document)

    assert terms.issuer_name == "ООО «ТЕСТ»"
    assert terms.issuer_inn is None
    assert terms.issuer_ogrn is None


def test_nominal_quantity_rate_and_schedule() -> None:
    terms = validate_extracted_terms(_extract()).terms

    assert terms.nominal == Decimal("1000")
    assert terms.quantity == 1_000_000
    assert terms.issue_volume == Decimal("1000000000.00")
    assert terms.placement_price_percent == Decimal("100")
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate == Decimal("14.60")
    assert terms.placement_date == date(2026, 12, 16)
    assert terms.maturity_date == date(2027, 12, 16)
    assert terms.payment_dates == (date(2027, 12, 16),)
    assert terms.is_qualified_only is None


def test_verdict_is_complete() -> None:
    verdict = validate_extracted_terms(_extract())

    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.note_codes() == ("terms_complete",)


def test_legal_clauses_with_quotes() -> None:
    terms = validate_extracted_terms(_extract()).terms

    assert terms.detected(LegalClauseCode.CALL_OPTION) is False
    assert terms.detected(LegalClauseCode.PUT_OPTION) is False
    assert terms.detected(LegalClauseCode.COLLATERAL_OR_GUARANTEE) is True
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
