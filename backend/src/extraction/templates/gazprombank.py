"""Профиль разбора решений о выпуске ОИС «Газпромбанк» (этап 7.2).

Документ — «РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ
(ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ ДЕНЕЖНЫЕ ТРЕБОВАНИЯ), ИСПОЛНЕНИЕ ОБЯЗАТЕЛЬСТВ ПО
КОТОРЫМ ОБЕСПЕЧИВАЕТСЯ ПОРУЧИТЕЛЬСТВОМ…» (шаблон ``gazprombank_decision``).
Заголовок пересекается с Атомайзом, поэтому площадка распознаётся по маркерам
«включающих денежные требования» / ``gazprombank.ru``.

Структура реального PDF (15.12.2026, 97 стр.):
- раздел 1 «Сведения об Эмитенте» — «Полное фирменное наименование»
  (ООО «ГПБ Финанс»), ОГРН; **ИНН эмитента не публикуется**; раздел 2 —
  реквизиты оператора «Газпромбанк» (ОГРН 1027700167110, ИНН 7744001497) —
  они не должны попасть в эмитента;
- п. 3.3 «Максимальное количество ЦФА», 3.5 «Цена приобретения 1 (Одного) ЦФА»,
  3.6 «Дата начала сбора Заявок» (числовая дата через длинную скобку),
  3.8 «Дата и время погашения ЦФА», 3.11 «Размер процентной ставки
  ``14,60 (Четырнадцать целых…) % годовых``»;
- п. 3.13 «График выплат Процентного дохода» — таблица периодов, где в строке
  подряд идут начало периода, окончание, длительность, момент фиксации и дата
  начисления; пары ``period_pairs`` дают корректные период и дату выплаты
  (дубли одной и той же даты отбрасываются).

Круг инвесторов в PDF не определяется (категория «Клиенты сегментов ВИП» —
не признак квал-инвестора), поэтому :meth:`qualified` возвращает ``None``.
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
    FLOATER_RE,
    MATURITY_LABELS,
    NAME_LABELS,
    NOMINAL_LABELS,
    PLACEMENT_LABELS,
    PUT_ANCHORS,
    QUANTITY_LABELS,
    SCHEDULE_STOP,
    SHORT_NAME_LABELS,
    BaseTermsProfile,
    index_of_any,
    parse_numeric_date,
    period_pairs,
)
from extraction.text import flatten, parse_amount

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "gazprombank_decision"

ISSUER_SECTION = r"Сведения об Эмитенте"
ISSUER_SECTION_STOP: tuple[str, ...] = (
    r"Сведения об Операторе",
    r"Сведения о ЦФА",
    r"Вид и объ[её]м прав",
)
#: Оператор ОИС — «Газпромбанк» (АО): его реквизиты не должны стать эмитентом.
OPERATOR_NAME = "«Газпромбанк» (Акционерное общество)"
OPERATOR_INN = "7744001497"
OPERATOR_OGRN = "1027700167110"

NAME: tuple[str, ...] = (r"Полное фирменное наименование", *NAME_LABELS)
SHORT_NAME: tuple[str, ...] = (
    r"Сокращ[её]нное фирменное наименование",
    *SHORT_NAME_LABELS,
)
NOMINAL: tuple[str, ...] = (
    r"Цена приобретения\s+1\s*\(Одного\)\s*ЦФА",
    *NOMINAL_LABELS,
)
QUANTITY: tuple[str, ...] = (
    r"Максимальное количество\s+ЦФА",
    *QUANTITY_LABELS,
)
PLACEMENT: tuple[str, ...] = (
    r"Дата начала сбора Заявок",
    *PLACEMENT_LABELS,
)
MATURITY: tuple[str, ...] = (
    r"Дата и время погашения ЦФА",
    *MATURITY_LABELS,
)

#: «Дата начала сбора Заявок (<длинная скобка>): 16.12.2026, 03:00».
_PLACEMENT_RE = re.compile(
    r"Дата начала сбора Заявок[^:]{0,240}?:\s*(\d{2}\.\d{2}\.\d{4})",
    re.IGNORECASE,
)
#: «Размер процентной ставки 14,60 (Четырнадцать целых…) % годовых».
_FIXED_RATE_RE = re.compile(
    r"(?:Размер\s+процентной\s+ставки|Процентн\w*\s+ставк\w*)"
    r"[^.%]{0,120}?(\d+(?:[.,]\d+)?)(?:\s*\([^)]*\))?\s*%\s*годов",
    re.IGNORECASE,
)

#: Заголовок и конец таблицы «График выплат Процентного дохода».
SCHEDULE_ANCHOR = r"График\s+выплат\s+Процентного\s+дохода"
SCHEDULE_STOP_GPB: tuple[str, ...] = (
    *SCHEDULE_STOP,
    r"3\.14\.",
    r"Порядок\s+определения\s+размера\s+Процентного\s+дохода",
)
MAX_SCHEDULE_CHARS = 12_000

#: Площадка пишет «по усмотрению Эмитента» / «по требованию Инвестора».
CALL_ANCHORS_GPB: tuple[str, ...] = (
    r"досрочн\w*\s+(?:исполнени|погашени|выкуп)\w*[^.]{0,140}по усмотрению Эмитента",
    *CALL_ANCHORS,
)
PUT_ANCHORS_GPB: tuple[str, ...] = (
    r"досрочн\w*\s+(?:исполнени|погашени|выкуп)\w*[^.]{0,140}по "
    r"(?:усмотрению|требованию)\s+(?:Обладателя|Владельца|Инвестора)",
    *PUT_ANCHORS,
)


def schedule_block(document: PdfDocument) -> str:
    """Текст таблицы графика выплат от заголовка до следующего раздела."""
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
        stop = index_of_any(block, SCHEDULE_STOP_GPB)
        if stop is not None:
            return block[:stop]
        if len(block) > MAX_SCHEDULE_CHARS:
            break
    return block


class GazprombankProfile(BaseTermsProfile):
    """Правила разбора решений о выпуске ОИС «Газпромбанк»."""

    name: ClassVar[str] = TEMPLATE
    issuer_section: ClassVar[str] = ISSUER_SECTION
    issuer_section_stop: ClassVar[tuple[str, ...]] = ISSUER_SECTION_STOP
    forbidden_inn: ClassVar[frozenset[str]] = frozenset({OPERATOR_INN})
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset({OPERATOR_OGRN})
    name_labels: ClassVar[tuple[str, ...]] = NAME
    short_name_labels: ClassVar[tuple[str, ...]] = SHORT_NAME
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY
    placement_labels: ClassVar[tuple[str, ...]] = PLACEMENT
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY
    call_anchors: ClassVar[tuple[str, ...]] = CALL_ANCHORS_GPB
    put_anchors: ClassVar[tuple[str, ...]] = PUT_ANCHORS_GPB

    def coupon(
        self, document: PdfDocument
    ) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
        """Флоатер «КС ± спред» либо фиксированная ставка из п. 3.11."""
        for page in document.pages:
            floater = FLOATER_RE.search(flatten(page.text))
            if floater is None:
                continue
            value = parse_amount(floater.group(2))
            if value is not None:
                negative = floater.group(1) in ("-", "\u2212", "\u2013", "\u2014")
                return CouponType.FLOATER, None, (-value if negative else value)
        for page in document.pages:
            match = _FIXED_RATE_RE.search(flatten(page.text))
            if match is None:
                continue
            value = parse_amount(match.group(1))
            if value is not None and 0 < value <= 100:
                return CouponType.FIXED, value, None
        return None, None, None

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """График Процентных периодов: дата выплаты — окончание периода."""
        block = schedule_block(document)
        if not block:
            return (), ()
        pairs = period_pairs(block)
        if not pairs:
            return (), ()
        return tuple(start for start, _ in pairs), tuple(end for _, end in pairs)

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата размещения — «Дата начала сбора Заявок: 16.12.2026»."""
        for page in document.pages:
            match = _PLACEMENT_RE.search(flatten(page.text))
            if match is not None:
                parsed = parse_numeric_date(match.group(1))
                if parsed is not None:
                    return parsed
        return None

    def qualified(self, document: PdfDocument) -> bool | None:
        """Круг инвесторов в PDF не определяется (категории ВИП ≠ квалы)."""
        return None


__all__ = [
    "CALL_ANCHORS_GPB",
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
    "PUT_ANCHORS_GPB",
    "QUANTITY",
    "SCHEDULE_ANCHOR",
    "SCHEDULE_STOP_GPB",
    "SHORT_NAME",
    "TEMPLATE",
    "GazprombankProfile",
    "schedule_block",
]
