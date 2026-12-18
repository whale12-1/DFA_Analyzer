"""Профили разбора документов ОИС «Токеон».

Два шаблона:

* **«РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ПРАВ»** (9–16 страниц): реквизиты эмитента в
  разделе 2 (ИНН, ОГРН), цена приобретения в 4.1, ставка (фикс или «КС +
  спред») и таблица процентных периодов в 3.6, досрочное погашение — в 6.2/6.3,
  обеспечение — в 9.1;
* **«СПЕЦИАЛЬНЫЕ УСЛОВИЯ»** — сокращённый документ долгового выпуска: цена
  приобретения и дата погашения в 2.2/2.3, «досрочное погашение по требованию
  Эмитента/инвестора» в 2.5/2.6, «Обеспечение» в 4.1, график периодов — таблица
  раздела 2.5. Дата размещения здесь — начало первого процентного периода
  (даты приёма заявок на неё не влияют).

Особенности площадки (Фаза 2):

* в сканах/выгрузках ЭДО штампы «Передан через Диадок ДД.ММ.ГГГГ …» попадают
  внутрь страниц и перебивают дату погашения — перед разбором дат они очищаются;
* приоритет поля даты погашения — «Плановая дата погашения» до общего «Дата
  погашения» (последнее встречается в заголовке времени реестра «13:00»);
* таблицы периодов ограничиваются стоп-маркерами площадки, чтобы даты из
  следующих разделов не обнуляли валидный график при обрезке до погашения;
* в выпусках 2024 г. встречаются текстовые графики: явный список дат выплат,
  ежемесячная выплата «каждое N-е число месяца, начиная с … и заканчивая …» и
  bullet «Порядок осуществления периодических выплат: Не предусмотрено».
"""

from __future__ import annotations

import calendar
import re
from datetime import date
from typing import ClassVar

from extraction.reader import PdfDocument, PdfPage
from extraction.templates.common import (
    MATURITY_LABELS,
    SCHEDULE_HEADERS,
    SCHEDULE_STOP,
    BaseTermsProfile,
    bounded_block,
    first_date,
    parse_numeric_date,
    period_pairs,
)
from extraction.text import find_dates, flatten

#: «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ПРАВ».
TEMPLATE_DECISION = "tokeon_decision"
#: «СПЕЦИАЛЬНЫЕ УСЛОВИЯ» долгового выпуска.
TEMPLATE_SPECIAL = "tokeon_special_conditions"

#: Штамп ЭДО Диадок (вставляется в колонтитул каждой страницы и ломает даты).
_DIADOC_STAMP_RE = re.compile(
    r"Передан\s+через\s+Диадок\s+\d{2}\.\d{2}\.\d{4}[^\n;]*?(?:;\s*[0-9a-f-]{8,})?",
    re.IGNORECASE,
)
#: Приоритет «Плановой даты погашения» над «Датой погашения» (заголовок времени).
_TOKEON_MATURITY: tuple[str, ...] = (
    r"Плановая\s+дата\s+погашения(?:\s+выпущенных\s+Цифровых\s+прав)?",
    *MATURITY_LABELS,
)
#: Стоп-маркеры конца таблицы периодов в шаблонах Токеона.
_TOKEON_SCHEDULE_STOP: tuple[str, ...] = (
    r"Общие\s+условия",
    r"3\.\s*Параметры\s+(?:выпуска|размещения)",
    r"Параметры\s+размещения",
    r"Порядок\s+округления",
    r"ПВ\s+и\s+ПД",
    r"Обеспечение",
    *SCHEDULE_STOP,
)
#: Таблица графика с явными датами и временем выплат (2025–2026 гг.):
#: «Дата выплаты Время выплаты Тип платежа … 30.01.2026 13:00 Выплата по графику 21,04».
_PAYOUT_TABLE_ROW_RE = re.compile(
    r"(\d{2}\.\d{2}\.\d{4})\s+\d{1,2}:\d{2}\s+Выплата\s+по\s+графику",
    re.IGNORECASE,
)
#: Явный список дат выплат (2024 г.): «Периодические выплаты осуществляются по следующему графику:».
_LIST_SCHEDULE_ANCHOR = r"Периодические\s+выплаты\s+осуществляются\s+по\s+следующему\s+графику\s*:"
_LIST_SCHEDULE_STOP: tuple[str, ...] = (
    r"Порядок\s+погашения",
    r"Дата\s+погашения",
    r"Дополнительные\s+обязательства",
    r"Параметры\s+выпуска",
    *_TOKEON_SCHEDULE_STOP,
)
#: Ежемесячный график: «каждое 27-е число месяца … начиная с ДД.ММ.ГГГГ … заканчивая ДД.ММ.ГГГГ».
_MONTHLY_TEXT_RE = re.compile(
    r"каждое\s+(\d{1,2})\s*-?[ео]?\s+число\s+месяца[^.]{0,140}?"
    r"начиная\s+с\s+(\d{2}\.\d{2}\.\d{4})[^.]{0,100}?"
    r"заканчивая\s+(\d{2}\.\d{2}\.\d{4})",
    re.IGNORECASE,
)
#: Однопериодный bullet: «Порядок осуществления периодических выплат … Не предусмотрено».
_BULLET_PATTERNS: tuple[str, ...] = (
    r"Порядок\s+осуществления\s+периодических\s+выплат[^.]{0,80}?Не\s+предусмотрено",
    r"периодические\s+выплаты\s+не\s+предусмотрены",
    r"единовременн\w*[^.]{0,80}в\s+дату\s+погашения",
)


