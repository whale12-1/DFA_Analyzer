"""Тесты профиля разбора решений о выпуске ОИС «Атомайз».

Фикстуры — урезанные фрагменты **реальных** PDF `atomyze.ru` (декабрь 2026):
решение ООО «АНТТЕК» (6 процентных периодов, ставка 19.5 %, поручительство)
и решение АО «ТБАНК» (один период на 547 дней, ставка 16 %, без обеспечения).
Проверяется то, чего нет в каталоге ОИС: реквизиты эмитента без реквизитов
оператора ООО «АТОМАЙЗ», ставка, русские даты, график выплат (включая первый
период без даты начала) и юридические оговорки с цитатой.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from db.models import DfaIssue
from domain.extraction import ExtractedIssueTerms, LegalClauseCode, validate_extracted_terms
from domain.types import CouponType, ExtractionStatus
from extraction.deterministic import DeterministicPdfExtractor, detect_template, resolve_profile
from extraction.reader import PdfDocument
from extraction.service import with_catalog_defaults
from extraction.templates import SLUG_TO_OIS_NAME, ois_names_for_slugs
from extraction.templates.atomyze import OPERATOR_OGRN as ATOMYZE_OPERATOR_OGRN
from extraction.templates.atomyze import AtomyzeProfile, operator_requisites
from tests.pdf_helpers import ATOMYZE_ANTTEK, ATOMYZE_TBANK, load_document


def extract(name: str, *, ois_name: str | None = "Атомайз") -> ExtractedIssueTerms:
    """Извлечь условия из фикстуры профилем Атомайза."""
    return DeterministicPdfExtractor().extract(load_document(name), ois_name=ois_name)


def test_detect_template_by_title() -> None:
    assert detect_template(load_document(ATOMYZE_ANTTEK)) == "atomyze_decision"
    assert detect_template(load_document(ATOMYZE_TBANK)) == "atomyze_decision"
    assert AtomyzeProfile.name == "atomyze_decision"
    assert load_document(ATOMYZE_ANTTEK).page_count >= 6


def test_profile_resolved_by_ois_and_slug() -> None:
    profile = resolve_profile(load_document(ATOMYZE_ANTTEK), ois_name="Атомайз")
    assert isinstance(profile, AtomyzeProfile)
    assert SLUG_TO_OIS_NAME["atomyze"] == "Атомайз"
    assert ois_names_for_slugs("atomyze") == ("Атомайз",)
    # Без подсказки площадки профиль находится по шаблону документа.
    assert isinstance(resolve_profile(load_document(ATOMYZE_ANTTEK)), AtomyzeProfile)


def test_source_template_is_reported() -> None:
    assert extract(ATOMYZE_ANTTEK).source_template == "atomyze_decision"


def test_issuer_requisites_ignore_operator() -> None:
    terms = validate_extracted_terms(extract(ATOMYZE_ANTTEK)).terms

    assert terms.issuer_name == "ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ «АНТТЕК»"
    assert terms.issuer_short_name == "ООО «АНТТЕК»"
    assert terms.issuer_ogrn == "5137746177883"
    # ИНН эмитента в таблице раздела 2 не публикуется: он восстанавливается
    # из ГИР БО ФНС по ОГРН (`scripts.sync_issuers`).
    assert terms.issuer_inn is None
    assert terms.issuer_ogrn != ATOMYZE_OPERATOR_OGRN


def test_operator_requisites_are_detected_in_text() -> None:
    _, operator_ogrns = operator_requisites(load_document(ATOMYZE_ANTTEK))

    assert ATOMYZE_OPERATOR_OGRN in operator_ogrns
    assert "5137746177883" not in operator_ogrns


def test_issuer_requisites_never_take_operator_numbers() -> None:
    """Даже если раздел оператора не отделён заголовком, его реквизиты — мимо."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № 7 "
            "(ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ ДЕНЕЖНЫЕ ТРЕБОВАНИЯ) ООО «ТЕСТ-ЭМИТЕНТ»",
            "2. Сведения об Эмитенте Полное наименование ООО «ТЕСТ-ЭМИТЕНТ» "
            "ОГРН 5137746177883 "
            "3. Оператор платформы ООО «АТОМАЙЗ» ИНН 9702005243 "
            "ОГРН 1207700427714 Сайт https://atomyze.ru",
        ]
    )

    terms = AtomyzeProfile().extract(document)

    assert terms.issuer_ogrn == "5137746177883"
    assert terms.issuer_inn is None


