"""Тесты профилей разбора решений о выпуске Банка Уралсиб, ВТБ Капитал Трейдинга и Лайтхауса.

Фикстуры — урезанные фрагменты **реальных** PDF трёх площадок ОИС, подключённых
на шаге 3Г-2:

* ``uralsib_decision_intliz_d42.txt`` — «РЕШЕНИE о выпуске цифровых финансовых
  активов № ИнтЛиз Д-42»: один процентный период, ставка 14,7 % годовых,
  эмитент ООО «Интерлизинг» (ОГРН 1027801531031), оператор ПАО «БАНК УРАЛСИБ»;
* ``uralsib_decision_intliz_d27.txt`` — тот же эмитент, но доход задан таблицей
  «График выплаты Процентного дохода» (6 периодов, ставка 14,5 %);
* ``vtbcapital_decision_vtb11.txt`` — «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ
  АКТИВОВ VTB11»: эмитент Банк ВТБ (ПАО), оператор ООО «ВТБ Капитал Трейдинг»,
  ставка 21,00 %, дата размещения в документе есть (19.05.2025);
* ``lighthouse_decision_gradient.txt`` — «РЕШЕНИЕ № 2 …»: эмитент ООО «НТС
  «Градиент», доход задан суммой к погашению (1 016 397,26 ₽ за 57 дней);
* ``lighthouse_decision_vtbf.txt`` — «РЕШЕНИЕ № 6 …»: эмитент ООО «ВТБ
  Факторинг», флоатер «Ключевая ставка + 0,2 %».

Проверяется: детекция шаблонов, реквизиты эмитента с отсечкой реквизитов
оператора, параметры выпуска и график, юридические оговорки с цитатами и
честный отказ от додумывания (валютные выпуски, нестандартные формулы,
неопознанная структура).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

from db.models import DfaIssue
from domain.extraction import ExtractedIssueTerms, LegalClauseCode, validate_extracted_terms
from domain.types import CouponType, ExtractionStatus
from extraction.deterministic import (
    TEMPLATE_LIGHTHOUSE,
    TEMPLATE_URALSIB,
    TEMPLATE_VTBCAPITAL,
    DeterministicPdfExtractor,
    detect_template,
    resolve_profile,
)
from extraction.reader import PdfDocument
from extraction.service import with_catalog_defaults
from extraction.templates.lighthouse import OPERATOR_OGRN as LIGHTHOUSE_OPERATOR_OGRN
from extraction.templates.lighthouse import LighthouseProfile
from extraction.templates.uralsib import OPERATOR_INN as URALSIB_OPERATOR_INN
from extraction.templates.uralsib import OPERATOR_OGRN as URALSIB_OPERATOR_OGRN
from extraction.templates.uralsib import UralsibProfile
from extraction.templates.vtbcapital import VtbcapitalProfile
from tests.pdf_helpers import (
    LIGHTHOUSE_GRADIENT,
    LIGHTHOUSE_VTBF,
    URALSIB_INTLIZ_D27,
    URALSIB_INTLIZ_D42,
    VTB_VTBFI9,
    VTBCAPITAL_VTB11,
    load_document,
)


def extract(name: str, ois_name: str) -> ExtractedIssueTerms:
    """Извлечь условия выпуска из фикстуры под конкретную площадку."""
    return DeterministicPdfExtractor().extract(load_document(name), ois_name=ois_name)


def extract_uralsib(name: str = URALSIB_INTLIZ_D42) -> ExtractedIssueTerms:
    """Условия выпуска ООО «Интерлизинг» (Банк Уралсиб)."""
    return extract(name, "Банк Уралсиб")


def extract_vtbcapital() -> ExtractedIssueTerms:
    """Условия выпуска «ЦФА ВТБ 11» (ВТБ Капитал Трейдинг)."""
    return extract(VTBCAPITAL_VTB11, "ВТБ Капитал Трейдинг")


def extract_lighthouse(name: str = LIGHTHOUSE_GRADIENT) -> ExtractedIssueTerms:
    """Условия выпуска Лайтхауса."""
    return extract(name, "Лайтхаус")


# ---------------------------------------------------------------------------
# Детекция шаблонов и выбор профиля
# ---------------------------------------------------------------------------


def test_detect_uralsib_and_lighthouse_templates() -> None:
    assert detect_template(load_document(URALSIB_INTLIZ_D42)) == TEMPLATE_URALSIB
    assert detect_template(load_document(LIGHTHOUSE_GRADIENT)) == TEMPLATE_LIGHTHOUSE
    assert UralsibProfile.name == "uralsib_decision"
    assert LighthouseProfile.name == "lighthouse_decision"


def test_vtbcapital_shares_layout_but_has_own_profile() -> None:
    """Макет ВТБ Капитал Трейдинга совпадает с ВТБ — площадку решает каталог ОИС."""
    document = load_document(VTBCAPITAL_VTB11)

    assert detect_template(document) == "vtb_decision"
    assert isinstance(resolve_profile(document, ois_name="ВТБ Капитал Трейдинг"), VtbcapitalProfile)
    assert resolve_profile(document, ois_name="ВТБ Капитал Трейдинг").name == TEMPLATE_VTBCAPITAL
    # Решение самого ОИС «ВТБ» тем же документом разбирается профилем ВТБ.
    assert resolve_profile(document, ois_name="ВТБ").name == "vtb_decision"


# ---------------------------------------------------------------------------
# Банк Уралсиб
# ---------------------------------------------------------------------------


def test_uralsib_issuer_is_not_operator() -> None:
    """Эмитент — ООО «Интерлизинг», а не оператор ПАО «БАНК УРАЛСИБ»."""
    terms = validate_extracted_terms(extract_uralsib()).terms

    assert terms.issuer_name == "Общество с ограниченной ответственностью «Интерлизинг»"
    assert terms.issuer_short_name == "ООО «Интерлизинг»"
    assert terms.issuer_ogrn == "1027801531031"
    assert terms.issuer_ogrn != URALSIB_OPERATOR_OGRN
    # ИНН в решении не публикуется — восстанавливается из ГИР БО ФНС по ОГРН.
    assert terms.issuer_inn is None


def test_uralsib_operator_requisites_cut_in_synthetic_document() -> None:
    """ОГРН оператора, попавший в раздел эмитента, отбрасывается."""
    document = PdfDocument.from_text_pages(
        [
            "2.\nСВЕДЕНИЯ О ЛИЦЕ, ВЫПУСКАЮЩЕМ ЦФА (ЭМИТЕНТЕ)\n"
            "Полное наименование на русском языке\n"
            "Общество с ограниченной ответственностью «Тестовый эмитент»\n"
            "Сокращенное наименование на русском языке\nООО «Тестовый эмитент»\n"
            "Адрес\n119048, г. Москва\n"
            f"ОГРН\n{URALSIB_OPERATOR_OGRN}\n"
            f"ИНН\n{URALSIB_OPERATOR_INN}\n"
            "Сайт Эмитента\nпример.рф"
        ]
    )

    requisites = UralsibProfile().issuer_requisites(document)

    assert requisites["issuer_ogrn"] is None
    assert requisites["issuer_inn"] is None
    assert (
        requisites["issuer_name"] == "Общество с ограниченной ответственностью «Тестовый эмитент»"
    )


def test_uralsib_keeps_own_requisites_when_issuer_is_the_bank() -> None:
    """Если эмитентом выступает сам Банк Уралсиб, его реквизиты не отсекаются."""
    document = PdfDocument.from_text_pages(
        [
            "2.\nСВЕДЕНИЯ О ЛИЦЕ, ВЫПУСКАЮЩЕМ ЦФА (ЭМИТЕНТЕ)\n"
            "Полное наименование на русском языке\n"
            "Публичное акционерное общество «БАНК УРАЛСИБ»\n"
            "Сокращенное наименование на русском языке\nПАО «БАНК УРАЛСИБ»\n"
            "Адрес\n119048, г. Москва, ул. Ефремова, д. 8\n"
            f"ОГРН\n{URALSIB_OPERATOR_OGRN}\n"
            "Сайт Эмитента\nuralsib.ru"
        ]
    )

    requisites = UralsibProfile().issuer_requisites(document)

    assert requisites["issuer_ogrn"] == URALSIB_OPERATOR_OGRN
    assert requisites["issuer_name"] == "Публичное акционерное общество «БАНК УРАЛСИБ»"


def test_uralsib_single_period_terms() -> None:
    terms = validate_extracted_terms(extract_uralsib()).terms

    assert terms.source_template == TEMPLATE_URALSIB
    assert terms.nominal == Decimal("1000.00")
    assert terms.quantity == 50_000
    assert terms.issue_volume == Decimal("50000000.00")  # quantity × nominal
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate == Decimal("14.7000")
    assert terms.placement_date == date(2026, 12, 10)
    assert terms.maturity_date == date(2027, 6, 9)
    # Один процентный период — единственная выплата в дату погашения.
    assert terms.payment_dates == (date(2027, 6, 9),)


def test_uralsib_single_period_verdict_is_complete() -> None:
    verdict = validate_extracted_terms(extract_uralsib())

    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.note_codes() == ("terms_complete",)


def test_uralsib_table_schedule_terms() -> None:
    """Табличный вариант: ставка из колонки «СТАВКА В % ГОДОВЫХ»."""
    terms = validate_extracted_terms(extract_uralsib(URALSIB_INTLIZ_D27)).terms

    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate == Decimal("14.5000")
    assert terms.maturity_date == date(2027, 5, 24)
    assert len(terms.payment_dates) == 6
    assert terms.payment_dates[0] == date(2026, 12, 15)
    # Последняя выплата графика совпадает с датой погашения — график полный.
    assert terms.payment_dates[-1] == terms.maturity_date
    assert terms.placement_date == date(2026, 11, 23)


def test_uralsib_legal_clauses() -> None:
    terms = validate_extracted_terms(extract_uralsib()).terms

    collateral = terms.clause(LegalClauseCode.COLLATERAL_OR_GUARANTEE)
    assert collateral is not None and collateral.detected is False
    assert collateral.quote is not None and "Не предусмотрено" in collateral.quote

    default = terms.clause(LegalClauseCode.DEFAULT_TERMS)
    assert default is not None and default.detected is True
    assert default.quote is not None
    assert 100 <= len(default.quote) <= 400

    # Досрочного погашения по инициативе инвестора в решении нет.
    assert terms.detected(LegalClauseCode.PUT_OPTION) is None


# ---------------------------------------------------------------------------
# ВТБ Капитал Трейдинг
# ---------------------------------------------------------------------------


def test_vtbcapital_issuer_is_vtb_bank_not_operator() -> None:
    terms = validate_extracted_terms(extract_vtbcapital()).terms

    assert terms.issuer_name == "Банк ВТБ (ПАО)"
    assert terms.issuer_ogrn == "1027739609391"
    assert terms.issuer_ogrn != "1107746692822"  # ОГРН ВТБ Капитал Трейдинга
    assert terms.issuer_inn is None


def test_vtbcapital_terms_and_placement_from_pdf() -> None:
    terms = validate_extracted_terms(extract_vtbcapital()).terms

    assert terms.source_template == TEMPLATE_VTBCAPITAL
    assert terms.nominal == Decimal("6000000000")
    assert terms.quantity == 1
    assert terms.coupon_type is CouponType.FIXED
    assert terms.coupon_rate == Decimal("21.0000")
    assert terms.placement_date == date(2025, 5, 19)  # «Дата начала приема Заявок»
    assert terms.maturity_date == date(2025, 6, 19)
    assert terms.payment_dates == (date(2025, 6, 19),)


def test_vtbcapital_placement_defaults_from_catalog() -> None:
    """Если даты размещения в PDF нет, её подставляет каталог ОИС."""
    terms = replace(extract_vtbcapital(), placement_date=None)
    issue = DfaIssue(
        ois_name="ВТБ Капитал Трейдинг",
        external_id="VTB11",
        title="ЦФА ВТБ 11",
        placement_date=date(2025, 5, 16),
    )

    merged = with_catalog_defaults(terms, issue)
    verdict = validate_extracted_terms(merged)

    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.terms.placement_date == date(2025, 5, 16)


def test_vtbcapital_legal_clauses() -> None:
    terms = validate_extracted_terms(extract_vtbcapital()).terms

    # В решении «ЦФА ВТБ 11» раздела о выкупе нет — оговорка не выдумывается.
    assert terms.detected(LegalClauseCode.CALL_OPTION) is None

    collateral = terms.clause(LegalClauseCode.COLLATERAL_OR_GUARANTEE)
    assert collateral is not None and collateral.detected is False

    default = terms.clause(LegalClauseCode.DEFAULT_TERMS)
    assert default is not None and default.detected is True
    for flag in terms.legal_clauses:
        assert flag.page is not None and flag.page >= 1
        assert flag.quote is not None and 100 <= len(flag.quote) <= 400


def test_vtbcapital_call_option_inherits_vtb_rules() -> None:
    """Раздел «Выкуп ЦФА Эмитентом» разбирается теми же правилами, что и у ВТБ."""
    terms = validate_extracted_terms(extract(VTB_VTBFI9, "ВТБ Капитал Трейдинг")).terms

    call = terms.clause(LegalClauseCode.CALL_OPTION)
    assert call is not None and call.detected is True
    assert call.quote is not None and "Выкуп ЦФА Эмитентом" in call.quote
    assert terms.source_template == TEMPLATE_VTBCAPITAL


# ---------------------------------------------------------------------------
# Лайтхаус
# ---------------------------------------------------------------------------


def test_lighthouse_issuer_without_operator_inn() -> None:
    """ИНН/ОГРН оператора (ООО «Лайтхаус») в реквизиты эмитента не попадают."""
    terms = validate_extracted_terms(extract_lighthouse()).terms

    assert terms.issuer_name == 'Общество с ограниченной ответственностью "НТС "Градиент"'
    assert terms.issuer_ogrn == "1027739304570"
    assert terms.issuer_ogrn != LIGHTHOUSE_OPERATOR_OGRN
    assert terms.issuer_inn is None


def test_lighthouse_rate_derived_from_redemption_amount() -> None:
    """Доход задан суммой к погашению — ставка выводится как эквивалентная ACT/365."""
    terms = validate_extracted_terms(extract_lighthouse()).terms

    assert terms.source_template == TEMPLATE_LIGHTHOUSE
    assert terms.nominal == Decimal("1000000")
    assert terms.quantity == 100
    assert terms.issue_volume == Decimal("100000000.00")
    assert terms.coupon_type is CouponType.FIXED
    # 16 397,26 ₽ за 57 дней от 1 000 000 ₽ → 10,5 % годовых (округление домена).
    assert terms.coupon_rate == Decimal("10.5000")
    assert terms.placement_date == date(2022, 10, 20)
    assert terms.maturity_date == date(2022, 12, 16)
    assert terms.payment_dates == (date(2022, 12, 16),)


def test_lighthouse_floater_formula() -> None:
    """«увеличенной на 0,2 % годовых Ключевой ставки» — флоатер, спред 0,2 %."""
    verdict = validate_extracted_terms(extract_lighthouse(LIGHTHOUSE_VTBF))
    terms = verdict.terms

    assert verdict.status is ExtractionStatus.COMPLETE
    assert terms.issuer_ogrn == "5087746611145"
    assert terms.nominal == Decimal("50000000")
    assert terms.quantity == 10
    assert terms.coupon_type is CouponType.FLOATER
    assert terms.coupon_rate is None
    assert terms.floater_spread == Decimal("0.2")
    assert terms.placement_date == date(2023, 6, 30)
    assert terms.maturity_date == date(2023, 7, 31)
    assert terms.payment_dates == (date(2023, 7, 31),)


def test_lighthouse_collateral_and_default_terms() -> None:
    gradient = validate_extracted_terms(extract_lighthouse()).terms
    collateral = gradient.clause(LegalClauseCode.COLLATERAL_OR_GUARANTEE)

    assert collateral is not None and collateral.detected is False
    assert collateral.quote is not None and "не осуществляется" in collateral.quote

    default = gradient.clause(LegalClauseCode.DEFAULT_TERMS)
    assert default is not None and default.detected is True
    assert default.quote is not None and "пени" in default.quote


def test_lighthouse_currency_issue_is_not_guessed() -> None:
    """Цена в юанях → номинал не подставляется, выпуск остаётся needs_extraction."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ № 4 О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ (ТОКЕНОВ) "
            "С ОПЛАТОЙ ДЕНЕЖНЫМИ СРЕДСТВАМИ от «01» декабря 2022г.\n"
            "1.1. Сведения о лице, выпускающем ЦФА: 1.1.1. Полное наименование "
            "Пользователя, аутентифицированного в качестве лица, выпускающего "
            "цифровые финансовые активы (далее - Токены), далее – Эмитент: "
            "Акционерное Общество «МЕТРОВАГОНМАШ».\n"
            "1.1.3. Сведения о государственной регистрации лица, выпускающего "
            "цифровые финансовые активы: ОГРН Эмитента: 1025003520310, сведения "
            "о бенефициарном владельце: Российская Федерация.\n"
            "1.2.2. Количество выпускаемых цифровых финансовых активов: 1000 Токенов.\n"
            "1.2.3. Цена приобретения цифровых финансовых активов при их выпуске "
            "составляет: 58 000 (Пятьдесят восемь тысяч) китайских юаней за "
            "1 (один) Токен.\n"
            "1.3.1. Объем прав, удостоверяемых цифровыми финансовыми активами "
            "(размер денежного требования, удостоверяемого одним цифровым "
            "финансовым активом (1 (один) Токен), подлежащим погашению): "
            "58 121,64 (Пятьдесят восемь тысяч сто двадцать один) юаней 64 фэней.\n"
            "1.4.3. Датой начала размещения выпускаемых цифровых финансовых "
            "активов «01» декабря 2022 г. (дата выпуска)."
        ]
    )

    verdict = validate_extracted_terms(extract_lighthouse_document(document))

    assert verdict.status is ExtractionStatus.NEEDS_EXTRACTION
    assert verdict.terms.nominal is None
    assert verdict.terms.coupon_type is None
    assert "missing_nominal" in verdict.note_codes()
    assert verdict.terms.issuer_ogrn == "1025003520310"


