"""Тесты профилей PDF «Мастерчейн» и «Еврофинанс Моснарбанк» (этап 7.3).

Фикстуры — фрагменты реальных документов:
* ``masterchain_decision_sample.txt`` — PDF `VTBFI6` (Банк ВТБ, оператор
  ООО «Системы распределенного реестра», ``masterchain.ru``);
* ``efbank_decision_sample.txt`` — DOCX `ЕФМНБ-01-032024` (текст из
  ``word/document.xml``, приводится к тому же ``PdfDocument``).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.extraction import validate_extracted_terms
from domain.types import CouponType, ExtractionStatus
from extraction.deterministic import DeterministicPdfExtractor, detect_template, resolve_profile
from extraction.reader import PdfDocument
from extraction.templates import SLUG_TO_OIS_NAME, ois_names_for_slugs
from extraction.templates.efbank import EfbankProfile
from extraction.templates.masterchain import MasterchainProfile
from tests.pdf_helpers import load_document

OIS_MC = "Мастерчейн"
OIS_EF = "Еврофинанс Моснарбанк"


def test_slugs_registered_in_templates() -> None:
    assert SLUG_TO_OIS_NAME["masterchain"] == OIS_MC
    assert SLUG_TO_OIS_NAME["efbank"] == OIS_EF
    assert SLUG_TO_OIS_NAME["sputnik"] == "Спутник ЦФА"
    assert ois_names_for_slugs("masterchain,efbank,sputnik") == (
        OIS_MC,
        OIS_EF,
        "Спутник ЦФА",
    )


def test_masterchain_profile_complete() -> None:
    document = load_document("masterchain_decision_sample.txt")

    assert detect_template(document) == "masterchain_decision"
    assert isinstance(resolve_profile(document), MasterchainProfile)
    assert isinstance(resolve_profile(document, ois_name=OIS_MC), MasterchainProfile)

    verdict = validate_extracted_terms(
        DeterministicPdfExtractor().extract(document, ois_name=OIS_MC)
    )
    terms = verdict.terms

    assert verdict.status is ExtractionStatus.COMPLETE
    assert terms.source_template == "masterchain_decision"
    assert terms.issuer_name == "Банк ВТБ (ПАО)"
    assert terms.issuer_ogrn == "1027739609391"
    assert terms.issuer_inn is None
    assert terms.nominal == Decimal("30000000000")
    assert terms.quantity == 1
    assert terms.issue_volume == Decimal("30000000000.00")
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate == Decimal("23.40")
    assert terms.placement_date == date(2024, 12, 25)
    assert terms.maturity_date == date(2025, 3, 26)
    assert terms.payment_dates == (date(2025, 3, 26),)


def test_efbank_docx_profile_complete() -> None:
    document = load_document("efbank_decision_sample.txt")

    assert detect_template(document) == "efbank_decision"
    assert isinstance(resolve_profile(document), EfbankProfile)

    verdict = validate_extracted_terms(
        DeterministicPdfExtractor().extract(document, ois_name=OIS_EF)
    )
    terms = verdict.terms

    assert verdict.status is ExtractionStatus.COMPLETE
    assert terms.source_template == "efbank_decision"
    assert (
        terms.issuer_name
        == "АКЦИОНЕРНЫЙ КОММЕРЧЕСКИЙ БАНК «ЕВРОФИНАНС МОСНАРБАНК» (акционерное общество)"
    )
    assert terms.issuer_ogrn == "1027700565970"
    assert terms.nominal == Decimal("1000000")
    assert terms.quantity == 100
    assert terms.issue_volume == Decimal("100000000.00")
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate == Decimal("15.75")
    assert terms.placement_date == date(2024, 3, 19)
    assert terms.maturity_date == date(2024, 3, 25)
    assert terms.payment_dates == (date(2024, 3, 25),)


def test_efbank_intermediate_payments_block_bullet_schedule() -> None:
    profile = EfbankProfile()
    intermediate = PdfDocument.from_text_pages(
        [
            "Уплата процентного дохода, начисленного на 90-й, 180-й, 270-й, "
            "360-й, 450-й день с даты признания выпуска состоявшимся. "
            "в дату погашения ЦФА – 30.09.2025 14:00 (МСК) Эмитент производит "
            "выплату процентного дохода."
        ]
    )
    bullet = PdfDocument.from_text_pages(
        [
            "в дату погашения ЦФА – 25.03.2024 14:00 (МСК) Эмитент производит "
            "оплату Цены размещения ЦФА (выкуп) и выплату процентного дохода."
        ]
    )

    assert profile.bullet_payments(intermediate, date(2025, 9, 30)) == ()
    assert profile.bullet_payments(bullet, date(2024, 3, 25)) == (date(2024, 3, 25),)