def test_nominal_quantity_and_fixed_rate() -> None:
    terms = validate_extracted_terms(extract(ATOMYZE_ANTTEK)).terms

    assert terms.nominal == Decimal("1000")
    assert terms.quantity == 300_000
    assert terms.issue_volume == Decimal("300000000.00")  # quantity × nominal
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate is not None and terms.coupon_rate == Decimal("19.50")
    assert terms.placement_price_percent == Decimal("100")


def test_schedule_keeps_first_period_without_start_date() -> None:
    """У первого периода нет даты начала — дата выплаты всё равно попадает."""
    terms = validate_extracted_terms(extract(ATOMYZE_ANTTEK)).terms

    assert terms.maturity_date == date(2027, 6, 9)
    assert len(terms.payment_dates) == 6
    assert terms.payment_dates[0] == date(2027, 1, 10)
    assert terms.payment_dates[-1] == terms.maturity_date


def test_maturity_is_parsed_from_russian_date() -> None:
    terms = validate_extracted_terms(extract(ATOMYZE_TBANK)).terms

    # «4.4. Плановая дата погашения ЦФА 13 июня 2028 г.»
    assert terms.maturity_date == date(2028, 6, 13)
    assert terms.nominal == Decimal("1000")
    assert terms.quantity == 1_000_000
    assert terms.issuer_ogrn == "1027739642281"
    assert terms.issuer_inn is None


def test_single_period_is_bullet_payment() -> None:
    """«Количество процентных периодов - 1» + выплата в дату погашения."""
    terms = validate_extracted_terms(extract(ATOMYZE_TBANK)).terms

    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate is not None and terms.coupon_rate == Decimal("16")
    assert terms.payment_dates == (date(2028, 6, 13),)
    assert terms.payment_dates[0] == terms.maturity_date


def test_placement_date_is_not_invented() -> None:
    """Даты размещения в решении Атомайза нет — её публикует каталог ОИС."""
    terms = extract(ATOMYZE_ANTTEK)
    verdict = validate_extracted_terms(terms)

    assert terms.placement_date is None
    assert verdict.status is ExtractionStatus.NEEDS_EXTRACTION
    assert verdict.note_codes() == ("missing_placement_date",)

    issue = DfaIssue(
        ois_name="Атомайз",
        external_id="NDM_ANTK-PP-FIXPRCNT-06.27-2",
        title="АНТТЕК-06.27",
        placement_date=date(2026, 12, 11),
    )
    merged = with_catalog_defaults(terms, issue)
    verdict_with_catalog = validate_extracted_terms(merged)

    assert verdict_with_catalog.status is ExtractionStatus.COMPLETE
    assert verdict_with_catalog.terms.placement_date == date(2026, 12, 11)
    assert verdict_with_catalog.terms.payment_dates[-1] == date(2027, 6, 9)


def test_legal_clauses_of_anttek_with_quotes_and_pages() -> None:
    terms = validate_extracted_terms(extract(ATOMYZE_ANTTEK)).terms

    # «4.8.2. Досрочное погашение по усмотрению Эмитента» | «Не предусмотрено.»
    # — заголовок пункта заканчивает страницу, продолжение на следующей.
    assert terms.detected(LegalClauseCode.CALL_OPTION) is False
    assert terms.detected(LegalClauseCode.PUT_OPTION) is False
    assert terms.detected(LegalClauseCode.COLLATERAL_OR_GUARANTEE) is True
    assert terms.detected(LegalClauseCode.DEFAULT_TERMS) is True

    collateral = terms.clause(LegalClauseCode.COLLATERAL_OR_GUARANTEE)
    assert collateral is not None and collateral.quote is not None
    assert "Поручительство" in collateral.quote

    # Страница заканчивается сразу после заголовка п. 4.8.2 — цитата короче
    # 150 символов просто потому, что на странице больше нет текста.
    call = terms.clause(LegalClauseCode.CALL_OPTION)
    assert call is not None and call.quote is not None
    assert call.page == 7
    assert "по усмотрению Эмитента" in call.quote

    for code in (
        LegalClauseCode.PUT_OPTION,
        LegalClauseCode.COLLATERAL_OR_GUARANTEE,
        LegalClauseCode.DEFAULT_TERMS,
    ):
        flag = terms.clause(code)
        assert flag is not None
        assert flag.quote is not None
        assert 150 <= len(flag.quote) <= 300
        assert flag.page is not None and flag.page >= 2
    assert len(call.quote) <= 300


