"""Профиль разбора «Решения о выпуске цифровых финансовых активов» (ЦФА Хаб).

Документ — «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № N» (9–20 страниц):
эмитент и ОГРН в разделе 2, количество ЦФА в 5.1, цена приобретения в 5.4,
дата начала размещения в 5.6, ставка и график — в 8–9, ответственность — в 11.

Особенности площадки:

* ИНН публикуется только у **рейтингового агентства** (после «Кредитный
  рейтинг»), поэтому раздел реквизитов обрезается до этого маркера;
* таблица раздела 9.2 бывает двух видов: 2 даты в строке (начало/окончание
  периода) и 4 даты в строке (начало, окончание, Момент фиксации и Момент
  исполнения с временем ``ЧЧ:ММ``) — дата выплаты в 4-колоночной таблице это
  Момент исполнения;
* однопериодные выпуски (ОЗОН Капитал и аналоги) задают «Плановая дата
  выплаты: N календарных дней/календарный день с Даты покупки» и «Период
  обращения: N …» без таблицы периодов — для них строится единственная
  bullet-выплата в дату погашения.
"""

from __future__ import annotations

import re
from datetime import date
from typing import ClassVar

from extraction.reader import PdfDocument
from extraction.templates.common import (
    SCHEDULE_STOP,
    BaseTermsProfile,
    bounded_block,
    parse_numeric_date,
)
from extraction.text import flatten

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "cfahub_decision"

#: Заголовок 4-колоночной таблицы раздела 9.2 (начало, окончание, фиксация, исполнение).
_SEC92_ANCHOR = r"(?:9\.2\.\s*В отношении Купонн\w*\s+период|Дата окончания\s+Купонного\s+периода)"
_SEC92_STOP: tuple[str, ...] = (
    r"10\.\s*Исполнение обязательств",
    *SCHEDULE_STOP,
)
#: Строка 4-колоночной таблицы: начало, окончание, фиксация + ЧЧ:ММ, исполнение + ЧЧ:ММ.
_SEC92_ROW_RE = re.compile(
    r"(\d{2}\.\d{2}\.\d{4})\s+"
    r"(\d{2}\.\d{2}\.\d{4})\s+"
    r"(\d{2}\.\d{2}\.\d{4})\s+\d{1,2}:\d{2}\s+"
    r"(\d{2}\.\d{2}\.\d{4})\s+\d{1,2}:\d{2}"
)
#: Однопериодный bullet-выпуск ОЗОН Капитал и аналогов.
_BULLET_PATTERNS: tuple[str, ...] = (
    r"Плановая дата выплаты\s*:\s*\d+\s*(?:\([^)]+\)\s*)?"
    r"календарн\w*\s+дн?(?:ей|я|ень)\s+с\s+Даты\s+покупки",
    r"выплата\s+Номинальной\s+стоимости\s+и\s+Периодического\s+дохода[^.]{0,120}единовременно",
)


class CfahubProfile(BaseTermsProfile):
    """Правила разбора документов каталога ЦФА Хаб (включая ОЗОН Капитал)."""

    name: ClassVar[str] = TEMPLATE
    issuer_section_stop: ClassVar[tuple[str, ...]] = (
        r"Сведения об Операторе",
        r"Сведения о лице, подписавшем",
    )

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """Таблица купонных периодов: 4-колоночный раздел 9.2 или стандартная 2-колоночная."""
        block = bounded_block(
            document,
            _SEC92_ANCHOR,
            stop_patterns=_SEC92_STOP,
            max_chars=6000,
        )
        if block:
            starts: list[date] = []
            payments: list[date] = []
            for match in _SEC92_ROW_RE.finditer(block):
                start = parse_numeric_date(match.group(1))
                execution = parse_numeric_date(match.group(4))
                if start is None or execution is None or execution <= start:
                    continue
                starts.append(start)
                payments.append(execution)
            if payments:
                return tuple(starts), tuple(payments)
        return super().schedule(document)

    def maturity(self, document: PdfDocument, payments: tuple[date, ...]) -> date | None:
        """Дата погашения: явная подпись (кроме заголовка колонки 9.2), иначе последняя выплата."""
        # В 4-колоночной таблице 9.2 заголовок столбца «Момент погашения» стоит
        # сразу перед датой начала 1-го периода — если таблица уже разобрана,
        # приоритет у последней даты выплаты (если только нет явной подписи
        # «Дата погашения» в разделе условий выпуска).
        explicit = super().maturity(document, ())
        if payments and (explicit is None or explicit < payments[-1]):
            # Если в разделе 5 явно задана дата погашения раньше графика (битый
            # документ вроде cfahub_decision_broken), проверяем именно «Дата погашения».
            for page in document.pages:
                if re.search(r"Дата\s+погашения\s+ЦФА\s*:", flatten(page.text), re.IGNORECASE):
                    return explicit
            return payments[-1]
        return explicit or (payments[-1] if payments else None)

    def bullet_payments(self, document: PdfDocument, maturity: date) -> tuple[date, ...]:
        """Единственная выплата в дату погашения для однопериодных выпусков (ОЗОН Капитал и др.)."""
        for page in document.pages:
            flat = flatten(page.text)
            if any(re.search(pattern, flat, re.IGNORECASE) for pattern in _BULLET_PATTERNS):
                return (maturity,)
        return ()


__all__ = ["TEMPLATE", "CfahubProfile"]
