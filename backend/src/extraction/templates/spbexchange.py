"""Профиль разбора решений о выпуске ОИС «СПБ Биржа» (`ois_spbexchange`).

Шаблон восстановлен по реальным PDF (декабрь 2026): «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ
ФИНАНСОВЫХ АКТИВОВ № N (ЦИФРОВЫХ ПРАВ / ДОЛГОВЫХ ЦИФРОВЫХ ПРАВ, ВКЛЮЧАЮЩИХ
ДЕНЕЖНЫЕ ТРЕБОВАНИЯ)», 9–19 страниц. Реквизиты эмитента — раздел 2
(«Сведения об Эмитенте» или «Сведения о лице, выпускающем ЦФА (Эмитенте)»),
оператор — раздел 4: **ПАО «СПБ Биржа»** (ОГРН 1097800000440, ИНН 7801268965).
Реквизиты оператора в реквизиты эмитента не попадают, иначе карточка эмитента
и матчинг MOEX поедут по бирже.

Особенности записи, под которые написаны правила:

* количество — «Количество выпускаемых ЦФА составляет: 10 000 (десять тысяч)
  штук»;
* номинал — «Номинальная стоимость ЦФА … в размере 1 000 (одна тысяча) рублей»;
* даты — как ``02.09.2026``, так и «02 сентября 2026 года», ««03» июня
  2026 года»;
* ставка — «… на весь срок обращения ЦФА и составляет 17% годовых» либо
  «размер процентной ставки в процентах годовых, равный 25»;
* график — таблица расчётных периодов («Дата начала расчетного периода /
  Дата окончания расчетного периода»: дата выплаты — окончание периода);
  если период объявлен один и выплата идёт в дату погашения — это bullet
  (``payment_dates = (maturity_date,)``), а не выдуманный календарь;
* структурированные выпуски (доход зависит от базового актива: ОФЗ, курса,
  индекса) сознательно **не** разбираются: числа не выдумываются, выпуск
  остаётся ``needs_extraction``.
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
    NOMINAL_LABELS,
    PLACEMENT_LABELS,
    QUANTITY_LABELS,
    SCHEDULE_STOP,
    BaseTermsProfile,
    bounded_block,
    first_any_date,
    period_pairs,
    qualified_only,
)
from extraction.text import flatten, parse_amount

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "spbexchange_decision"

#: Раздел реквизитов эмитента: у площадки два варианта заголовка.
ISSUER_SECTION = r"Сведения о лице, выпускающем|Сведения об Эмитенте"
ISSUER_SECTION_STOP: tuple[str, ...] = (
    r"Электронный адрес Эмитента",
    r"Сайт Эмитента",
    r"Краткое описание деятельности",
    r"Сведения об Операторе",
)
#: Реквизиты оператора ОИС — ПАО «СПБ Биржа» (в решении о выпуске раздел 4).
OPERATOR_INN = "7801268965"
OPERATOR_OGRN = "1097800000440"

NOMINAL: tuple[str, ...] = (
    r"Номинальная стоимость ЦФА",
    r"Номинальная стоимость каждого (?:цифрового финансового актива|ЦФА)",
    r"фиксированную номинальную стоимость в размере",
    r"Номинальная стоимость 1 \(одного\) ЦФА",
    *NOMINAL_LABELS,
)

QUANTITY: tuple[str, ...] = (
    r"Количество выпускаемых ЦФА",
    r"Количество выпускаемых цифровых финансовых активов",
    *QUANTITY_LABELS,
)

PLACEMENT: tuple[str, ...] = (
    r"Дата и время начала размещения",
    r"начинается в \d{1,2}:\d{2}",
    r"Начало размещения",
    *PLACEMENT_LABELS,
)

MATURITY: tuple[str, ...] = (
    r"Датой погашения ЦФА является",
    r"Дата погашения ЦФА\s*[–—:]",
    r"Дата погашения ЦФА",
    *MATURITY_LABELS,
)

#: Ставка «составляет 17% годовых».
RATE_PERCENT_RE = re.compile(r"составляет\s+(\d+(?:[.,]\d+)?)\s*%\s*годовых", re.IGNORECASE)
#: Ставка в формуле: «размер процентной ставки в процентах годовых, равный 25».
RATE_EQUAL_RE = re.compile(
    r"процентн\w*\s+ставк\w*[^.]{0,80}?равн\w*\s+(\d+(?:[.,]\d+)?)", re.IGNORECASE
)
#: Заголовок таблицы расчётных периодов (в PDF слова рвутся переносом).
PERIOD_TABLE_ANCHOR = r"Дата начала\s+расч[её]тн\w*\s+периода"
#: Одна выплата в дату погашения.
BULLET_PATTERNS: tuple[str, ...] = (
    r"1 \(Од[а-яё]*\)\s+расч[её]тн\w*\s+период\s+и\s+1 \(Од[а-яё]*\)\s+периодическ\w*\s+выплат",
    r"1 \(Од[а-яё]*\)\s+выплат\w+[^.]{0,80}в Дату погашения",
    r"выплат\w*[^.]{0,80}на дату погашения",
)
#: Круг инвесторов: у площадки «ЦФА предназначены для лиц, являющихся квалами».
QUALIFIED_POSITIVE_SPB: tuple[str, ...] = (
    r"предназначен\w*[^.]{0,140}квалифицированн",
    r"только[^.]{0,60}квалифицированн",
)


class SpbexchangeProfile(BaseTermsProfile):
    """Правила разбора решений о выпуске ПАО «СПБ Биржа»."""

    name: ClassVar[str] = TEMPLATE
    issuer_section: ClassVar[str] = ISSUER_SECTION
    issuer_section_stop: ClassVar[tuple[str, ...]] = ISSUER_SECTION_STOP
    forbidden_inn: ClassVar[frozenset[str]] = frozenset({OPERATOR_INN})
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset({OPERATOR_OGRN})
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY
    placement_labels: ClassVar[tuple[str, ...]] = PLACEMENT
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY
    qualified_positive: ClassVar[tuple[str, ...]] = QUALIFIED_POSITIVE_SPB
    #: Площадка пишет и «по требованию Эмитента», и «по усмотрению Эмитента».
    call_anchors: ClassVar[tuple[str, ...]] = (
        r"досрочн\w*\s+(?:погашени|выкуп)\w*[^.]{0,60}по усмотрению Эмитента",
        r"по усмотрению Эмитента[^.]{0,60}досрочн\w*",
        *CALL_ANCHORS,
    )

    def coupon(
        self, document: PdfDocument
    ) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
        """Ставка купона: флоатер «КС ± спред», процент «составляет N% годовых».

        Проценты в тексте о неустойке и о структурированном доходе от базового
        актива сюда не попадают: для них нет ни явной ставки, ни формулы
        «КС ± спред», поэтому выпуск останется ``needs_extraction``.
        """
        for page in document.pages:
            floater = FLOATER_RE.search(flatten(page.text))
            if floater is None:
                continue
            value = parse_amount(floater.group(2))
            if value is not None:
                negative = floater.group(1) in ("-", "\u2212", "\u2013", "\u2014")
                return CouponType.FLOATER, None, (-value if negative else value)
        for pattern in (RATE_PERCENT_RE, RATE_EQUAL_RE):
            for page in document.pages:
                match = pattern.search(flatten(page.text))
                if match is None:
                    continue
                value = parse_amount(match.group(1))
                if value is not None and 0 < value <= 100:
                    return CouponType.FIXED, value, None
        return None, None, None

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """Таблица расчётных периодов: дата выплаты — окончание периода.

        Если таблицы нет (один период объявлен словами), даты выплат пусты —
        решение о выплате в дату погашения принимает :meth:`bullet_payments`.
        """
        block = bounded_block(
            document,
            PERIOD_TABLE_ANCHOR,
            stop_patterns=SCHEDULE_STOP,
            max_chars=2400,
        )
        pairs = period_pairs(block) if block else ()
        if pairs:
            return (
                tuple(start for start, _ in pairs),
                tuple(end for _, end in pairs),
            )
        return ((), ())

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата начала размещения: «приём заявок начинается в 09:30 … «03» июня 2026»."""
        value = first_any_date(document, self.placement_labels, window=200)
        if value is None and starts:
            return starts[0]
        return value

    def maturity(self, document: PdfDocument, payments: tuple[date, ...]) -> date | None:
        """Дата погашения: «Датой погашения ЦФА является 02 сентября 2026 года»."""
        value = first_any_date(document, self.maturity_labels, window=120)
        if value is None and payments:
            return payments[-1]
        return value

    def bullet_payments(self, document: PdfDocument, maturity: date) -> tuple[date, ...]:
        """Единственная выплата в дату погашения (если это прямо сказано)."""
        for page in document.pages:
            flat = flatten(page.text)
            if any(re.search(pattern, flat, re.IGNORECASE) for pattern in BULLET_PATTERNS):
                return (maturity,)
        return ()

    def qualified(self, document: PdfDocument) -> bool | None:
        """Круг инвесторов с учётом формулировки площадки."""
        return qualified_only(
            document, positive=self.qualified_positive, negative=self.qualified_negative
        )


__all__ = [
    "BULLET_PATTERNS",
    "ISSUER_SECTION",
    "MATURITY",
    "NOMINAL",
    "OPERATOR_INN",
    "OPERATOR_OGRN",
    "PLACEMENT",
    "QUANTITY",
    "TEMPLATE",
    "SpbexchangeProfile",
]
