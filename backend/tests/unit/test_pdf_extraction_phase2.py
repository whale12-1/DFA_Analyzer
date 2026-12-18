"""Unit-тесты правил детерминированного экстрактора Фазы 2 (`EXTRACTOR_VERSION = "2"`).

Покрывают общие фиксы и реальные анонимизированные фрагменты решений ОИС:

* 12/10-значный ИНН с приоритетом 12 знаков и защитой от ИНН подписанта-физлица;
* ``SCHEDULE_HEADERS`` без ложного срабатывания на глоссарий стр. 2 (ЦФА Хаб);
* ``TERM_DAYS_RE`` в ед.ч. («календарный день») и bullet-выплаты ЦФА Хаб;
* 4-колоночный раздел 9.2 ЦФА Хаб (``Момент исполнения``);
* А-Токен: табличный/текстовый номинал, Hardcap vs Softcap, дефисные переносы,
  русские даты в графике и флоатер ``ПВ%i``;
* Токеон: очистка штампа ЭДО Диадок, обрезка хвоста дат после ``maturity``,
  таблица «Выплата по графику» и текстовый ежемесячный график;
* Сбер: номинал без «при их выпуске», маржа флоатера ``S``, защита от склейки
  столбцов количества в таблице 4;
* СПБ Биржа: флоатер словами и суффикс «г.» в парах дат;
* Атомайз NDM: однопериодный bullet и старый шаблон (ставка без ``%``);
* Уралсиб: флоатер и компактная таблица «Ставка P, % годовых»;
* Мастерчейн: отсечка формулы ``T(1) – Дата начала размещения`` и периоды через дефис.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from domain.extraction import validate_extracted_terms
from domain.types import CouponType, ExtractionStatus
from extraction.reader import PdfDocument
from extraction.service import EXTRACTOR_VERSION
from extraction.templates.atoken import AtokenProfile
from extraction.templates.atomyze import AtomyzeProfile
from extraction.templates.cfahub import CfahubProfile
from extraction.templates.common import (
    issuer_inn,
    parse_floater_spread,
    period_pairs,
    quantity_from_labels,
    term_days,
    value_after_any_label,
)
from extraction.templates.masterchain import MasterchainProfile
from extraction.templates.sber import SberProfile
from extraction.templates.spbexchange import SpbexchangeProfile
from extraction.templates.tokeon import TokeonProfile, TokeonSpecialProfile
from extraction.templates.uralsib import UralsibProfile


def test_extractor_version_is_bumped_to_v2() -> None:
    assert int(EXTRACTOR_VERSION) >= 2


def test_issuer_inn_prefers_12_digits_only_for_individual_entrepreneur() -> None:
    # ИП (12-значный ИНН, ОГРНИП из 15 цифр) — принимаем полностью, без обрезки.
    ip_section = (
        "Индивидуальный предприниматель Иванов Иван Иванович. "
        "ИНН Эмитента: 633007517889 ОГРНИП 318631300000001"
    )
    assert issuer_inn(ip_section) == "633007517889"

    # Юрлицо (ООО + 13-значный ОГРН): 12-значный ИНН принадлежит директору — отбрасываем.
    llc_with_director = (
        "Полное наименование: ООО «ФИНТЭК». ОГРН 1183328005960. "
        "Генеральный директор Петров П.П. (ИНН 332711827504)."
    )
    assert issuer_inn(llc_with_director) is None

    # Юрлицо с собственным 10-значным ИНН рядом с 12-значным ИНН подписанта.
    llc_with_both = "АО «ТЕСТ». ОГРН 1027700140753. ИНН 7712002554. Директор ИНН 773400538321."
    assert issuer_inn(llc_with_both) == "7712002554"


def test_name_stop_cuts_leaked_registration_columns() -> None:
    section_text = (
        "Сокращенное наименование ООО «Карбон Зиро» "
        "Дата государственной регистрации 02.03.2022 "
        "Наименование регистрирующего органа МИФНС № 46 по г. Москве"
    )
    extracted = value_after_any_label(section_text, (r"Сокращенное наименование",))
    assert extracted == "ООО «Карбон Зиро»"


def test_term_days_supports_singular_and_parenthesized_forms() -> None:
    singular = PdfDocument.from_text_pages(["4.10. Период обращения: 121 календарный день."])
    plural = PdfDocument.from_text_pages(["4.10. Период обращения: 365 календарных дней."])
    parens = PdfDocument.from_text_pages(["Период обращения: 90 (девяносто) календарных дней."])
    assert term_days(singular) == 121
    assert term_days(plural) == 365
    assert term_days(parens) == 90


def test_cfahub_ignores_glossary_and_parses_4col_section_92() -> None:
    doc = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № 36. "
            "«Купонный период» период времени, определяемый в соответствии с разделом 9. "
            "Федеральный закон от 31.07.2020 N 259-ФЗ и от 06.04.2011 N 63-ФЗ.",
            "2. Сведения об Эмитенте "
            "Полное наименование: ООО «ТЕСТ». ОГРН 1255000000122. "
            "5.1. Общее количество выпускаемых ЦФА: 100 000 ЦФА. "
            "5.4. Цена приобретения 1 (одного) ЦФА: 1 000 российских рублей. "
            "5.6. Дата и время начала размещения выпускаемых ЦФА: 28.09.2026 15:00. "
            "8.2. I = Nom × 16,5% / 365 × 86.",
            "9.2. В отношении Купонного периода установлены следующие даты начала и окончания "
            "Купонного периода, Момент фиксации и Момент исполнения: "
            "1 06.10.2026 30.12.2026 29.12.2026 15:00 30.12.2026 15:00 "
            "10. Исполнение обязательств, удостоверенных ЦФА.",
        ]
    )
    verdict = validate_extracted_terms(CfahubProfile().extract(doc))
    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.terms.placement_date == date(2026, 9, 28)
    assert verdict.terms.maturity_date == date(2026, 12, 30)
    assert verdict.terms.payment_dates == (date(2026, 12, 30),)


def test_cfahub_ozon_singular_day_bullet() -> None:
    doc = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № 231. "
            "4.2. Максимальное количество ЦФА: 4 000 000 ЦФА. "
            "4.4. Цена приобретения: 1 000,00 российских рублей. "
            "4.6. Доходность: 16 %. "
            "4.7. Плановая дата выплаты: 121 календарный день с Даты покупки, до 24:00. "
            "4.8. Дата и время начала размещения: 27.11.2026 00:01. "
            "4.10. Период обращения: 121 календарный день."
        ]
    )
    terms = CfahubProfile().extract(doc)
    verdict = validate_extracted_terms(terms)
    assert verdict.status is ExtractionStatus.COMPLETE
    assert terms.maturity_date == date(2027, 3, 28)
    assert terms.payment_dates == (date(2027, 3, 28),)


def test_atoken_hardcap_priority_table_nominal_ru_dates_and_pv_floater() -> None:
    doc = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ № TEST-1 О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ "
            "(цифровых прав, удостоверяющих денежные требования). "
            "2.4. Цена приобретения ЦФА при их выпуске "
            "Цена приобретения за 1 (Одну) штуку ЦФА является фиксированной и составляет: "
            "Валюта 1 000,00 Одна тысяча 00/100 российских рублей. "
            "2.5. Минимальное значение (Softcap) "
            "Минимальное количество выпускаемых ЦФА 1 000 штук.",
            "2.6. Максимальное значение (Hardcap) "
            "Предельное (максимальное) 500 000 Пятьсот тысяч штук количество выпускаемых ЦФА "
            "Предельная (максимальная) сумма денежных средств 500 000 000,00 рублей. "
            "2.7. Дата начала размещения ЦФА: 25 сентября 2026 г. с 10:00 часов.",
            "ПВ%i = ∑КCi / T + 3,6%, где ПВ%i - размер процентной ставки. "
            "График Периодических выплат (выплаты) по ЦФА: "
            "Дата начала расчетного периода Дата окон- чания рас- четного пе- риода "
            "1 25 сентября 2026 г. 26 октября 2026 г. 31 26 октября 2026 г. "
            "2 26 октября 2026 г. 25 ноября 2026 г. 30 25 ноября 2026 г. "
            "Расчет суммы Дополнительного дохода осуществляется по формуле.",
        ]
    )
    verdict = validate_extracted_terms(AtokenProfile().extract(doc))
    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.terms.nominal == Decimal("1000.00")
    assert verdict.terms.quantity == 500_000
    assert verdict.terms.issue_volume == Decimal("500000000.00")
    assert verdict.terms.coupon_type is CouponType.FLOATER
    assert verdict.terms.floater_spread == Decimal("3.6")
    assert verdict.terms.payment_dates == (date(2026, 10, 26), date(2026, 11, 25))
    assert verdict.terms.maturity_date == date(2026, 11, 25)


def test_quantity_from_labels_prefers_label_priority_over_page_order() -> None:
    doc = PdfDocument.from_text_pages(
        [
            "Количество выпускаемых ЦФА 1 000 штук.",
            "Предельное (максимальное) количество выпускаемых ЦФА 500 000 штук.",
        ]
    )
    qty = quantity_from_labels(
        doc,
        (
            r"Предельное \(максимальное\) количество выпускаемых ЦФА",
            r"Количество выпускаемых ЦФА",
        ),
    )
    assert qty == 500_000


def test_tokeon_strips_diadoc_parses_payout_table_and_monthly_text() -> None:
    diadoc_doc = PdfDocument.from_text_pages(
        [
            "Дата погашения 13:00 Передан через Диадок 17.12.2026 00:01 GMT+03:00; 0cdeee3b-1234 "
            "Плановая дата погашения выпущенных Цифровых прав – 24.09.2027. "
            "Цена приобретения цифрового права при выпуске равна 1 000 рублей. "
            "Предельное количество выпускаемых Цифровых прав 20 000. "
            "Процентная ставка равна 25% годовых."
        ]
    )
    terms = TokeonProfile().extract(diadoc_doc)
    assert terms.maturity_date == date(2027, 9, 24)

    payout_doc = PdfDocument.from_text_pages(
        [
            "2.2. Цена приобретения ЦФА при выпуске 1 000,00 ₽ "
            "2.3. Дата погашения 30.03.2026 "
            "C – процентная ставка, равная 23% годовых. "
            "Дата выплаты Время выплаты Тип платежа Размер выплаты на 1 ЦФА, ₽ "
            "30.01.2026 13:00 Выплата по графику 21,04 "
            "27.02.2026 13:00 Выплата по графику 18,41 "
            "30.03.2026 13:00 Выплата по графику 20,38 "
            "3.3. Максимальное количество ЦФА 15 000",
        ]
    )
    payout_terms = TokeonSpecialProfile().extract(payout_doc)
    assert payout_terms.payment_dates == (
        date(2026, 1, 30),
        date(2026, 2, 27),
        date(2026, 3, 30),
    )

    monthly_doc = PdfDocument.from_text_pages(
        [
            "Цена приобретения ЦФА при выпуске 10 000 ₽ "
            "2.4. Порядок осуществления периодических выплат: Периодические выплаты "
            "осуществляются в 15:00 каждое 27-е число месяца, следующего за расчетным месяцем, "
            "начиная с 27.05.2024 (первый платеж) и заканчивая 27.10.2024. "
            "2.5. Дата погашения 27.10.2024."
        ]
    )
    monthly_terms = TokeonProfile().extract(monthly_doc)
    assert len(monthly_terms.payment_dates) == 6
    assert monthly_terms.payment_dates[0] == date(2024, 5, 27)
    assert monthly_terms.payment_dates[-1] == date(2024, 10, 27)


def test_tokeon_trim_payments_keeps_prefix_ending_at_maturity() -> None:
    profile = TokeonSpecialProfile()
    trimmed = profile.trim_payments(
        date(2026, 5, 31),
        date(2027, 5, 31),
        (date(2026, 8, 31), date(2026, 11, 30), date(2027, 5, 31), date(2027, 3, 9)),
    )
    assert trimmed == (date(2026, 8, 31), date(2026, 11, 30), date(2027, 5, 31))


def test_sber_nominal_without_vypusk_margin_s_and_split_quantity_cell() -> None:
    doc = PdfDocument.from_text_pages(
        [
            "1. Сведения о лице, выпускающем ЦФА (Эмитенте) "
            "ИНН Эмитента: 3123044885 ОГРН Эмитента: 1023101677928 "
            "2. Сведения об Операторе. Информационная система Сбера.",
            "3.2. Процентная ставка (С): С = KC(∆t) + S, где "
            "Фиксированная маржа (S): 1,95 % годовых. "
            "Срок выплаты Суммы основного долга: 24.12.2026.",
            "4. Количество выпускаемых ЦФА\n"
            "Максимальное количество выпускаемых ЦФА/\n"
            "Максимальная сумма денежных средств за выпускаемые ЦФА:\n"
            "1\n"
            "100 000 000\n"
            "5. Цена приобретения ЦФА при их выпуске "
            "Цена приобретения ЦФА Инвесторами в течение периода размещения является фиксированной "
            "и составляет 100 000 000 (сто миллионов) рублей РФ за 1 (один) ЦФА. "
            "6. Дата и время начала размещения ЦФА: 25.08.2026 12:00 МСК.",
            "Дата начала Купонного периода 25.08.2026 24.12.2026 Приложение 2",
        ]
    )
    verdict = validate_extracted_terms(SberProfile().extract(doc))
    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.terms.nominal == Decimal("100000000")
    assert verdict.terms.quantity == 1
    assert verdict.terms.issue_volume == Decimal("100000000.00")
    assert verdict.terms.coupon_type is CouponType.FLOATER
    assert verdict.terms.floater_spread == Decimal("1.95")


def test_spbexchange_floater_words_and_period_pairs_with_year_suffix() -> None:
    assert parse_floater_spread("ключевой ставки Банка России, уменьшенная на 1 %") == Decimal("-1")
    assert parse_floater_spread("ключевой ставки, увеличенной на 1,5% годовых") == Decimal("1.5")

    pairs = period_pairs("1 23.08.2025 г. 22.09.2025 г. 31 2 23.09.2025 г. 23.10.2025 г. 31")
    assert pairs == (
        (date(2025, 8, 23), date(2025, 9, 22)),
        (date(2025, 9, 23), date(2025, 10, 23)),
    )

    doc = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № 1. СПБ Биржа. "
            "Номинальная стоимость ЦФА в размере 1 000 рублей. "
            "Количество выпускаемых ЦФА составляет: 10 000 штук. "
            "Дата и время начала размещения: 23.08.2025. "
            "Дата погашения ЦФА – 23.10.2025. "
            "ставка определяется как значение ключевой ставки Банка России, "
            "увеличенной на 2,5% годовых. "
            "Дата начала расчетного периода Дата окончания расчетного периода "
            "1 23.08.2025 г. 22.09.2025 г. 31 2 23.09.2025 г. 23.10.2025 г. 31"
        ]
    )
    verdict = validate_extracted_terms(SpbexchangeProfile().extract(doc))
    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.terms.coupon_type is CouponType.FLOATER
    assert verdict.terms.floater_spread == Decimal("2.5")
    assert verdict.terms.payment_dates == (date(2025, 9, 22), date(2025, 10, 23))


def test_atomyze_ndm_single_period_bullet_and_rate_without_percent() -> None:
    doc = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ №1. "
            "4.2. Количество выпускаемых ЦФА 500 000 ЦФА. "
            "4.3. Номинальная стоимость одного ЦФА 1 000 рублей РФ. "
            "Дата начала размещения: 20.10.2026. "
            "4.4. Плановая дата погашения ЦФА 29 декабря 2026 г. "
            "размер процентной ставки в процентах годовых, равный 28 (двадцать восемь). "
            "Процентный период – период, который исчисляется с даты, следующей за датой "
            "признания выпуска ЦФА завершенным до даты погашения ЦФА."
        ]
    )
    verdict = validate_extracted_terms(AtomyzeProfile().extract(doc))
    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.terms.coupon_rate == Decimal("28")
    assert verdict.terms.payment_dates == (date(2026, 12, 29),)


def test_uralsib_floater_and_compact_rate_p_table() -> None:
    floater_doc = PdfDocument.from_text_pages(
        [
            "РЕШЕНИE о выпуске цифровых финансовых активов № ИнтЛиз Д-29. "
            "Цена приобретения одного ЦФА при его выпуске 1 000,00 российских рублей. "
            "Максимальное количество ЦФА 50 000. "
            "(дата начала размещения ЦФА) 23.11.2026 в 10:00. "
            "Дата погашения ЦФА 24.11.2027. "
            "Общее количество Процентных периодов составляет 1 (Один). "
            "определяется в размере среднеарифметического значения Ключевой ставки за Процентный "
            "период, увеличенной на 1,5% годовых."
        ]
    )
    floater_verdict = validate_extracted_terms(UralsibProfile().extract(floater_doc))
    assert floater_verdict.status is ExtractionStatus.COMPLETE
    assert floater_verdict.terms.coupon_type is CouponType.FLOATER
    assert floater_verdict.terms.floater_spread == Decimal("1.5")

    compact_doc = PdfDocument.from_text_pages(
        [
            "РЕШЕНИE о выпуске долговых цифровых финансовых активов № Уралсиб Д-2. "
            "4.5. Цена приобретения одного ЦФА 1000,0 российских рублей. "
            "Количество выпускаемых ЦФА: 2 500 штук. "
            "4.6. № Дата начала Процентного периода Дата выплаты "
            "Количество дней Ставка P, % годовых "
            "1 02.06.2026 03.07.2026 31 13,18 % "
            "4.7. Вид и объем обязательств."
        ]
    )
    compact_verdict = validate_extracted_terms(UralsibProfile().extract(compact_doc))
    assert compact_verdict.status is ExtractionStatus.COMPLETE
    assert compact_verdict.terms.nominal == Decimal("1000.0")
    assert compact_verdict.terms.coupon_rate == Decimal("13.18")
    assert compact_verdict.terms.placement_date == date(2026, 6, 2)
    assert compact_verdict.terms.maturity_date == date(2026, 7, 3)


def test_masterchain_ignores_formula_t1_and_parses_dash_period_pairs() -> None:
    doc = PdfDocument.from_text_pages(
        [
            "РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ. masterchain.ru. "
            "T (1) – Дата начала размещения ЦФА; T (2) – Дата погашения ЦФА. "
            "Дата погашения ЦФА Эмитент осуществляет полное исполнение обязательства 26.05.2025. "
            "Цена приобретения 1 (Одного) ЦФА составляет 500 000 000 рублей. "
            "Количество выпускаемых ЦФА, при достижении которых выпуск прекращается 1 штука. "
            "Ключевая ставка + 2,75%. "
            "4.2.2. Дата начала (включительно) и дата окончания (включительно) процентного периода "
            "1 29.11.2024-27.12.2024 29 2 28.12.2024-27.01.2025 31 "
            "3 28.01.2025-26.05.2025 119 "
            "4.3. Периодические выплаты по ЦФА выплачиваются в дату окончания. "
            "Дата начала размещения выпускаемых ЦФА "
            "путем заключения договоров об их приобретении 28.11.2024."
        ]
    )
    verdict = validate_extracted_terms(MasterchainProfile().extract(doc))
    assert verdict.status is ExtractionStatus.COMPLETE
    assert verdict.terms.placement_date == date(2024, 11, 28)
    assert verdict.terms.maturity_date == date(2025, 5, 26)
    assert verdict.terms.payment_dates == (
        date(2024, 12, 27),
        date(2025, 1, 27),
        date(2025, 5, 26),
    )
