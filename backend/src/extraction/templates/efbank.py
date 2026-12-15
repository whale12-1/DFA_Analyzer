"""Профиль разбора решений о выпуске ОИС «Еврофинанс Моснарбанк» (этап 7.3).

Реальные документы площадки публикуются PDF и DOCX (и legacy DOC); текст
DOCX приводится к тому же :class:`extraction.reader.PdfDocument`, поэтому
правила общие. Структура (PDF `release_dfa_САТ-04-03-2024.pdf`, DOCX
`ЕФМНБ-01-032024`):

* раздел «Сведения об Эмитенте» → «Полное наименование», ОГРН; раздел
  «Сведения об операторе информационной системы» — реквизиты оператора
  (у собственных выпусков банка совпадают с эмитентом);
* «Цена размещения 1 (Одного) ЦФА составляет 1 000 000 (Один миллион)
  российских рублей…» — номинал одного ЦФА;
* «Количество выпускаемых ЦФА, при достижении которых выпуск прекращается
  (максимальное количество выпускаемых ЦФА) 100 единиц»;
* «Дата начала размещения выпускаемых ЦФА путем заключения договоров об их
  приобретении 19.03.2024 12:00 (МСК)»;
* «в дату погашения ЦФА – 25.03.2024 14:00 (МСК) Эмитент производит оплату
  Цены размещения ЦФА (выкуп) и выплату процентного дохода»;
* ставка — «Начисление процентного дохода осуществляется по фиксированной
  ставке 15,75 % … годовых» (бывает и 19 %).

Если документ описывает выплаты на 90-й/180-й/… дни, график по датам не
восстанавливается (дата признания выпуска состоявшимся — не календарная дата в
тексте), и выпуск честно остаётся ``needs_extraction``. Для выпусков с одной
выплатой в дату погашения применяется правило ``bullet_payments``.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import ClassVar

from domain.types import CouponType
from extraction.reader import PdfDocument
from extraction.templates.common import (
    FLOATER_RE,
    MATURITY_LABELS,
    NOMINAL_LABELS,
    PLACEMENT_LABELS,
    QUANTITY_LABELS,
    BaseTermsProfile,
    coupon_terms,
    first_any_date,
    first_date,
    parse_numeric_date,
)
from extraction.text import flatten, parse_amount

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "efbank_decision"

ISSUER_SECTION = r"Сведения об Эмитенте"
ISSUER_SECTION_STOP: tuple[str, ...] = (
    r"Сведения об операторе",
    r"Сведения о выпуске",
    r"Сведения об Операторе",
)

NOMINAL: tuple[str, ...] = (
    r"Цена размещения\s+1\s*\(\s*Одного\s*\)\s*ЦФА\s+составляет",
    r"Номинальная\s+стоимость\s+ЦФА",
    *NOMINAL_LABELS,
)
QUANTITY: tuple[str, ...] = (
    r"Количество выпускаемых ЦФА, при достижении которых выпуск прекращается",
    r"Количество выпускаемых ЦФА",
    *QUANTITY_LABELS,
)
PLACEMENT: tuple[str, ...] = (
    r"Дата начала размещения выпускаемых ЦФА",
    *PLACEMENT_LABELS,
)
MATURITY: tuple[str, ...] = (
    r"дату погашения ЦФА",
    r"дата погашения ЦФА",
    *MATURITY_LABELS,
)

#: «в дату погашения ЦФА – 30.09.2025 14:00 (МСК)».
_MATURITY_RE = re.compile(
    r"(?:дату|дата|датой)\s+погашения(?:\s+ЦФА)?[^0-9]{0,60}?(\d{2}\.\d{2}\.\d{4})",
    re.IGNORECASE,
)
#: Признаки нескольких процентных выплат (90-й, 180-й, … день).
_INTERMEDIATE_PAYMENT_RE = re.compile(r"\b(?:90|180|270|360|450|540|630|720)-[йыои]", re.IGNORECASE)
#: «… в дату погашения ЦФА … выплату процентного дохода».
_BULLET_PAYMENT_RE = re.compile(
    r"в\s+дату\s+погашения\s+ЦФА.{0,240}?процентного\s+дохода",
    re.IGNORECASE,
)

#: Ограничение ответственности — оговорка есть, ограничения нет.
DEFAULT_TERMS: tuple[str, ...] = (
    r"Ограничение оснований и \(или\) размера ответственности Эмитента",
    r"Ответственность Эмитента",
)


class EfbankProfile(BaseTermsProfile):
    """Правила разбора решений о выпуске ОИС «Еврофинанс Моснарбанк»."""

    name: ClassVar[str] = TEMPLATE
    issuer_section: ClassVar[str] = ISSUER_SECTION
    issuer_section_stop: ClassVar[tuple[str, ...]] = ISSUER_SECTION_STOP
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY
    placement_labels: ClassVar[tuple[str, ...]] = PLACEMENT
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY
    default_terms_patterns: ClassVar[tuple[str, ...]] = DEFAULT_TERMS

    def coupon(
        self, document: PdfDocument
    ) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
        """Флоатер «КС ± спред» или фиксированная ставка (``15,75 % годовых``)."""
        for page in document.pages:
            floater = FLOATER_RE.search(flatten(page.text))
            if floater is None:
                continue
            value = parse_amount(floater.group(2))
            if value is not None:
                negative = floater.group(1) in ("-", "\u2212", "\u2013", "\u2014")
                return CouponType.FLOATER, None, (-value if negative else value)
        return coupon_terms(document)

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата размещения — «Дата начала размещения выпускаемых ЦФА …»."""
        found = first_date(document, self.placement_labels, window=200)
        if found is not None:
            return found
        return super().placement(document, starts)

    def maturity(self, document: PdfDocument, payments: tuple[date, ...]) -> date | None:
        """Дата погашения — «в дату погашения ЦФА – 30.09.2025 14:00 (МСК)»."""
        for page in document.pages:
            match = _MATURITY_RE.search(flatten(page.text))
            if match is None:
                continue
            parsed = parse_numeric_date(match.group(1))
            if parsed is not None:
                return parsed
        found = first_any_date(document, self.maturity_labels, window=160)
        if found is not None:
            return found
        return payments[-1] if payments else None

    def bullet_payments(self, document: PdfDocument, maturity: date) -> tuple[date, ...]:
        """Одна выплата в дату погашения, если нет промежуточных периодов."""
        combined = " ".join(flatten(page.text) for page in document.pages)
        if _INTERMEDIATE_PAYMENT_RE.search(combined):
            return ()
        if _BULLET_PAYMENT_RE.search(combined):
            return (maturity,)
        return ()


__all__ = [
    "DEFAULT_TERMS",
    "ISSUER_SECTION",
    "ISSUER_SECTION_STOP",
    "MATURITY",
    "NOMINAL",
    "PLACEMENT",
    "QUANTITY",
    "TEMPLATE",
    "EfbankProfile",
]
