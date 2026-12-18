"""Профиль разбора решений о выпуске ОИС «Мастерчейн» (этап 7.3).

Реальный PDF (`VTBFI6`, 5 стр.): «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ
АКТИВОВ <код>», эмитент — в разделе 1 «Сведения об Эмитенте», оператор —
ООО «Системы распределенного реестра» (ОГРН 1217700216360) в разделе 2.

Макет близок к шаблону ВТБ (тот же оператор и формулы), но есть отличия:

* дата размещения — «Дата начала приема Заявок на приобретение выпускаемых ЦФА
  25.12.2024 г.» либо «Дата начала размещения выпускаемых ЦФА путем заключения
  договоров об их приобретении 27.09.2024» (подпись «Дата начала размещения»
  без уточнения отсекает расшифровку формулы «T(1) – Дата начала размещения
  ЦФА; T(2) – Дата погашения ЦФА», иначе туда утекала дата погашения);
* номинал — «Цена приобретения 1 (Одного) ЦФА составляет 30 000 000 000 …»,
  количество — «Количество выпускаемых ЦФА, при достижении которых выпуск
  прекращается 1 единица»;
* ставка — фикс («C – размер процентной ставки … равный 23,40% годовых») или
  флоатер; процент начисляется за весь срок («выплачиваются в дату погашения»)
  либо по таблице периодов через дефис (``29.11.2024-27.12.2024``);
* досрочное погашение — «Досрочное погашение Не предусмотрено.»

Профиль наследует общий конвейер ВТБ и дополняет его правилами Мастерчейна.
"""

from __future__ import annotations

import re
from datetime import date
from typing import ClassVar

from extraction.reader import PdfDocument
from extraction.templates.common import (
    MATURITY_LABELS,
    NOMINAL_LABELS,
    QUANTITY_LABELS,
    SCHEDULE_HEADERS,
    SCHEDULE_STOP,
    bounded_block,
    first_any_date,
    period_pairs,
)
from extraction.templates.vtb import VtbProfile
from extraction.text import flatten

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "masterchain_decision"

ISSUER_SECTION = r"Сведения об Эмитенте"
ISSUER_SECTION_STOP: tuple[str, ...] = (
    r"Сведения об операторе",
    r"Сведения о ЦФА",
)
#: ОГРН оператора ОИС (ООО «Системы распределенного реестра») — не эмитент.
OPERATOR_OGRN = "1217700216360"
OPERATOR_INN = "9704063885"

NAME: tuple[str, ...] = (r"Полное наименование",)
NOMINAL: tuple[str, ...] = (
    r"Цена приобретения\s+1\s*\(Одного\)\s*ЦФА\s+составляет",
    r"Номинальная стоимость ЦФА",
    *NOMINAL_LABELS,
)
QUANTITY: tuple[str, ...] = (
    r"Количество выпускаемых ЦФА, при достижении которых выпуск прекращается",
    r"Количество выпускаемых ЦФА",
    *QUANTITY_LABELS,
)
#: Приоритет полных подписей: исключает захват даты погашения после формулы
#: «T (1) – Дата начала размещения ЦФА; T (2) – Дата погашения ЦФА».
PLACEMENT: tuple[str, ...] = (
    r"Дата начала приема\s+Заявок\s+на\s+приобретение\s+выпускаемых\s+ЦФА",
    r"Дата начала размещения\s+выпускаемых\s+ЦФА",
    r"Дата и время начала размещения",
    r"Дата начала размещения(?!\s+ЦФА\s*;)",
    r"Начало размещения",
)
MATURITY: tuple[str, ...] = (
    r"Дата погашения",
    *MATURITY_LABELS,
)
_BULLET_MASTERCHAIN: tuple[str, ...] = (
    r"выплачива\w*\s+в\s+дату\s+погашения",
    r"выплату\s+процентного\s+дохода\s+в\s+дату\s+погашения",
)


class MasterchainProfile(VtbProfile):
    """Правила разбора решений о выпуске ОИС «Мастерчейн»."""

    name: ClassVar[str] = TEMPLATE
    issuer_section: ClassVar[str] = ISSUER_SECTION
    issuer_section_stop: ClassVar[tuple[str, ...]] = ISSUER_SECTION_STOP
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset({OPERATOR_OGRN})
    forbidden_inn: ClassVar[frozenset[str]] = frozenset({OPERATOR_INN})
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY
    placement_labels: ClassVar[tuple[str, ...]] = PLACEMENT
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата размещения — с защитой от формулы «T(1) – Дата начала размещения ЦФА;»."""
        found = first_any_date(document, self.placement_labels, window=200)
        if found is not None:
            return found
        return super().placement(document, starts)

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """Таблица периодов (в т.ч. через дефис ``29.11.2024-27.12.2024``)."""
        for header in SCHEDULE_HEADERS:
            block = bounded_block(
                document,
                header,
                stop_patterns=(
                    r"4\.3\.\s*Периодические выплаты",
                    r"Выплата Эмитентом",
                    *SCHEDULE_STOP,
                ),
                max_chars=4000,
            )
            if not block:
                continue
            pairs = period_pairs(block)
            if pairs:
                return (
                    tuple(start for start, _ in pairs),
                    tuple(end for _, end in pairs),
                )
        return super().schedule(document)

    def bullet_payments(self, document: PdfDocument, maturity: date) -> tuple[date, ...]:
        """Единственная выплата в дату погашения (шаблоны ВТБ + Мастерчейн)."""
        base = super().bullet_payments(document, maturity)
        if base:
            return base
        for page in document.pages:
            flat = flatten(page.text)
            if any(re.search(pattern, flat, re.IGNORECASE) for pattern in _BULLET_MASTERCHAIN):
                return (maturity,)
        return ()


__all__ = [
    "ISSUER_SECTION",
    "ISSUER_SECTION_STOP",
    "MATURITY",
    "NAME",
    "NOMINAL",
    "OPERATOR_INN",
    "OPERATOR_OGRN",
    "PLACEMENT",
    "QUANTITY",
    "TEMPLATE",
    "MasterchainProfile",
]
