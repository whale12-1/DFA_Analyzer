"""Профиль разбора решений о выпуске ОИС «Сбер (Цифровые активы)» (этап 4А).

Документ — «РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ», 8–30
страниц (шаблон ``AddressedICO``). Заголовок совпадает с решениями Атомайза,
поэтому площадка определяется по маркерам текста: «Информационная система
Сбера», «Веб-портал Системы Оператора: https://dfa.sber.ru».

Структура (по реальным PDF витрины, декабрь 2026):

* раздел 1 «Сведения о лице, выпускающем ЦФА (Эмитенте)» — «Полное
  наименование Эмитента», «ОГРН Эмитента», «ИНН Эмитента»; раздел 2 —
  реквизиты **оператора** (ПАО Сбербанк), они не должны попадать в эмитента;
* п. 3.2 — сумма основного долга и дата её выплаты («Срок выплаты Суммы
  основного долга» либо «Дата выплаты Суммы основного долга» — площадка
  использует оба варианта), процентная ставка («Процентная ставка является
  фиксированной и составляет 13,70% годовых»);
* раздел 4 — количество («Максимальное количество выпускаемых ЦФА»),
  раздел 5 — цена приобретения («Цена приобретения ЦФА Инвесторами при их
  выпуске … составляет 1 000 ₽»; у корпоративных выпусков это не 1 000 ₽),
  раздел 6 — дата и время начала размещения;
* «Приложение 1» — таблица купонных периодов («Купонный период / Дата начала
  купонного периода / Дата окончания купонного периода / …»): последняя дата
  периода = дата выплаты. Дальше идут «Приложение 2» (отчётность) и
  «Приложение 3» (оферта поручителя) с ИНН и ОГРН поручителей — таблица
  обрывается на них, чтобы чужие реквизиты не попали в график.

Круг инвесторов в PDF не определяется: формулировка «только определённой
категорией лиц, например, являющимися квалифицированными инвесторами» — это
общий boilerplate, а не ограничение выпуска. Признак приходит из каталога
(``extra.qualifiedFlag``), поэтому :meth:`SberProfile.qualified` возвращает
``None`` и не включает ложное «только для квалов».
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
    PUT_ANCHORS,
    QUANTITY_LABELS,
    SCHEDULE_STOP,
    BaseTermsProfile,
    clean_numbering,
    first_any_date,
    index_of_any,
    issuer_inn,
    issuer_ogrn,
    parse_floater_spread,
    period_pairs,
    section,
    value_after_any_label,
)
from extraction.text import flatten, parse_amount

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "sber_decision"

#: Раздел реквизитов эмитента (раздел 1 решения).
ISSUER_SECTION = r"Сведения о лице,\s*выпускающем ЦФА"
ISSUER_SECTION_STOP: tuple[str, ...] = (
    r"Сведения об Операторе",
    r"Вид и объ[её]м прав",
)
#: Реквизиты оператора ОИС — ПАО Сбербанк, они не должны стать эмитентом.
OPERATOR_NAME = "ПАО Сбербанк"
OPERATOR_INN = "7707083893"
OPERATOR_OGRN = "1027700132195"

NAME: tuple[str, ...] = (r"Полное наименование\s+Эмитента",)
SHORT_NAME: tuple[str, ...] = (r"Сокращ[её]нное наименование\s+Эмитента",)

#: «ИНН Эмитента:» — общий шаблон уже поддерживает 12/10 знаков и отсечку физлиц.
_ISSUER_INN_RE = re.compile(r"ИНН\s*(?:Эмитента)?\s*:?\s*(?<!\d)(\d{12}|\d{10})(?!\d)")

NOMINAL: tuple[str, ...] = (
    r"Цена приобретения ЦФА Инвесторами(?:\s+при их выпуске)?",
    *NOMINAL_LABELS,
)
#: Таблица 4 Сбера: многострочная подпись «Максимальное количество выпускаемых ЦФА … :»
#: и две соседние ячейки на отдельных строках («1» и «100 000 000»), которые при
#: ``flatten`` склеивались в «1 100 000 000».
_QTY_MULTILINE_CELL_RE = re.compile(
    r"Максимальное\s+количество\s+выпускаемых\s+ЦФА[\s\S]{0,180}?:\s*\n\s*"
    r"(\d{1,3}(?:[ \u00a0\u2007\u202f]\d{3})*)(?:\s*\(|\s*\n)",
    re.IGNORECASE,
)
#: Маржа флоатера в шаблоне «С = KC(∆t) + S»: «Фиксированная маржа (S): 1,95 %».
_FLOATER_MARGIN_RE = re.compile(
    r"Фиксированн\w*\s+марж\w*\s*(?:\(\s*S\s*\))?\s*:?\s*([+\-\u2212\u2013\u2014])?\s*(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
QUANTITY: tuple[str, ...] = (
    r"Максимальное количество\s+выпускаемых ЦФА",
    *QUANTITY_LABELS,
)
PLACEMENT: tuple[str, ...] = (
    r"Дата и время начала размещения",
    *PLACEMENT_LABELS,
)
MATURITY: tuple[str, ...] = (
    r"Срок выплаты Суммы основного долга",
    r"Дата выплаты Суммы основного долга",
    *MATURITY_LABELS,
)

#: «Процентная ставка является фиксированной и составляет 13,70% годовых».
FIXED_RATE_RE = re.compile(
    r"Процентн\w*\s+ставк\w*[^.]{0,80}?составляет\s*(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)

#: Заголовок таблицы купонных периодов (в PDF слова могут рваться переносом).
SCHEDULE_ANCHOR = r"Дата начала\s+Купонного периода"
#: Таблица купонов обрывается на «Приложении 2» (отчётность) и «Приложении 3»
#: (оферта поручителя), а также на стандартных маркерах конца графика.
SCHEDULE_STOP_SBER: tuple[str, ...] = (
    *SCHEDULE_STOP,
    r"Приложение 2",
    r"Приложение 3",
    r"Отч[её]тность Эмитента",
)
#: Защита от «утечки» таблицы в конец документа, если стоп-маркер не найден.
MAX_SCHEDULE_CHARS = 12_000

#: Площадка пишет «по усмотрению Эмитента» / «по усмотрению Обладателя».
CALL_ANCHORS_SBER: tuple[str, ...] = (
    r"досрочн\w*\s+(?:исполнени|погашени|выкуп)\w*[^.]{0,120}по усмотрению Эмитента",
    *CALL_ANCHORS,
)
PUT_ANCHORS_SBER: tuple[str, ...] = (
    r"досрочн\w*\s+(?:исполнени|погашени|выкуп)\w*[^.]{0,120}по усмотрению Обладателя",
    *PUT_ANCHORS,
)


def issuer_inn_value(section_text: str, *, forbidden: frozenset[str] = frozenset()) -> str | None:
    """ИНН эмитента из раздела 1: 10 знаков для юрлиц, 12 знаков только для ИП."""
    return issuer_inn(section_text, forbidden=forbidden)


def schedule_block(document: PdfDocument) -> str:
    """Текст таблицы купонных периодов от заголовка до стоп-маркера.

    Таблица может продолжаться на следующей странице, поэтому страницы
    склеиваются последовательно; сбор обрывается на «Приложении 2/3» и других
    маркерах конца графика.
    """
    block = ""
    for page in document.pages:
        flat = flatten(page.text)
        if not block:
            header = re.search(SCHEDULE_ANCHOR, flat, re.IGNORECASE)
            if header is None:
                continue
            block = flat[header.end() :]
        else:
            block = f"{block} {flat}"
        stop = index_of_any(block, SCHEDULE_STOP_SBER)
        if stop is not None:
            return block[:stop]
        if len(block) > MAX_SCHEDULE_CHARS:
            break
    return block


class SberProfile(BaseTermsProfile):
    """Правила разбора решений о выпуске витрины «Сбер (Цифровые активы)»."""

    name: ClassVar[str] = TEMPLATE
    issuer_section: ClassVar[str] = ISSUER_SECTION
    issuer_section_stop: ClassVar[tuple[str, ...]] = ISSUER_SECTION_STOP
    #: ИНН/ОГРН оператора известны заранее: в разделе 1 их быть не должно.
    forbidden_inn: ClassVar[frozenset[str]] = frozenset({OPERATOR_INN})
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset({OPERATOR_OGRN})
    name_labels: ClassVar[tuple[str, ...]] = NAME
    short_name_labels: ClassVar[tuple[str, ...]] = SHORT_NAME
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY
    placement_labels: ClassVar[tuple[str, ...]] = PLACEMENT
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY
    call_anchors: ClassVar[tuple[str, ...]] = CALL_ANCHORS_SBER
    put_anchors: ClassVar[tuple[str, ...]] = PUT_ANCHORS_SBER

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
        return {
            "issuer_name": (clean_numbering(name) or None) if name else None,
            "issuer_short_name": (clean_numbering(short_name) or None) if short_name else None,
            "issuer_inn": issuer_inn_value(section_text, forbidden=self.forbidden_inn),
            "issuer_ogrn": issuer_ogrn(section_text, forbidden=self.forbidden_ogrn),
        }

    # ------------------------------------------------------------------
    # Параметры выпуска
    # ------------------------------------------------------------------
    def quantity(self, document: PdfDocument) -> int | None:
        """Количество ЦФА без склейки двух соседних столбцов таблицы 4.

        В части решений Сбера в таблице 4 стоят две колонки («Количество, шт.»
        и «Сумма, руб.») без словесной расшифровки в скобках — при ``flatten``
        ``1`` и ``100 000 000`` склеиваются в ``1 100 000 000``. Чтение по
        исходному тексту страницы с сохранением переносов строк берёт значение
        первого столбца отдельно.
        """
        for page in document.pages:
            match = _QTY_MULTILINE_CELL_RE.search(page.text)
            if match is not None:
                parsed = parse_amount(match.group(1))
                if parsed is not None and parsed == parsed.to_integral_value() and parsed > 0:
                    return int(parsed)
        return super().quantity(document)

    def coupon(
        self, document: PdfDocument
    ) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
        """Тип купона: флоатер («КС ± спред» или «Фиксированная маржа (S)») либо фикс."""
        for page in document.pages:
            flat = flatten(page.text)
            spread = parse_floater_spread(flat)
            if spread is not None:
                return CouponType.FLOATER, None, spread
            margin = _FLOATER_MARGIN_RE.search(flat)
            if margin is not None:
                value = parse_amount(margin.group(2))
                if value is not None:
                    negative = margin.group(1) in ("-", "\u2212", "\u2013", "\u2014")
                    return CouponType.FLOATER, None, (-value if negative else value)
        for page in document.pages:
            match = FIXED_RATE_RE.search(flatten(page.text))
            if match is None:
                continue
            value = parse_amount(match.group(1))
            if value is not None and 0 < value <= 100:
                return CouponType.FIXED, value, None
        return None, None, None

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """Таблица купонных периодов: дата выплаты — окончание периода."""
        block = schedule_block(document)
        if not block:
            return (), ()
        pairs = period_pairs(block)
        if not pairs:
            return (), ()
        return tuple(start for start, _ in pairs), tuple(end for _, end in pairs)

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата размещения — только по подписи поля («Дата и время начала …»)."""
        return first_any_date(document, self.placement_labels, window=120)

    def qualified(self, document: PdfDocument) -> bool | None:
        """Круг инвесторов в PDF не определяется — признак приходит из каталога."""
        return None


__all__ = [
    "CALL_ANCHORS_SBER",
    "FIXED_RATE_RE",
    "ISSUER_SECTION",
    "ISSUER_SECTION_STOP",
    "MATURITY",
    "MAX_SCHEDULE_CHARS",
    "NAME",
    "NOMINAL",
    "OPERATOR_INN",
    "OPERATOR_NAME",
    "OPERATOR_OGRN",
    "PLACEMENT",
    "PUT_ANCHORS_SBER",
    "QUANTITY",
    "SCHEDULE_ANCHOR",
    "SCHEDULE_STOP_SBER",
    "SHORT_NAME",
    "TEMPLATE",
    "SberProfile",
    "issuer_inn_value",
    "schedule_block",
]
