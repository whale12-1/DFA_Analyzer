"""Профиль разбора решений о выпуске ОИС «ВТБ» (`ois_vtb`).

Шаблон восстановлен по реальным PDF (декабрь 2026): «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ
ФИНАНСОВЫХ АКТИВОВ <ID>», 5–7 страниц. Особенности:

* эмитент — **Банк ВТБ (ПАО)**, ОГРН 1027739609391, раздел 1 «Сведения об
  Эмитенте»; ИНН в разделе не публикуется (восстанавливается из ГИР БО ФНС по
  ОГРН), а реквизиты оператора — ООО «ВТБ Капитал Трейдинг»
  (ОГРН 1107746692822) или ООО «Системы распределенного реестра» — в реквизиты
  эмитента не попадают;
* номинал — «Номинальная стоимость 1 (одного) ЦФА 23 000 000 000 (двадцать три
  миллиарда) рублей», количество — «Количество выпускаемых ЦФА, при достижении
  которых выпуск прекращается 1 шт.»;
* ставка — «C – размер процентной ставки процентного периода по ЦФА, равный
  21,50% годовых» (фикс), формула ``ПД = C * Nom * (T(2) – T(1)) / (365 * 100%)``;
* процент начисляется за весь срок и выплачивается **в дату погашения**
  («ПД рассчитывается за период, который … заканчивается в дату погашения
  ЦФА»), поэтому график — единственная выплата в дату погашения;
* «Дата начала размещения» в документе отсутствует — она приходит из каталога
  ОИС и в БД не перезаписывается (``extraction.service._set_if_empty``);
* досрочный выкуп — «Владелец ЦФА безусловно обязуется продать принадлежащие им
  ЦФА по требованию Эмитента» (call-опцион эмитента, раздел «Выкуп ЦФА
  Эмитентом»); обеспечение — «Сведения об обеспечении выпуска ЦФА Отсутствует»;
  ограничение ответственности — «Ограничение оснований и (или) размера
  ответственности Эмитента Отсутствует» (фиксируется как ``default_terms``:
  оговорка есть и она в пользу инвестора).
"""

from __future__ import annotations

import re
from datetime import date
from typing import ClassVar

from extraction.reader import PdfDocument
from extraction.templates.common import (
    CALL_ANCHORS,
    MATURITY_LABELS,
    NOMINAL_LABELS,
    QUANTITY_LABELS,
    BaseTermsProfile,
    first_any_date,
)
from extraction.text import flatten

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "vtb_decision"

ISSUER_SECTION = r"Сведения об Эмитенте"
ISSUER_SECTION_STOP: tuple[str, ...] = (
    r"Сведения об операторе информационной системы",
    r"Сведения о ЦФА",
)
#: ОГРН операторов ОИС (ВТБ Капитал Трейдинг, Системы распределенного реестра).
OPERATOR_OGRN: tuple[str, ...] = ("1107746692822", "1217700216360")

NOMINAL: tuple[str, ...] = (
    r"Номинальная стоимость 1 \(одного\) ЦФА",
    r"Номинальная стоимость ЦФА",
    r"Цена приобретения 1 \(Одного\) ЦФА составляет",
    *NOMINAL_LABELS,
)

QUANTITY: tuple[str, ...] = (
    r"Количество выпускаемых ЦФА, при достижении которых выпуск прекращается",
    r"Количество выпускаемых ЦФА",
    *QUANTITY_LABELS,
)

MATURITY: tuple[str, ...] = (
    r"Дата погашения\s+\d{2}\.\d{2}\.\d{4}",
    r"Дата погашения",
    *MATURITY_LABELS,
)

#: Досрочный выкуп: «Выкуп ЦФА Эмитентом» и «по требованию Эмитента».
CALL: tuple[str, ...] = (
    r"Выкуп ЦФА Эмитентом",
    r"обязуется продать[^.]{0,120}по требованию Эмитента",
    *CALL_ANCHORS,
)

#: Ограничение ответственности эмитента — оговорка есть, ограничения нет.
DEFAULT_TERMS: tuple[str, ...] = (
    r"Ограничение оснований и \(или\) размера ответственности Эмитента",
)

#: Процент начисляется за весь срок и выплачивается в дату погашения.
SINGLE_PAYMENT_PATTERNS: tuple[str, ...] = (
    r"заканчивается в дату погашения",
    r"в Дату погашения ЦФА следующих денежных сумм",
)


class VtbProfile(BaseTermsProfile):
    """Правила разбора решений о выпуске ОИС «ВТБ»."""

    name: ClassVar[str] = TEMPLATE
    issuer_section: ClassVar[str] = ISSUER_SECTION
    issuer_section_stop: ClassVar[tuple[str, ...]] = ISSUER_SECTION_STOP
    #: ИНН оператора в документе нет, но ОГРН оператора стоит в разделе 1
    #: «Термины и определения» — этот реквизит отсекаем явно.
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset(OPERATOR_OGRN)
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY
    call_anchors: ClassVar[tuple[str, ...]] = CALL
    default_terms_patterns: ClassVar[tuple[str, ...]] = DEFAULT_TERMS

    def maturity(self, document: PdfDocument, payments: tuple[date, ...]) -> date | None:
        """Дата погашения: «Дата погашения 25.06.2025» / «… , 26.03.2025г.»."""
        found = first_any_date(document, self.maturity_labels, window=160)
        if found is not None:
            return found
        return payments[-1] if payments else None

    def bullet_payments(self, document: PdfDocument, maturity: date) -> tuple[date, ...]:
        """Единственная выплата в дату погашения (проценты за весь срок)."""
        for page in document.pages:
            flat = flatten(page.text)
            if any(re.search(pattern, flat, re.IGNORECASE) for pattern in SINGLE_PAYMENT_PATTERNS):
                return (maturity,)
        return ()


__all__ = [
    "CALL",
    "DEFAULT_TERMS",
    "ISSUER_SECTION",
    "MATURITY",
    "NOMINAL",
    "OPERATOR_OGRN",
    "QUANTITY",
    "SINGLE_PAYMENT_PATTERNS",
    "TEMPLATE",
    "VtbProfile",
]
