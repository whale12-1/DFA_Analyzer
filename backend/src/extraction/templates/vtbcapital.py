"""Профиль разбора решений о выпуске ОИС «ВТБ Капитал Трейдинг» (`ois_vtbcapital`).

Документы площадки — тот же шаблон, что и у ОИС «ВТБ» («РЕШЕНИЕ О ВЫПУСКЕ
ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ <ID>», 5–7 страниц), поэтому макет разбора
наследуется от :class:`extraction.templates.vtb.VtbProfile`, а различаются
площадки по каталогу:

* эмитент — **Банк ВТБ (ПАО)**, ОГРН 1027739609391, раздел 1 «Сведения об
  Эмитенте»; ИНН в разделе не публикуется и восстанавливается из ГИР БО ФНС;
* оператор — **ООО «ВТБ Капитал Трейдинг»** (ОГРН 1107746692822) или
  ООО «Системы распределенного реестра»: их реквизиты в реквизиты эмитента не
  попадают;
* номинал — «Номинальная стоимость 1 (одного) ЦФА 6 000 000 000 (шесть
  миллиардов) рублей», количество — «Количество выпускаемых ЦФА, при
  достижении которых выпуск прекращается 1 шт.»;
* ставка — «C – размер процентной ставки процентного периода по ЦФА, равный
  21,00% годовых»; процент начисляется за период с даты признания выпуска
  состоявшимся по дату погашения, то есть выплата одна — в дату погашения;
* дата размещения в решении есть, но подписана иначе, чем у ОИС «ВТБ»:
  «Дата начала приема Заявок на приобретение выпускаемых ЦФА 19.05.2025».
  Если её нет и в этой формулировке (часть решений публикует только дату
  окончания приёма заявок), поле остаётся пустым и добирается из каталога ОИС
  в :func:`extraction.service.with_catalog_defaults` — так же, как у ОИС «ВТБ».

Поэтому площадка регистрируется **по каталогу** (``OIS_PROFILE_CLASSES``), а не
по текстовому маркеру: решения ВТБ и ВТБ Капитал Трейдинга неотличимы по
заголовку, и угадывание по словам «ВТБ Капитал Трейдинг» испортило бы разбор
решений самого ОИС «ВТБ» (там оператор тот же).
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
from extraction.templates.vtb import OPERATOR_OGRN as VTB_OPERATOR_OGRN
from extraction.templates.vtb import VtbProfile

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "vtbcapital_decision"

#: Реквизиты операторов ОИС (ВТБ Капитал Трейдинг, Системы распределенного реестра).
OPERATOR_OGRN = VTB_OPERATOR_OGRN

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

#: Дата размещения площадки: «Дата начала приема Заявок на приобретение ЦФА».
PLACEMENT: tuple[str, ...] = (
    r"Дата начала приема Заявок на приобретение",
    r"Дата начала приема Заявок",
    *PLACEMENT_LABELS,
)

MATURITY: tuple[str, ...] = (
    r"Дата погашения\s+\d{2}\.\d{2}\.\d{4}",
    r"Дата погашения",
    *MATURITY_LABELS,
)


class VtbcapitalProfile(VtbProfile):
    """Правила разбора решений о выпуске ООО «ВТБ Капитал Трейдинг»."""

    name: ClassVar[str] = TEMPLATE
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset(OPERATOR_OGRN)
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY
    placement_labels: ClassVar[tuple[str, ...]] = PLACEMENT
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата размещения: «Дата начала приема Заявок … 19.05.2025».

        Если подписи в документе нет, дата из каталога ОИС не перекрывается
        (``extraction.service._set_if_empty``) и валидатор видит её через
        :func:`extraction.service.with_catalog_defaults`.
        """
        value = first_any_date(document, self.placement_labels, window=160)
        if value is None and starts:
            return starts[0]
        return value


__all__ = [
    "MATURITY",
    "NOMINAL",
    "OPERATOR_OGRN",
    "PLACEMENT",
    "QUANTITY",
    "TEMPLATE",
    "VtbcapitalProfile",
]
