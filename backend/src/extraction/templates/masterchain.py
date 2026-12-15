"""Профиль разбора решений о выпуске ОИС «Мастерчейн» (этап 7.3).

Реальный PDF (`VTBFI6`, 5 стр.): «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ
АКТИВОВ <код>», эмитент — в разделе 1 «Сведения об Эмитенте», оператор —
ООО «Системы распределенного реестра» (ОГРН 1217700216360) в разделе 2.

Макет близок к шаблону ВТБ (тот же оператор и формулы), но есть отличия:

* дата размещения — «Дата начала приема Заявок на приобретение выпускаемых ЦФА
  25.12.2024 г.» (в ВТБ-документах этой подписи нет — дата приходит из каталога);
* номинал — «Цена приобретения 1 (Одного) ЦФА составляет 30 000 000 000 …»,
  количество — «Количество выпускаемых ЦФА, при достижении которых выпуск
  прекращается 1 единица»;
* ставка — «C – размер процентной ставки процентного периода по ЦФА, равный
  23,40% годовых»; процент начисляется за весь срок и выплачивается в дату
  погашения (единственная выплата в графике);
* досрочное погашение — «Досрочное погашение Не предусмотрено.»

Профиль наследует общий конвейер ВТБ (у него те же подписи номинала, количества
и даты погашения) и переопределяет только дату размещения.
"""

from __future__ import annotations

from datetime import date
from typing import ClassVar

from extraction.reader import PdfDocument
from extraction.templates.common import (
    MATURITY_LABELS,
    NOMINAL_LABELS,
    PLACEMENT_LABELS,
    QUANTITY_LABELS,
    first_any_date,
)
from extraction.templates.vtb import VtbProfile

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
PLACEMENT: tuple[str, ...] = (
    r"Дата начала приема\s+Заявок\s+на\s+приобретение\s+выпускаемых\s+ЦФА",
    *PLACEMENT_LABELS,
)
MATURITY: tuple[str, ...] = (
    r"Дата погашения",
    *MATURITY_LABELS,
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
        """Дата размещения — «Дата начала приема Заявок … 25.12.2024 г.»."""
        found = first_any_date(document, self.placement_labels, window=200)
        if found is not None:
            return found
        return super().placement(document, starts)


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