def _strip_diadoc(document: PdfDocument) -> PdfDocument:
    """Убрать штампы ЭДО Диадок из текста страниц (без изменения оригинала)."""
    cleaned_pages = tuple(
        PdfPage(page_number=page.page_number, text=_DIADOC_STAMP_RE.sub(" ", page.text))
        for page in document.pages
    )
    return PdfDocument(pages=cleaned_pages, is_scanned=document.is_scanned)


def _monthly_dates(day_of_month: int, start: date, end: date) -> tuple[date, ...]:
    """Сформировать ежемесячные даты от ``start`` до ``end`` включительно."""
    if not 1 <= day_of_month <= 31 or end < start:
        return ()
    result: list[date] = []
    year, month = start.year, start.month
    for _ in range(120):
        last_day = calendar.monthrange(year, month)[1]
        current = date(year, month, min(day_of_month, last_day))
        if current > end:
            break
        if current >= start:
            result.append(current)
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    if not result:
        return ()
    if result[-1] != end:
        result.append(end)
    return tuple(result)


class _TokeonBaseProfile(BaseTermsProfile):
    """Общие правила для обоих шаблонов ОИС «Токеон»."""

    maturity_labels: ClassVar[tuple[str, ...]] = _TOKEON_MATURITY

    def maturity(self, document: PdfDocument, payments: tuple[date, ...]) -> date | None:
        """Дата погашения с очисткой штампов Диадок и приоритетом «Плановой даты»."""
        clean_doc = _strip_diadoc(document)
        found = first_date(clean_doc, self.maturity_labels, window=160)
        if found is not None:
            return found
        return payments[-1] if payments else None

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """Таблица периодов (до 4 страниц, со стоп-маркерами) + текстовые графики 2024 г."""
        clean_doc = _strip_diadoc(document)
        for index, page in enumerate(clean_doc.pages):
            flat = flatten(page.text)
            header_pos: int | None = None
            for header in SCHEDULE_HEADERS:
                match = re.search(header, flat, re.IGNORECASE)
                if match is not None and (header_pos is None or match.start() < header_pos):
                    header_pos = match.start()
            if header_pos is None:
                continue
            block = flat[header_pos:]
            for following_page in clean_doc.pages[index + 1 : index + 4]:
                following = flatten(following_page.text)
                block = f"{block} {following}"
                if any(re.search(pat, block, re.IGNORECASE) for pat in _TOKEON_SCHEDULE_STOP):
                    break
            stop_positions = [
                m.start()
                for pat in _TOKEON_SCHEDULE_STOP
                if (m := re.search(pat, block[1:], re.IGNORECASE)) is not None
            ]
            if stop_positions:
                block = block[: 1 + min(stop_positions)]
            pairs = period_pairs(block)
            if pairs:
                return (
                    tuple(start for start, _ in pairs),
                    tuple(end for _, end in pairs),
                )

        # Таблица «Дата выплаты | Время выплаты | Тип платежа» («Выплата по графику»).
        payout_dates: list[date] = []
        for page in clean_doc.pages:
            for match in _PAYOUT_TABLE_ROW_RE.finditer(flatten(page.text)):
                parsed = parse_numeric_date(match.group(1))
                if parsed is not None and parsed not in payout_dates:
                    payout_dates.append(parsed)
        if payout_dates:
            return (), tuple(payout_dates)

        # Текстовый ежемесячный график («каждое 27-е число месяца, начиная с … заканчивая …»).
        for page in clean_doc.pages:
            flat = flatten(page.text)
            monthly = _MONTHLY_TEXT_RE.search(flat)
            if monthly is not None:
                start = parse_numeric_date(monthly.group(2))
                end = parse_numeric_date(monthly.group(3))
                if start is not None and end is not None:
                    dates = _monthly_dates(int(monthly.group(1)), start, end)
                    if dates:
                        return (), dates

        # Явный список дат выплат («Периодические выплаты осуществляются по следующему графику:»).
        list_block = bounded_block(
            clean_doc,
            _LIST_SCHEDULE_ANCHOR,
            stop_patterns=_LIST_SCHEDULE_STOP,
            max_chars=3000,
        )
        if list_block:
            dates = tuple(dict.fromkeys(find_dates(list_block)))
            if dates:
                return (), dates

        return super().schedule(clean_doc)

    def trim_payments(
        self, placement: date | None, maturity: date | None, payments: tuple[date, ...]
    ) -> tuple[date, ...]:
        """Обрезать хвост дат после ``maturity`` (утечка соседнего раздела после таблицы)."""
        if placement is None or maturity is None or not payments:
            return payments
        # Если дата погашения встретилась в упорядоченном префиксе графика, а дальше
        # пошли случайные даты из последующего раздела, сохраняем валидный префикс.
        prefix: list[date] = []
        for item in payments:
            if not (placement < item <= maturity):
                if prefix and prefix[-1] == maturity:
                    break
                continue
            if prefix and item < prefix[-1]:
                if prefix[-1] == maturity:
                    break
                continue
            prefix.append(item)
            if item == maturity:
                break
        if prefix and prefix[-1] == maturity:
            return tuple(prefix)
        return super().trim_payments(placement, maturity, payments)

    def bullet_payments(self, document: PdfDocument, maturity: date) -> tuple[date, ...]:
        """Единственная выплата в дату погашения (если промежуточные выплаты не предусмотрены)."""
        for page in document.pages:
            flat = flatten(page.text)
            if any(re.search(pattern, flat, re.IGNORECASE) for pattern in _BULLET_PATTERNS):
                return (maturity,)
        return ()


class TokeonProfile(_TokeonBaseProfile):
    """Правила разбора полного решения о выпуске Токеона."""

    name: ClassVar[str] = TEMPLATE_DECISION
    issuer_section_stop: ClassVar[tuple[str, ...]] = (
        r"Сведения о выпуске",
        r"Сайт Эмитента",
    )


class TokeonSpecialProfile(_TokeonBaseProfile):
    """Правила разбора «Специальных условий» Токеона."""

    name: ClassVar[str] = TEMPLATE_SPECIAL
    issuer_section_stop: ClassVar[tuple[str, ...]] = (
        r"Параметры ЦФА",
        r"Обеспечение",
    )
    placement_from_first_period: ClassVar[bool] = True


__all__ = ["TEMPLATE_DECISION", "TEMPLATE_SPECIAL", "TokeonProfile", "TokeonSpecialProfile"]