def extract_lighthouse_document(document: PdfDocument) -> ExtractedIssueTerms:
    """Извлечь условия Лайтхауса из синтетического документа."""
    return DeterministicPdfExtractor().extract(document, ois_name="Лайтхаус")


def test_lighthouse_structured_income_is_not_invented() -> None:
    """Доход привязан к индексу без явной ставки — ставка не выдумывается."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ № 12 О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ (ТОКЕНОВ) "
            "С ОПЛАТОЙ ДЕНЕЖНЫМИ СРЕДСТВАМИ от «10» января 2024 г.\n"
            "1.1.1. Полное наименование Пользователя, далее – Эмитент: "
            "Общество с ограниченной ответственностью «Тест».\n"
            "1.1.3. Сведения о государственной регистрации: ОГРН Эмитента: 1027739304570.\n"
            "1.2.2. Количество выпускаемых Токенов: 10 (десять) Токенов.\n"
            "1.2.3. Цена приобретения Токенов при их выпуске составляет: "
            "100 000 руб. (сто тысяч) за 1 (один) Токен.\n"
            "1.3.1. Доход определяется изменением значения Индекса Московской "
            "Биржи за период с даты выпуска по дату погашения.\n"
            "1.4.3. Датой начала размещения выпускаемых Токенов считается "
            "«10» января 2024 г. (далее – «Дата выпуска»)."
        ]
    )

    verdict = validate_extracted_terms(extract_lighthouse_document(document))

    assert verdict.status is ExtractionStatus.NEEDS_EXTRACTION
    assert verdict.terms.coupon_type is None
    assert verdict.terms.coupon_rate is None
    assert "missing_coupon_type" in verdict.note_codes()


def test_unrecognized_structure_keeps_needs_extraction() -> None:
    """Незнакомая структура: ничего не выдумываем, включая дату погашения."""
    document = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ (ТОКЕНОВ) № 10\n"
            "ООО «МС-Групп». Поручитель 1 ООО «Машины сладостей».\n"
            "Дата погашения ЦФА – дата погашения, указанная в пп. 5.2 Решения, "
            "12.05.2026."
        ]
    )

    verdict = validate_extracted_terms(extract_lighthouse_document(document))

    assert verdict.status is ExtractionStatus.NEEDS_EXTRACTION
    assert verdict.terms.nominal is None
    assert verdict.terms.maturity_date is None
    assert verdict.terms.issuer_name is None
    assert {"missing_nominal", "missing_placement_date", "missing_coupon_type"} <= set(
        verdict.note_codes()
    )
