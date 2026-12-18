"""Профиль разбора решений о выпуске ОИС «Атомайз» (`ois_atomyze`).

Шаблон восстановлен по реальным PDF (декабрь 2026): «РЕШЕНИЕ О ВЫПУСКЕ
ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № N (ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ
ДЕНЕЖНЫЕ ТРЕБОВАНИЯ)», 14–21 страница. Структура документа одинакова у всех
выпусков:

* раздел 2 «Сведения об Эмитенте» — таблица «Полное наименование на русском
  языке / Сокращенное наименование на русском языке / Адрес регистрации /
  ОГРН / Дата государственной регистрации»; **ИНН эмитента в таблице нет** —
  он восстанавливается по ОГРН из ГИР БО ФНС (`scripts.sync_issuers`);
* раздел 3 «Сведения об Операторе» — **ООО «АТОМАЙЗ»** (ОГРН 1207700427714):
  реквизиты оператора в реквизиты эмитента попадать не должны, иначе карточка
  эмитента и матчинг MOEX поедут по платформе;
* раздел 4 — параметры выпуска: 4.2 «Количество выпускаемых ЦФА»,
  4.3 «Номинальная стоимость одного ЦФА», 4.4 «Плановая дата погашения ЦФА»,
  4.5.2.1 «Процентная ставка – N% годовых» и таблица «Номер процентного
  периода / Дата начала процентного периода / Дата окончания процентного
  периода»;
* разделы 7–8 — обеспечение (поручительство) и ответственность эмитента.

Особенности записи, под которые написаны правила:

* количество — «4.2. Количество выпускаемых ЦФА 300 000 ЦФА.»;
* номинал — «4.3. Номинальная стоимость одного ЦФА 1 000 рублей РФ.»;
* даты — только по-русски: «09 июня 2027 г.» (числовые ``dd.mm.yyyy``
  встречаются лишь в таблице процентных периодов);
* ставка — «Процентная ставка – 19.5% годовых» / «– 13,7% годовых» (тире,
  точка или запятая в дробной части);
* график — таблица процентных периодов, где **первая строка начинается со
  слов** «Дата признания выпуска завершенным» (даты начала у неё нет), поэтому
  дата выплаты первого периода добавляется отдельно; у «однопериодных»
  выпусков таблицы нет вовсе — «Количество процентных периодов - 1» и
  «Выплата Дополнительного дохода – в Дату погашения ЦФА» дают bullet-выплату;
* даты размещения в PDF нет: её публикует каталог ОИС, профиль её не
  додумывает (профиль возвращает ``None``, значение подставит
  :func:`extraction.service.with_catalog_defaults`);
* структурные выпуски (доход привязан к цене золота, курсу или индексу) и
  документы без явной ставки/графика сознательно **не** разбираются: числа не
  выдумываются, выпуск остаётся ``needs_extraction``.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import ClassVar

from domain.types import CouponType
from extraction.reader import PdfDocument
from extraction.templates.common import (
    CALL_ANCHORS,
    ISSUER_CUT,
    MATURITY_LABELS,
    NOMINAL_LABELS,
    PLACEMENT_LABELS,
    SCHEDULE_STOP,
    BaseTermsProfile,
    bounded_block,
    clean_numbering,
    first_any_date,
    index_of_any,
    issuer_inn,
    issuer_ogrn,
    parse_floater_spread,
    parse_numeric_date,
    period_pairs,
    section,
    value_after_any_label,
)
from extraction.text import flatten, parse_amount

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "atomyze_decision"

#: Раздел реквизитов эмитента (раздел 2 решения; в MINETOKEN 2.0 заголовок другой).
ISSUER_SECTION = (
    r"(?:Сведения об Эмитенте|"
    r"Сведения о лице,\s*выпускающем\s+(?:цифровые\s+финансовые\s+активы|ЦФА))"
)
ISSUER_SECTION_STOP: tuple[str, ...] = (
    r"Сведения об Операторе",
    r"Сведения об операторе",
    r"Сведения о сайте",
    r"Вид и объ[её]м прав",
)
#: Оператор ОИС — ООО «АТОМАЙЗ»: его ОГРН известен из раздела 3 каждого решения.
OPERATOR_NAME = "ООО «АТОМАЙЗ»"
OPERATOR_OGRN = "1207700427714"
OPERATOR_MARKER_RE = re.compile(r"ООО\s*«АТОМАЙЗ»|«АТОМАЙЗ»", re.IGNORECASE)

NAME: tuple[str, ...] = (
    r"Полное наименование на\s+русском языке",
    r"Полное наименование",
)
SHORT_NAME: tuple[str, ...] = (
    r"Сокращенное наименование на\s+русском языке",
    r"Сокращ[её]нное наименование на\s+русском языке",
    r"Сокращенное наименование",
)

NOMINAL: tuple[str, ...] = (
    r"4\.3\.\s*Номинальная стоимость одного ЦФА",
    r"фиксированную номинальную стоимость в размере",
    r"Номинальная стоимость одного ЦФА(?!\s+в соответствии с п\.)",
    *NOMINAL_LABELS,
)

QUANTITY: tuple[str, ...] = (
    r"4\.2\.\s*Количество выпускаемых ЦФА",
    r"Количество выпускаемых ЦФА\s*[:\-–—]?\s*(?=\d)",
)

PLACEMENT: tuple[str, ...] = (
    r"Дата и время начала размещения",
    r"Дата начала размещения",
    r"Начало размещения",
    *PLACEMENT_LABELS,
)

MATURITY: tuple[str, ...] = (
    r"4\.4\.\s*Плановая дата погашения ЦФА",
    r"Плановая дата погашения ЦФА",
    *MATURITY_LABELS,
)

#: «Процентная ставка – 19.5% годовых», «Процентная ставка - 13,7% годовых».
RATE_DASH_RE = re.compile(
    r"Процентн\w*\s+ставк\w*\s*[–—−-]\s*(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
#: «Процентная ставка: 16% годовых» — вариант без тире.
RATE_PERCENT_RE = re.compile(
    r"Процентн\w*\s+ставк\w*[^.%]{0,30}?(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
#: Старый шаблон NDM: «размер процентной ставки в процентах годовых, равный 28 (двадцать восемь)».
RATE_EQUAL_RE = re.compile(
    r"процентн\w*\s+ставк\w*[^.]{0,80}?равн\w*\s+(\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)

#: Заголовок таблицы процентных периодов (новый и старый шаблоны NDM).
SCHEDULE_ANCHOR = (
    r"(?:Даты начала и окончания процентных периодов|"
    r"Дата начала процентного периода\s+Дата окончания процентного периода)"
)
#: Первая строка таблицы: «1 Дата признания выпуска завершенным 10.01.2027».
FIRST_PERIOD_END_RE = re.compile(
    r"1\s+Дата признания выпуска[^0-9]{0,40}(\d{2}\.\d{2}\.\d{4})",
    re.IGNORECASE,
)
#: Один процентный период — выплата в дату погашения.
SINGLE_PERIOD_RE = re.compile(r"Количество процентных периодов\s*[-–—:]?\s*1(?!\d)", re.IGNORECASE)
#: Однопериодный NDM без счётчика: «Процентный период – период … до даты погашения».
SINGLE_PERIOD_SPAN_RE = re.compile(
    r"Процентный период\s*[–—−-]\s*период,\s*который\s+исчисляется\s+с\s+даты"
    r"[^.]{0,160}до\s+даты\s+погашения",
    re.IGNORECASE,
)
BULLET_PATTERNS: tuple[str, ...] = (
    r"Выплата Дополнительного дохода[^.]{0,120}в Дату погашения",
    r"Начисление Дополнительного дохода[^.]{0,120}в Дату погашения",
)

#: Круг инвесторов: у площадки «квалифицированные инвесторы», а не «подпись».
QUALIFIED_POSITIVE_ATOMYZE: tuple[str, ...] = (
    r"(?<!не)квалифицированн\w*\s+инвестор",
    r"только[^.]{0,60}квалифицированн\w*\s+инвестор",
)
QUALIFIED_NEGATIVE_ATOMYZE: tuple[str, ...] = (
    r"неквалифицированн\w*\s+инвестор",
    r"Доступно неквалифицированным инвесторам",
)
#: Обеспечение: раздел 7.1 «Вид обеспечения (способ предоставляемого
#: обеспечения): Поручительство». Только эта формулировка: определение термина
#: «Поручитель» на странице терминов ещё не означает наличие поручительства.
COLLATERAL_POSITIVE_ATOMYZE: tuple[str, ...] = (
    r"Вид обеспечения[^.]{0,80}(?:Поручительство|Залог|независим\w*\s+гаранти)",
    r"Поручител\w+ обеспечива\w+ исполнение обязательств Эмитента",
)
#: Отсутствие обеспечения: раздел 7 «Обеспечение исполнения обязательств …».
COLLATERAL_NEGATIVE_ATOMYZE: tuple[str, ...] = (
    r"Обеспечение исполнения обязательств[^.]{0,80}не предусмотрен",
    r"Вид обеспечения[^.]{0,80}не предусмотрен",
)
_INN_IN_WINDOW_RE = re.compile(r"ИНН\s*:?\s*(?<!\d)(\d{12}|\d{10})(?!\d)")
_OGRN_IN_WINDOW_RE = re.compile(r"(?<!\d)(\d{13})(?!\d)")


_OPERATOR_WINDOW_STOP_RE = re.compile(
    r"Сведения о лице,\s*выпускающем|Сведения об Эмитенте",
    re.IGNORECASE,
)


def operator_requisites(document: PdfDocument) -> tuple[frozenset[str], frozenset[str]]:
    """ИНН и ОГРН **оператора** ООО «АТОМАЙЗ» из текста решения.

    Реквизиты оператора стоят сразу после его названия. Окно ограничивается
    200 символами и обрывается на начале раздела эмитента, чтобы ОГРН эмитента
    (как в ``MINETOKEN-2.0`` у ООО «Цифровые активы») не попадал в запретный список.
    """
    flat = flatten(document.joined_text())
    inns: set[str] = set()
    ogrns: set[str] = {OPERATOR_OGRN}
    for match in OPERATOR_MARKER_RE.finditer(flat):
        window = flat[match.end() : match.end() + 200]
        stop = _OPERATOR_WINDOW_STOP_RE.search(window)
        if stop is not None:
            window = window[: stop.start()]
        inns.update(_INN_IN_WINDOW_RE.findall(window))
        ogrns.update(_OGRN_IN_WINDOW_RE.findall(window))
    return frozenset(inns), frozenset(ogrns)


class AtomyzeProfile(BaseTermsProfile):
    """Правила разбора решений о выпуске ОИС «Атомайз»."""

    name: ClassVar[str] = TEMPLATE
    issuer_section: ClassVar[str] = ISSUER_SECTION
    issuer_section_stop: ClassVar[tuple[str, ...]] = ISSUER_SECTION_STOP
    #: ОГРН оператора известен заранее; ИНН оператора добавляется из текста
    #: (:func:`operator_requisites`) — в таблице эмитента ИНН нет вовсе.
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset({OPERATOR_OGRN})
    name_labels: ClassVar[tuple[str, ...]] = NAME
    short_name_labels: ClassVar[tuple[str, ...]] = SHORT_NAME
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY
    placement_labels: ClassVar[tuple[str, ...]] = PLACEMENT
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY
    qualified_positive: ClassVar[tuple[str, ...]] = QUALIFIED_POSITIVE_ATOMYZE
    qualified_negative: ClassVar[tuple[str, ...]] = QUALIFIED_NEGATIVE_ATOMYZE
    collateral_positive: ClassVar[tuple[str, ...]] = COLLATERAL_POSITIVE_ATOMYZE
    collateral_negative: ClassVar[tuple[str, ...]] = COLLATERAL_NEGATIVE_ATOMYZE
    #: Площадка пишет «по усмотрению Эмитента» (п. 4.9.2), реже — «по требованию».
    call_anchors: ClassVar[tuple[str, ...]] = (
        r"досрочн\w*\s+(?:погашени|выкуп)\w*[^.]{0,60}по усмотрению Эмитента",
        r"по усмотрению Эмитента[^.]{0,60}досрочн\w*",
        *CALL_ANCHORS,
    )

    # ------------------------------------------------------------------
    # Реквизиты эмитента
    # ------------------------------------------------------------------
    def issuer_requisites(self, document: PdfDocument) -> dict[str, str | None]:
        """Наименование, ИНН и ОГРН эмитента без реквизитов оператора ОИС."""
        section_text = section(document, self.issuer_section, self.issuer_section_stop)
        if not section_text:
            return {}
        cut = index_of_any(section_text, ISSUER_CUT)
        if cut is not None:
            section_text = section_text[:cut]
        name = value_after_any_label(section_text, self.name_labels)
        short_name = value_after_any_label(section_text, self.short_name_labels)
        operator_inn, operator_ogrn = operator_requisites(document)
        return {
            "issuer_name": (clean_numbering(name) or None) if name else None,
            "issuer_short_name": (clean_numbering(short_name) or None) if short_name else None,
            "issuer_inn": issuer_inn(section_text, forbidden=self.forbidden_inn | operator_inn),
            "issuer_ogrn": issuer_ogrn(section_text, forbidden=self.forbidden_ogrn | operator_ogrn),
        }

    # ------------------------------------------------------------------
    # Параметры выпуска
    # ------------------------------------------------------------------
    def coupon(
        self, document: PdfDocument
    ) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
        """Ставка купона: флоатер «КС ± спред» либо «Процентная ставка – N% годовых».

        Проценты вне этих формулировок (неустойка, описание рисков,
        структурированный доход от базового актива) ставкой не считаются:
        для них нет ни явной ставки, ни формулы «КС ± спред», поэтому выпуск
        останется ``needs_extraction``.
        """
        for page in document.pages:
            spread = parse_floater_spread(flatten(page.text))
            if spread is not None:
                return CouponType.FLOATER, None, spread
        for pattern in (RATE_DASH_RE, RATE_PERCENT_RE, RATE_EQUAL_RE):
            for page in document.pages:
                match = pattern.search(flatten(page.text))
                if match is None:
                    continue
                value = parse_amount(match.group(1))
                if value is not None and 0 < value <= 100:
                    return CouponType.FIXED, value, None
        return None, None, None

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """Таблица процентных периодов: дата выплаты — окончание периода.

        У первого периода нет даты начала («Дата признания выпуска
        завершенным»), поэтому пара «начало — окончание» для него не
        складывается: дата его выплаты добавляется из отдельного совпадения.
        """
        block = bounded_block(
            document,
            SCHEDULE_ANCHOR,
            stop_patterns=SCHEDULE_STOP,
            max_chars=1600,
        )
        if not block:
            return (), ()
        pairs = period_pairs(block)
        if not pairs:
            return (), ()
        payments = [end for _, end in pairs]
        first_end = FIRST_PERIOD_END_RE.search(block)
        if first_end is not None:
            parsed = parse_numeric_date(first_end.group(1))
            if parsed is not None and all(parsed < end for end in payments):
                payments.insert(0, parsed)
        return tuple(start for start, _ in pairs), tuple(payments)

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата размещения: только по подписи поля, без подстановки графика.

        Дата начала первого процентного периода у Атомайза — это дата
        признания выпуска завершенным, а не дата публикации решения; в PDF её
        нет. Выдуманное значение здесь опаснее пустого: дату размещения
        публикует каталог ОИС, и :func:`extraction.service.with_catalog_defaults`
        подставит её до валидации.
        """
        return first_any_date(document, self.placement_labels, window=200)

    def maturity(self, document: PdfDocument, payments: tuple[date, ...]) -> date | None:
        """Дата погашения по-русски: «4.4. Плановая дата погашения ЦФА 09 июня 2027 г.»."""
        value = first_any_date(document, self.maturity_labels, window=120)
        if value is None and payments:
            return payments[-1]
        return value

    def bullet_payments(self, document: PdfDocument, maturity: date) -> tuple[date, ...]:
        """Единственная выплата в дату погашения (если документ это утверждает)."""
        for page in document.pages:
            flat = flatten(page.text)
            if SINGLE_PERIOD_SPAN_RE.search(flat) is not None:
                return (maturity,)
            if SINGLE_PERIOD_RE.search(flat) is None:
                continue
            if any(re.search(pattern, flat, re.IGNORECASE) for pattern in BULLET_PATTERNS):
                return (maturity,)
        return ()


__all__ = [
    "BULLET_PATTERNS",
    "FIRST_PERIOD_END_RE",
    "ISSUER_SECTION",
    "ISSUER_SECTION_STOP",
    "MATURITY",
    "NAME",
    "NOMINAL",
    "OPERATOR_NAME",
    "OPERATOR_OGRN",
    "PLACEMENT",
    "QUALIFIED_NEGATIVE_ATOMYZE",
    "QUALIFIED_POSITIVE_ATOMYZE",
    "QUANTITY",
    "RATE_DASH_RE",
    "RATE_PERCENT_RE",
    "SCHEDULE_ANCHOR",
    "SHORT_NAME",
    "SINGLE_PERIOD_RE",
    "TEMPLATE",
    "AtomyzeProfile",
    "operator_requisites",
]
