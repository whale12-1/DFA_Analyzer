"""Профиль разбора решений о выпуске ОИС «Банк Уралсиб» (`ois_uralsib`).

Шаблон восстановлен по реальным PDF (декабрь 2026): «РЕШЕНИE о выпуске цифровых
финансовых активов № ИнтЛиз Д-42» (заголовок набран с латинской ``E``), 5–7
страниц. Структура документа:

* раздел 1 — термины и определения;
* раздел 2 — «СВЕДЕНИЯ О ЛИЦЕ, ВЫПУСКАЮЩЕМ ЦФА (ЭМИТЕНТЕ)»: полное и
  сокращённое наименование, адрес, **ОГРН** (ИНН в решении не публикуется —
  восстанавливается из ГИР БО ФНС по ОГРН), сайт;
* раздел 3 — «СВЕДЕНИЯ ОБ ОПЕРАТОРЕ»: **ПАО «БАНК УРАЛСИБ»**
  (ОГРН 1020280000190). Реквизиты оператора в реквизиты эмитента не попадают,
  кроме случая, когда эмитентом выступает сам Банк Уралсиб;
* раздел 5 — основные условия: «Дата и время начала приема заявок … (дата
  начала размещения ЦФА)», «Дата погашения ЦФА», «Количество выпускаемых ЦФА»
  (минимум/максимум), «Цена приобретения одного ЦФА при его выпуске»;
* раздел 6 — «ОБЕСПЕЧЕНИЕ ИСПОЛНЕНИЯ ОБЯЗАТЕЛЬСТВ … Не предусмотрено.»;
* раздел 8 — «НЕИСПОЛНЕНИЕ ОБЯЗАТЕЛЬСТВ ЭМИТЕНТОМ» (случай неисполнения).

Два варианта описания дохода (оба встречаются в каталоге площадки):

1. **один процентный период** — «Общее количество Процентных периодов
   составляет 1 (Один) … дата окончания Процентного периода совпадает с Датой
   погашения ЦФА», ставка текстом: «Процентная ставка Процентного периода
   составляет – 14,7 % годовых». Выплата одна — в дату погашения;
2. **график выплаты процентного дохода** — таблица с колонками «НОМЕР
   ПРОЦЕНТНОГО ПЕРИОДА», «ДАТА НАЧАЛА», «КОЛИЧЕСТВО ДНЕЙ», «ДАТА ВЫПЛАТЫ»,
   «СТАВКА В % ГОДОВЫХ», «РАЗМЕР ПРОЦЕНТНОГО ДОХОДА». Ставка в таблице
   одинаковая для всех периодов (13,9–14,5 % в проверенных выпусках), поэтому
   выпуск разбирается как ``fixed``; если ставки в таблице различаются, профиль
   честно не выбирает ставку — выпуск остаётся ``needs_extraction``.

Структурированные выпуски (доход привязан к индексу/активу без явной ставки)
не разбираются: числа не выдумываются.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from typing import ClassVar

from domain.types import CouponType
from extraction.reader import PdfDocument
from extraction.templates.common import (
    ISSUER_CUT,
    NOMINAL_LABELS,
    BaseTermsProfile,
    bounded_block,
    clean_numbering,
    first_any_date,
    index_of_any,
    issuer_inn,
    issuer_ogrn,
    parse_floater_spread,
    parse_numeric_date,
    section,
    value_after_any_label,
)
from extraction.text import flatten, parse_amount

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "uralsib_decision"

#: Раздел реквизитов эмитента (у площадки — единственный вариант заголовка).
ISSUER_SECTION = r"СВЕДЕНИЯ О ЛИЦЕ, ВЫПУСКАЮЩЕМ ЦФА \(ЭМИТЕНТЕ\)"
ISSUER_SECTION_STOP: tuple[str, ...] = (
    r"Сведения об Операторе",
    r"ВИД И ОБЪЕМ ПРАВ",
)
#: Реквизиты оператора ОИС — ПАО «БАНК УРАЛСИБ» (раздел 3 решения).
OPERATOR_NAME = "УРАЛСИБ"
OPERATOR_OGRN = "1020280000190"
OPERATOR_INN = "0274062111"

#: Подписи полей площадки (значения стоят в соседней ячейке таблицы).
NAME_LABELS: tuple[str, ...] = (
    r"Полное наименование(?: Эмитента)?(?: на русском языке)?",
    r"Полное фирменное наименование Эмитента",
)
SHORT_NAME_LABELS: tuple[str, ...] = (
    r"Сокращенное наименование(?: Эмитента)?(?: на русском языке)?",
    r"Сокращ[её]нное наименование(?: Эмитента)?(?: на русском языке)?",
)

NOMINAL: tuple[str, ...] = (
    r"Цена приобретения одного ЦФА(?:\s+при его выпуске)?",
    *NOMINAL_LABELS,
)

QUANTITY: tuple[str, ...] = (
    r"Максимальное количество ЦФА",
    r"Количество выпускаемых ЦФА",
)

PLACEMENT: tuple[str, ...] = (
    r"дата начала размещения ЦФА\)",
    r"Дата и время начала размещения",
    r"Дата начала размещения",
)

MATURITY: tuple[str, ...] = (
    r"Дата погашения ЦФА",
    r"Дата погашения",
)

#: Ставка единственного процентного периода: «составляет – 14,7 % годовых».
RATE_TEXT_RE = re.compile(
    r"Процентная\s+ставка\s+Процентного\s+периода\s+составляет\s*[–—−-]?\s*"
    r"(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
#: Дата погашения в пункте 5.5 (первое вхождение с датой рядом).
MATURITY_RE = re.compile(r"Дата погашения ЦФА\s+(\d{2}\.\d{2}\.\d{4})", re.IGNORECASE)
#: Заголовок таблицы графика выплаты процентного дохода (полный и компактный шаблоны).
TABLE_ANCHOR = r"(?:СТАВКА В %\s*ГОДОВЫХ|Ставка\s+P,\s*%\s*годовых)"
#: Строка таблицы: начало, дней, дата выплаты, ставка, доход (полный шаблон ИнтЛиз).
ROW_RE = re.compile(
    r"(\d{2}\.\d{2}\.\d{4})\s+(\d{1,3})\s+(\d{2}\.\d{2}\.\d{4})\s+"
    r"(\d+(?:[.,]\d+)?)\s+(\d+(?:[.,]\d+)?)"
)
#: Строка компактной таблицы (Уралсиб Д-1/Д-2): начало, дата выплаты, дней, ставка %.
COMPACT_ROW_RE = re.compile(
    r"(\d{2}\.\d{2}\.\d{4})\s+(\d{2}\.\d{2}\.\d{4})\s+(\d{1,3})\s+"
    r"(\d+(?:[.,]\d+)?)\s*%"
)
#: Конец таблицы выплат: дальше идёт формула дохода и юридические разделы.
#: Стоп-маркер начинается с «Размер Процентного дохода, выплачиваемого» —
#: заголовок колонки «РАЗМЕР ПРОЦЕНТНОГО ДОХОДА НА ОДИН ЦФА» обрывать таблицу
#: не должен.
TABLE_STOP: tuple[str, ...] = (
    r"Размер Процентного дохода, выплачиваемого",
    r"Порядок определения лиц",
    r"Порядок выплаты",
    r"Событие нарушения",
    r"НЕИСПОЛНЕНИЕ ОБЯЗАТЕЛЬСТВ",
    r"ОБЕСПЕЧЕНИЕ ИСПОЛНЕНИЯ",
)
#: Один процентный период и единственная выплата в дату погашения.
SINGLE_PERIOD: tuple[str, ...] = (
    r"Общее количество Процентных периодов составляет 1",
    r"дата окончания Процентного периода совпадает с Датой погашения",
)
#: Оговорка об ответственности: раздел называется «НЕИСПОЛНЕНИЕ ОБЯЗАТЕЛЬСТВ».
DEFAULT_TERMS: tuple[str, ...] = (
    r"НЕИСПОЛНЕНИЕ ОБЯЗАТЕЛЬСТВ ЭМИТЕНТОМ",
    r"Случай неисполнения",
    r"не несет ответственности перед Инвестором",
)
#: Обеспечение: «6. ОБЕСПЕЧЕНИЕ ИСПОЛНЕНИЯ ОБЯЗАТЕЛЬСТВ … Не предусмотрено.».
COLLATERAL_NEGATIVE: tuple[str, ...] = (
    r"ОБЕСПЕЧЕНИЕ ИСПОЛНЕНИЯ ОБЯЗАТЕЛЬСТВ[^.]{0,80}Не предусмотрено",
    r"Обеспечение[^.]{0,80}не предусмотрен",
    r"необеспеченн\w*",
)
#: Круг инвесторов: площадка пишет про «определенный круг лиц».
QUALIFIED_POSITIVE: tuple[str, ...] = (
    r"адресован\w*[^.]{0,160}квалифицированн\w*\s+инвесторам",
    r"только[^.]{0,60}квалифицированн",
)


def _table_block(document: PdfDocument) -> str:
    """Фрагмент таблицы графика выплаты процентного дохода (до конца таблицы).

    Таблица занимает страницу целиком и может продолжаться на следующей,
    поэтому ``bounded_block`` добавляет продолжение, а ``TABLE_STOP`` обрывает
    сбор перед формулой дохода и юридическими разделами (иначе в даты выплат
    попали бы даты из соседних пунктов).
    """
    return bounded_block(
        document,
        TABLE_ANCHOR,
        stop_patterns=TABLE_STOP,
        max_chars=6000,
    )


def table_rows(block: str) -> tuple[tuple[date, date, Decimal | None], ...]:
    """Строки таблицы: ``(начало периода, дата выплаты, ставка)``.

    Поддерживает два варианта таблицы площадки: полный («начало / дни /
    выплата / ставка / доход») и компактный («начало / выплата / дни / ставка %»).
    Строки с неразборчивой датой пропускаются — догадываться нельзя.
    """
    rows: list[tuple[date, date, Decimal | None]] = []
    for match in ROW_RE.finditer(block):
        start = parse_numeric_date(match.group(1))
        payment = parse_numeric_date(match.group(3))
        if start is None or payment is None or payment <= start:
            continue
        rows.append((start, payment, parse_amount(match.group(4))))
    if rows:
        return tuple(rows)
    for match in COMPACT_ROW_RE.finditer(block):
        start = parse_numeric_date(match.group(1))
        payment = parse_numeric_date(match.group(2))
        if start is None or payment is None or payment <= start:
            continue
        rows.append((start, payment, parse_amount(match.group(4))))
    return tuple(rows)


class UralsibProfile(BaseTermsProfile):
    """Правила разбора решений о выпуске ПАО «БАНК УРАЛСИБ»."""

    name: ClassVar[str] = TEMPLATE
    issuer_section: ClassVar[str] = ISSUER_SECTION
    issuer_section_stop: ClassVar[tuple[str, ...]] = ISSUER_SECTION_STOP
    #: ИНН оператора в решении не публикуется, ОГРН оператора — в разделе 3.
    forbidden_inn: ClassVar[frozenset[str]] = frozenset({OPERATOR_INN})
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset({OPERATOR_OGRN})
    name_labels: ClassVar[tuple[str, ...]] = NAME_LABELS
    short_name_labels: ClassVar[tuple[str, ...]] = SHORT_NAME_LABELS
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY
    placement_labels: ClassVar[tuple[str, ...]] = PLACEMENT
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY
    collateral_negative: ClassVar[tuple[str, ...]] = COLLATERAL_NEGATIVE
    default_terms_patterns: ClassVar[tuple[str, ...]] = DEFAULT_TERMS
    qualified_positive: ClassVar[tuple[str, ...]] = QUALIFIED_POSITIVE

    # ------------------------------------------------------------------
    # Реквизиты эмитента (с отсечкой реквизитов оператора)
    # ------------------------------------------------------------------
    def issuer_requisites(self, document: PdfDocument) -> dict[str, str | None]:
        """Реквизиты эмитента из раздела 2, без реквизитов оператора ОИС.

        ИНН оператора в решении не приводится, а ОГРН ПАО «БАНК УРАЛСИБ»
        (1020280000190) стоит в разделе 3. Если эмитентом выступает сам Банк
        Уралсиб, его реквизиты — законные реквизиты эмитента, поэтому запрет
        снимается; для любого другого эмитента реквизиты оператора отсекаются.
        """
        section_text = section(document, self.issuer_section, self.issuer_section_stop)
        if not section_text:
            return {}
        cut = index_of_any(section_text, ISSUER_CUT)
        if cut is not None:
            section_text = section_text[:cut]
        name = value_after_any_label(section_text, self.name_labels)
        short_name = value_after_any_label(section_text, self.short_name_labels)
        is_operator = OPERATOR_NAME in f"{name or ''} {short_name or ''}".upper()
        return {
            "issuer_name": (clean_numbering(name) or None) if name else None,
            "issuer_short_name": (clean_numbering(short_name) or None) if short_name else None,
            "issuer_inn": issuer_inn(
                section_text, forbidden=frozenset() if is_operator else self.forbidden_inn
            ),
            "issuer_ogrn": issuer_ogrn(
                section_text, forbidden=frozenset() if is_operator else self.forbidden_ogrn
            ),
        }

    # ------------------------------------------------------------------
    # Параметры выпуска
    # ------------------------------------------------------------------
    def coupon(
        self, document: PdfDocument
    ) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
        """Тип купона и ставка: флоатер (КС ± спред), текст п. 5.10.2 или таблица.

        Ставки в таблице проверенных выпусков одинаковы для всех периодов.
        Если они различаются (нестандартный профиль дохода), ставка не
        выбирается: доменный валидатор переведёт выпуск в ``needs_extraction``.
        """
        for page in document.pages:
            spread = parse_floater_spread(flatten(page.text))
            if spread is not None:
                return CouponType.FLOATER, None, spread
        for page in document.pages:
            text = flatten(page.text)
            match = RATE_TEXT_RE.search(text)
            if match is None:
                continue
            value = parse_amount(match.group(1))
            if value is not None and 0 < value <= 100:
                return CouponType.FIXED, value, None

        rows = table_rows(_table_block(document))
        rates = {rate for _, _, rate in rows if rate is not None}
        if len(rates) == 1:
            rate = next(iter(rates))
            if rate is not None and 0 < rate <= 100:
                return CouponType.FIXED, rate, None
        return None, None, None

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """График из таблицы графика выплаты процентного дохода.

        Если таблицы нет (объявлен один процентный период), даты выплат пусты —
        решение о единственной выплате в дату погашения принимает
        :meth:`bullet_payments`.
        """
        rows = table_rows(_table_block(document))
        if not rows:
            return (), ()
        return tuple(start for start, _, _ in rows), tuple(payment for _, payment, _ in rows)

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата размещения: «(дата начала размещения ЦФА) 10.12.2026 в 10:00»."""
        value = first_any_date(document, self.placement_labels, window=200)
        if value is None and starts:
            return starts[0]
        return value

    def maturity(self, document: PdfDocument, payments: tuple[date, ...]) -> date | None:
        """Дата погашения: «5.5. Дата погашения ЦФА 09.06.2027 в 16:00»."""
        for page in document.pages:
            match = MATURITY_RE.search(flatten(page.text))
            if match is None:
                continue
            value = parse_numeric_date(match.group(1))
            if value is not None:
                return value
        return payments[-1] if payments else None

    def bullet_payments(self, document: PdfDocument, maturity: date) -> tuple[date, ...]:
        """Единственная выплата в дату погашения (один процентный период)."""
        for page in document.pages:
            text = flatten(page.text)
            if any(re.search(pattern, text, re.IGNORECASE) for pattern in SINGLE_PERIOD):
                return (maturity,)
        return ()


__all__ = [
    "COLLATERAL_NEGATIVE",
    "DEFAULT_TERMS",
    "ISSUER_SECTION",
    "MATURITY",
    "NOMINAL",
    "OPERATOR_INN",
    "OPERATOR_OGRN",
    "PLACEMENT",
    "QUANTITY",
    "SINGLE_PERIOD",
    "TABLE_ANCHOR",
    "TEMPLATE",
    "UralsibProfile",
    "table_rows",
]
