"""Детерминированные правила извлечения параметров выпуска (без LLM).

Правила написаны под **реальные** шаблоны документов, скачанных с двух ОИС
(разведка реальных PDF, декабрь 2026):

* **ЦФА Хаб** — «Решение о выпуске цифровых финансовых активов № N»
  (13 страниц): эмитент и ОГРН в разделе 2, количество ЦФА в 5.1, цена
  приобретения в 5.4, дата начала размещения в 5.6, ставка и график — в 8–9,
  ответственность — в 11;
* **Токеон** — «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ПРАВ» (14–16 страниц): реквизиты
  эмитента в разделе 2 (ИНН, ОГРН), цена приобретения в 4.1, ставка
  (фикс или «КС + спред») и таблица процентных периодов в 3.6, досрочное
  погашение — в 6.2/6.3, обеспечение — в 9.1;
* **Токеон, «СПЕЦИАЛЬНЫЕ УСЛОВИЯ»** — сокращённый документ долгового выпуска:
  цена приобретения и дата погашения в 2.2/2.3, «досрочное погашение по
  требованию Эмитента/инвестора» в 2.5/2.6, «Обеспечение» в 4.1, график
  периодов — таблица раздела 2.5.

Экстрактор возвращает только найденные значения: если формулировка не
распознана, поле остаётся ``None``, а валидатор домена переводит выпуск в
``needs_extraction``. Числа не выдумываются.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

from domain.extraction import (
    LEGAL_CLAUSE_TITLES,
    ExtractedIssueTerms,
    LegalClauseCode,
    LegalClauseFlag,
)
from domain.money import HUNDRED
from domain.types import CouponType
from extraction.base import BasePdfExtractor
from extraction.reader import PdfDocument
from extraction.text import (
    amount_after,
    date_after,
    first_amount_after,
    flatten,
    is_negated,
    parse_amount,
    parse_percent,
    payment_dates_from_block,
    payments_per_year,
    period_starts_from_block,
    quote_around,
)

TEMPLATE_CFAHUB = "cfahub_decision"
TEMPLATE_TOKEON = "tokeon_decision"
TEMPLATE_TOKEON_SPECIAL = "tokeon_special_conditions"
TEMPLATE_UNKNOWN = "unknown"

#: Подписи раздела реквизитов эмитента и маркеры начала следующего раздела.
_ISSUER_SECTION = r"Сведения об Эмитенте"
_ISSUER_SECTION_STOP: dict[str, tuple[str, ...]] = {
    TEMPLATE_CFAHUB: (r"Сведения об Операторе", r"Сведения о лице, подписавшем"),
    TEMPLATE_TOKEON: (r"Сведения о выпуске", r"Сайт Эмитента"),
    TEMPLATE_TOKEON_SPECIAL: (r"Параметры ЦФА", r"Обеспечение"),
}

_NAME_LABEL = r"Полное наименование(?:\s+Эмитента)?"
_SHORT_NAME_LABEL = r"Сокращенное наименование(?:\s+Эмитента)?"
_NAME_STOP = (
    r"(?:\d+(?:\.\d+)*\.?\s*)?"
    r"(?:Сокращенное|Адрес|Сведения о государственной|Дата регистрации|"
    r"ОГРН|ИНН|Сайт|Лицо, подписавшее|Информация|Кредитный рейтинг|"
    r"Описание деятельности|Дополнительная информация)"
)

#: Откуда берётся номинал одного ЦФА в разных шаблонах.
_NOMINAL_LABELS = (
    r"Цена приобретения\s+1\s*\(одного\)\s*ЦФА",
    r"Цена приобретения\s+(?:ЦФА\s+)?при выпуске",
    r"Цена приобретения\s+(?:одного\s+)?цифрового права\s+при выпуске",
    r"Цена приобретения\s+одного\s+Цифрового права",
    # ОЗОН Капитал: «4.4. Цена приобретения: 1 000,00 российских рублей».
    r"Цена приобретения\s*:",
    r"Номинальная\s+стоимость\s*:",
)
_QUANTITY_LABELS = (
    r"Общее количество выпускаемых ЦФА[^:]{0,48}:",
    r"Предельное количество выпускаемых Цифровых прав",
    r"Максимальное количество ЦФА",
    r"Количество выпускаемых ЦФА",
)
_VOLUME_LABELS = (
    r"Объ[её]м выпуска",
    r"Общая сумма выпуска",
    r"Объ[её]м денежных требований",
)
_PLACEMENT_LABELS = (
    r"Дата и время начала размещения",
    r"Дата начала размещения",
    r"Начало размещения",
)
_MATURITY_LABELS = (
    r"Момент погашения",
    r"Дата погашения",
    r"Плановая дата погашения",
    r"Срок погашения",
)

#: Заголовки таблицы процентных периодов (даты идут парами).
_SCHEDULE_HEADERS = (
    r"Дата окончания процентного периода",
    r"Дата окончания периода",
    r"Купонн\w* период",
)
#: Текстовые маркеры конца таблицы выплат (числовые не используем: «10.03.2027»).
#: Оставляем только однозначные начала разделов: абзацы внутри таблицы
#: («Если Дата платежа последней…») не должны обрывать сбор дат.
_SCHEDULE_STOP = (
    r"Ответственность Эмитента",
    r"Событие нарушения",
    r"Событие дефолта",
    r"Порядок выплаты",
    r"Раскрытие информации",
    r"Информация о порядке",
)

#: Ключевые слова контекста, в котором процент — это ставка купона.
_RATE_CONTEXT = ("ставк", "купон", "процентн", "доход", "nom", "×")
_RATE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
#: Формула флоатера: «КС + 3,5%», «КС − 0,7%», «ключевая ставка – 1%».
_FLOATER_RE = re.compile(
    r"(?:КС|ключев\w*\s+ставк\w*)[^.]{0,60}?([+\-\u2212\u2013\u2014])\s*(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
_TERM_DAYS_RE = re.compile(r"Период обращения[^.]{0,40}?(\d+)\s+календарных\s+дн", re.IGNORECASE)

#: Отрицание для опционов: «не предусмотрено», «отсутствует», «не вправе».
#: Формулировки «не может заявить о досрочном погашении части выпуска» — это
#: ограничение, а не отсутствие права, поэтому в маркеры не входят.
_OPTION_NEGATION = ("не предусмотрен", "не предусматрива", "отсутству", "не вправе")

_OPTION_ANCHORS: tuple[tuple[LegalClauseCode, str], ...] = (
    (
        LegalClauseCode.CALL_OPTION,
        r"досрочн\w*\s+(?:погашени|выкуп|исполнени)\w*[^.]{0,90}по требованию Эмитента",
    ),
    (LegalClauseCode.CALL_OPTION, r"по требованию Эмитента[^.]{0,90}досрочн\w*"),
    (LegalClauseCode.CALL_OPTION, r"Эмитент вправе заявить о досрочном погашении"),
    (LegalClauseCode.CALL_OPTION, r"право Эмитента[^.]{0,60}досрочн\w*"),
    (
        LegalClauseCode.PUT_OPTION,
        r"досрочн\w*\s+(?:погашени|выкуп|исполнени)\w*[^.]{0,90}по требованию "
        r"(?:Владельца|владельца|инвестора|Инвестора|Кредитора|кредитора)",
    ),
    (
        LegalClauseCode.PUT_OPTION,
        r"по требованию (?:Владельца|владельца|инвестора|Инвестора|Кредитора|кредитора)"
        r"[^.]{0,90}досрочн\w*",
    ),
    (LegalClauseCode.PUT_OPTION, r"(?:Владелец|Кредитор) вправе[^.]{0,90}досрочн\w*"),
    (LegalClauseCode.PUT_OPTION, r"право требовать досрочн\w*"),
)

_COLLATERAL_NEGATIVE = (
    r"Сведения об обеспечении[^.]{0,160}отсутству",
    r"Вид обеспечения[^.]{0,80}не предусмотрен",
    r"Обеспечение[^.]{0,80}не предусмотрен",
    r"необеспеченн\w*",
    r"не обеспечен\w*",
)
_COLLATERAL_POSITIVE = (
    r"Вид обеспечения[^.]{0,80}(?:Поручительство|Залог|независим\w*\s+гаранти)",
    r"обеспечивается[^.]{0,40}(?:залогом|поручительством|независимой гарантией)",
    r"обеспечение[^.]{0,60}(?:залог|поручительств)",
)
_DEFAULT_TERMS_PATTERNS = (
    r"Ответственность Эмитента",
    r"Событие нарушения",
    r"Событие дефолта",
    r"неустойк\w*",
)


def detect_template(document: PdfDocument) -> str:
    """Определить шаблон документа по заголовкам первых страниц."""
    head = flatten(" ".join(page.text for page in document.pages[:3])).lower()
    if "специальные условия" in head and (
        "долговых цифровых" in head or " цифровых финансовых активов" in head
    ):
        return TEMPLATE_TOKEON_SPECIAL
    if "решение о выпуске цифровых прав" in head:
        return TEMPLATE_TOKEON
    if "решение о выпуске цифровых финансовых активов" in head:
        # Каталог ЦФА Хаб: заголовок однозначно площадочный (в т.ч. вариант
        # «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ» у ОЗОН Капитал).
        return TEMPLATE_CFAHUB
    if "токеон" in head or "токены" in head:
        return TEMPLATE_TOKEON
    return TEMPLATE_UNKNOWN


def _index_of_any(text: str, patterns: tuple[str, ...], *, start: int = 0) -> int | None:
    """Индекс первого вхождения любого из шаблонов (регистронезависимо)."""
    positions = [
        match.start()
        for pattern in patterns
        if (match := re.search(pattern, text[start:], re.IGNORECASE)) is not None
    ]
    return start + min(positions) if positions else None


def _section(document: PdfDocument, start_pattern: str, stop_patterns: tuple[str, ...]) -> str:
    """Вырезать текстовый раздел: от подписи до маркера следующего раздела.

    Раздел может начинаться на одной странице и продолжаться на следующей —
    тогда к нему добавляется начало следующей страницы до маркера-стопа.
    """
    for page in document.pages:
        flat = flatten(page.text)
        start = re.search(start_pattern, flat, re.IGNORECASE)
        if start is None:
            continue
        tail = flat[start.start() :]
        stop = _index_of_any(tail, stop_patterns)
        if stop is not None:
            return tail[:stop]
        following = flatten(document.page_text(page.page_number + 1))
        if not following:
            return tail
        stop_next = _index_of_any(following, stop_patterns)
        return f"{tail} {following[:stop_next] if stop_next is not None else following}"
    return ""


def _value_after_label(text: str, label: str, stop: str = _NAME_STOP) -> str | None:
    """Значение поля: текст после подписи до следующей подписи/раздела."""
    match = re.search(label, text, re.IGNORECASE)
    if match is None:
        return None
    tail = text[match.end() :]
    end = _index_of_any(tail, (stop,))
    value = (tail[:end] if end is not None else tail[:300]).strip(" .:;,—-")
    return value or None


def _first_amount(
    document: PdfDocument, labels: tuple[str, ...], *, window: int = 160
) -> Decimal | None:
    """Первая сумма по списку подписей.

    Порядок обхода — **по приоритету подписи**, затем по страницам: иначе
    определение термина на первой странице («Номинальная стоимость — это цена
    приобретения 1 ЦФА») перебивало бы фактическое значение в разделе 5.4.
    """
    for label in labels:
        for page in document.pages:
            flat = flatten(page.text)
            value = amount_after(flat, label, window=window)
            if value is not None:
                return value
    return None


def _first_date(
    document: PdfDocument, labels: tuple[str, ...], *, window: int = 160
) -> date | None:
    """Первая дата по списку подписей (приоритет — порядок подписей)."""
    for label in labels:
        for page in document.pages:
            flat = flatten(page.text)
            value = date_after(flat, label, window=window)
            if value is not None:
                return value
    return None


def _quantity(document: PdfDocument) -> int | None:
    """Количество выпускаемых ЦФА (для объёма используется максимум)."""
    for page in document.pages:
        flat = flatten(page.text)
        for label in _QUANTITY_LABELS:
            value = amount_after(flat, label, window=120)
            if value is not None and value == value.to_integral_value() and value > 0:
                return int(value)
    return None


def _issue_volume(document: PdfDocument) -> Decimal | None:
    """Объём выпуска, если он прямо указан в документе (иначе считается)."""
    for page in document.pages:
        flat = flatten(page.text)
        value = first_amount_after(flat, _VOLUME_LABELS, window=120)
        if value is not None and value > 0:
            return value
    return None


def _coupon(document: PdfDocument) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
    """Тип купона, ставка и спред флоатера.

    Флоатер определяется по формуле «КС ± спред», фиксированная ставка — по
    проценту в контексте ставки купона («процентная ставка, равная 24%
    годовых», «I = Nom × 16,0% / 365»). Проценты вне этого контекста
    (неустойка 0,05%, достаточность капитала 12%) игнорируются.
    """
    for page in document.pages:
        flat = flatten(page.text)
        floater = _FLOATER_RE.search(flat)
        if floater is not None:
            value = parse_amount(floater.group(2))
            if value is not None:
                negative = floater.group(1) in ("-", "\u2212", "\u2013", "\u2014")
                spread = -value if negative else value
                return CouponType.FLOATER, None, spread
    for page in document.pages:
        flat = flatten(page.text)
        for match in _RATE_RE.finditer(flat):
            prefix = flat[max(0, match.start() - 140) : match.start()].lower()
            if not any(keyword in prefix for keyword in _RATE_CONTEXT):
                continue
            value = parse_percent(match.group(0))
            # 100 % в формулах («... / (365 * 100%)») — множитель, а не ставка.
            if value is None or not 0 < value < 100:
                continue
            return CouponType.FIXED, value, None
    return None, None, None


def _clean_numbering(value: str) -> str:
    """Убрать висящие номера пунктов («2.2.», «4.1.») из значения."""
    return re.sub(r"\s*\d+(?:\.\d+)*\.?\s*$", "", value).strip(" .:;,—-")


def _schedule(document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
    """Даты начала периодов и даты выплат из таблицы процентных периодов."""
    for index, page in enumerate(document.pages):
        flat = flatten(page.text)
        header = _index_of_any(flat, _SCHEDULE_HEADERS)
        if header is None:
            continue
        block = flat[header:]
        for following_page in document.pages[index + 1 : index + 4]:
            following = flatten(following_page.text)
            stop = _index_of_any(following, _SCHEDULE_STOP)
            block = f"{block} {following[:stop] if stop is not None else following}"
            if stop is not None:
                break
        stop_here = _index_of_any(block, _SCHEDULE_STOP)
        if stop_here is not None:
            block = block[:stop_here]
        payments = payment_dates_from_block(block)
        if payments:
            return period_starts_from_block(block), payments
    return (), ()


def _issuer_requisites(document: PdfDocument, template: str) -> dict[str, str | None]:
    """Реквизиты эмитента: наименование, ИНН и ОГРН.

    Раздел ограничивается маркером «Кредитный рейтинг»: в шаблонах ЦФА Хаб там
    указывается **ИНН рейтингового агентства** (например, АО «Эксперт РА»), и
    принимать его за ИНН эмитента нельзя.
    """
    section = _section(document, _ISSUER_SECTION, _ISSUER_SECTION_STOP.get(template, ()))
    if not section:
        return {}
    cut = _index_of_any(section, (r"Кредитный рейтинг", r"Описание деятельности"))
    if cut is not None:
        section = section[:cut]

    name = _value_after_label(section, _NAME_LABEL)
    short_name = _value_after_label(section, _SHORT_NAME_LABEL)
    inn_match = re.search(r"ИНН\s*:?\s*(\d{10}(?:\d{2})?)", section)
    ogrn_match = re.search(r"ОГРН\s*:?\s*(\d{13}(?:\d{2})?)", section)
    ogrn = ogrn_match.group(1) if ogrn_match is not None else None
    if ogrn is None:
        # В таблицах Токеона подпись «ОГРН» может стоять до даты регистрации:
        # тогда берём первое 13-значное число (контрольную сумму проверит домен).
        candidates = re.findall(r"(?<!\d)(\d{13})(?!\d)", section)
        ogrn = candidates[0] if candidates else None
    return {
        "issuer_name": (_clean_numbering(name) or None) if name else None,
        "issuer_short_name": (_clean_numbering(short_name) or None) if short_name else None,
        "issuer_inn": inn_match.group(1) if inn_match is not None else None,
        "issuer_ogrn": ogrn,
    }


def _term_days(document: PdfDocument) -> int | None:
    """Срок обращения в календарных днях («Период обращения: 365 дней»)."""
    for page in document.pages:
        match = _TERM_DAYS_RE.search(flatten(page.text))
        if match is not None:
            days = int(match.group(1))
            if 1 <= days <= 3650:
                return days
    return None


def _is_qualified_only(document: PdfDocument) -> bool | None:
    """Круг инвесторов: только квалифицированные или доступно всем."""
    positive = (
        r"адресовано[^.]{0,160}квалифицированными инвесторами",
        r"только[^.]{0,60}квалифицированн",
        r"могут приобретать только[^.]{0,60}квалифицированн",
    )
    negative = (
        r"Доступно неквалифицированным инвесторам",
        r"могут приобретать неквалифицированные инвесторы",
    )
    for page in document.pages:
        flat = flatten(page.text)
        positive_hit = _index_of_any(flat, positive)
        negative_hit = _index_of_any(flat, negative)
        if positive_hit is None and negative_hit is None:
            continue
        return bool(
            positive_hit is not None and (negative_hit is None or positive_hit < negative_hit)
        )
    return None


def _option_flag(document: PdfDocument, code: LegalClauseCode) -> LegalClauseFlag | None:
    """Найти опцион (call/put) и определить, предусмотрен он или исключён."""
    patterns = tuple(pattern for item_code, pattern in _OPTION_ANCHORS if item_code is code)
    for page in document.pages:
        flat = flatten(page.text)
        hits = [
            (match.start(), match.end())
            for pattern in patterns
            if (match := re.search(pattern, flat, re.IGNORECASE)) is not None
        ]
        if not hits:
            continue
        start, end = min(hits)
        detected = not is_negated(flat[end : end + 120], markers=_OPTION_NEGATION)
        return LegalClauseFlag(
            code=code,
            title=LEGAL_CLAUSE_TITLES[code],
            detected=detected,
            quote=quote_around(flat, start, end),
            page=page.page_number,
        )
    return None


def _collateral_flag(document: PdfDocument) -> LegalClauseFlag | None:
    """Обеспечение выпуска: залог/поручительство или явное «без обеспечения»."""
    for page in document.pages:
        flat = flatten(page.text)
        negative = _index_of_any(flat, _COLLATERAL_NEGATIVE)
        positive = _index_of_any(flat, _COLLATERAL_POSITIVE)
        if negative is None and positive is None:
            continue
        detected = positive is not None and (negative is None or positive < negative)
        anchor = positive if detected else negative
        if anchor is None:  # pragma: no cover - защита от рассинхронизации условий
            continue
        return LegalClauseFlag(
            code=LegalClauseCode.COLLATERAL_OR_GUARANTEE,
            title=LEGAL_CLAUSE_TITLES[LegalClauseCode.COLLATERAL_OR_GUARANTEE],
            detected=detected,
            quote=quote_around(flat, anchor, anchor + 40),
            page=page.page_number,
        )
    return None


def _default_terms_flag(document: PdfDocument) -> LegalClauseFlag | None:
    """Условия неисполнения обязательств и ответственность эмитента.

    Приоритет — раздел «Ответственность Эмитента»: определение термина
    «Событие нарушения» тоже подходит, но оно менее информативно для инвестора.
    """
    for pattern in _DEFAULT_TERMS_PATTERNS:
        for page in document.pages:
            flat = flatten(page.text)
            anchor = _index_of_any(flat, (pattern,))
            if anchor is None:
                continue
            return LegalClauseFlag(
                code=LegalClauseCode.DEFAULT_TERMS,
                title=LEGAL_CLAUSE_TITLES[LegalClauseCode.DEFAULT_TERMS],
                detected=True,
                quote=quote_around(flat, anchor, anchor + 40),
                page=page.page_number,
            )
    return None


class DeterministicPdfExtractor(BasePdfExtractor):
    """Локальный экстрактор на правилах (PyMuPDF + регулярные выражения).

    Работает полностью офлайн: ни сети, ни LLM, ни платных API. Результат —
    кандидатные значения и цитаты из документа; решение о полноте принимает
    доменный валидатор :func:`domain.extraction.validate_extracted_terms`.
    """

    slug = "deterministic"

    def extract(self, document: PdfDocument) -> ExtractedIssueTerms:
        """Извлечь параметры выпуска и юридические оговорки из текста PDF."""
        template = detect_template(document)
        clauses = tuple(
            flag
            for flag in (
                _option_flag(document, LegalClauseCode.CALL_OPTION),
                _option_flag(document, LegalClauseCode.PUT_OPTION),
                _collateral_flag(document),
                _default_terms_flag(document),
            )
            if flag is not None
        )
        base = ExtractedIssueTerms(
            document_pages=document.page_count,
            document_chars=document.total_chars,
            is_scanned=document.is_scanned,
            source_template=template,
            legal_clauses=clauses,
        )
        if document.is_scanned:
            return base

        requisites = _issuer_requisites(document, template)
        nominal = _first_amount(document, _NOMINAL_LABELS)
        quantity = _quantity(document)
        volume = _issue_volume(document)
        coupon_type, coupon_rate, floater_spread = _coupon(document)

        starts, payment_dates = _schedule(document)
        placement = _first_date(document, _PLACEMENT_LABELS)
        if template == TEMPLATE_TOKEON_SPECIAL and starts:
            # В «Специальных условиях» дата размещения — начало первого
            # процентного периода (даты приёма заявок на неё не влияют).
            placement = starts[0]
        elif placement is None and starts:
            placement = starts[0]

        maturity = _first_date(document, _MATURITY_LABELS) or (
            payment_dates[-1] if payment_dates else None
        )
        term_days = _term_days(document)
        if maturity is None and placement is not None and term_days is not None:
            # «Период обращения: 365 календарных дней» + дата размещения —
            # это прямое следствие двух извлечённых значений, а не домысел.
            maturity = placement + timedelta(days=term_days)

        if placement is not None and maturity is not None and payment_dates:
            payment_dates = tuple(item for item in payment_dates if placement < item <= maturity)
            # В решениях обоих ОИС погашение совпадает с последней датой графика.
            # Если после обрезки последняя выплата не равна дате погашения,
            # график извлечён не полностью — лучше не считать доходность.
            if payment_dates and payment_dates[-1] != maturity:
                payment_dates = ()

        if nominal is not None and coupon_type is None:
            full_text = flatten(" ".join(page.text for page in document.pages)).lower()
            coupon_type = CouponType.DISCOUNT if "дисконт" in full_text else None

        return replace(
            base,
            issuer_inn=requisites.get("issuer_inn"),
            issuer_ogrn=requisites.get("issuer_ogrn"),
            issuer_name=requisites.get("issuer_name"),
            issuer_short_name=requisites.get("issuer_short_name"),
            nominal=nominal,
            quantity=quantity,
            issue_volume=volume,
            # Номинал = цена приобретения одного ЦФА в обоих шаблонах,
            # поэтому размещение считается по номиналу (100 %).
            placement_price_percent=HUNDRED if nominal is not None else None,
            coupon_type=coupon_type,
            coupon_rate=coupon_rate,
            floater_spread=floater_spread,
            payments_per_year=payments_per_year(payment_dates),
            placement_date=placement,
            maturity_date=maturity,
            payment_dates=payment_dates,
            is_qualified_only=_is_qualified_only(document),
        )


__all__ = [
    "TEMPLATE_CFAHUB",
    "TEMPLATE_TOKEON",
    "TEMPLATE_TOKEON_SPECIAL",
    "TEMPLATE_UNKNOWN",
    "DeterministicPdfExtractor",
    "detect_template",
]