def test_no_collateral_is_reported_as_absent() -> None:
    terms = validate_extracted_terms(extract(ATOMYZE_TBANK)).terms

    collateral = terms.clause(LegalClauseCode.COLLATERAL_OR_GUARANTEE)
    assert collateral is not None and collateral.detected is False
    assert collateral.quote is not None and "не предусмотрено" in collateral.quote.lower()
    assert terms.detected(LegalClauseCode.CALL_OPTION) is False
    assert terms.detected(LegalClauseCode.PUT_OPTION) is False
    assert terms.detected(LegalClauseCode.DEFAULT_TERMS) is True
    # Круг инвесторов в решении не оговорён — признак остаётся неизвестным.
    assert terms.is_qualified_only is None


def test_structured_issue_is_not_guessed() -> None:
    """Доход привязан к цене золота: ставки нет — числа не выдумываются."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № 12 "
            "(ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ ДЕНЕЖНЫЕ ТРЕБОВАНИЯ) ООО «ТЕСТ-ЭМИТЕНТ»",
            "4.2. Количество выпускаемых ЦФА 10 000 ЦФА. "
            "4.3. Номинальная стоимость одного ЦФА 1 000 рублей РФ. "
            "4.4. Плановая дата погашения ЦФА 10 июня 2027 г.",
            "4.5.2. Дополнительный доход выплачивается в зависимости от изменения цены "
            "Базового актива (золото). Базовый актив – золото 999,9 пробы. "
            "Выплата Дополнительного дохода – в Дату погашения ЦФА.",
        ]
    )

    terms = AtomyzeProfile().extract(document)
    verdict = validate_extracted_terms(terms)

    assert terms.nominal == Decimal("1000")
    assert terms.quantity == 10_000
    assert terms.coupon_type is None
    assert terms.coupon_rate is None
    assert verdict.status is ExtractionStatus.NEEDS_EXTRACTION
    assert "missing_coupon_type" in verdict.note_codes()


def test_floater_formula_is_recognised() -> None:
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № 13 "
            "(ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ ДЕНЕЖНЫЕ ТРЕБОВАНИЯ) ООО «ТЕСТ-ЭМИТЕНТ»",
            "4.2. Количество выпускаемых ЦФА 1 000 ЦФА. "
            "4.3. Номинальная стоимость одного ЦФА 1 000 рублей РФ. "
            "4.4. Плановая дата погашения ЦФА 10 июня 2027 г.",
            "4.5.2.1. Процентная ставка – КС + 2,5% годовых. "
            "Количество процентных периодов - 1. "
            "Выплата Дополнительного дохода – в Дату погашения ЦФА.",
        ]
    )

    terms = AtomyzeProfile().extract(document)

    assert terms.coupon_type is CouponType.FLOATER
    assert terms.coupon_rate is None
    assert terms.floater_spread == Decimal("2.5")


def test_qualified_only_is_detected_by_investor_wording() -> None:
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № 14 "
            "(ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ ДЕНЕЖНЫЕ ТРЕБОВАНИЯ) ООО «ТЕСТ-ЭМИТЕНТ»",
            "5.1. Выпуск ЦФА предназначен исключительно для квалифицированных "
            "инвесторов, признаваемых таковыми в соответствии с законодательством РФ.",
        ]
    )

    assert AtomyzeProfile().extract(document).is_qualified_only is True


def test_electronic_signature_is_not_qualified_only() -> None:
    """«Усиленная квалифицированная электронная подпись» — не круг инвесторов."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № 15 "
            "(ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ ДЕНЕЖНЫЕ ТРЕБОВАНИЯ) ООО «ТЕСТ-ЭМИТЕНТ»",
            "7.5. Условия поручительства подтверждаются подписанием Решения "
            "сертификатом усиленной квалифицированной электронной подписи.",
        ]
    )

    assert AtomyzeProfile().extract(document).is_qualified_only is None
