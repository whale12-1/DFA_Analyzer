"""Общие хелперы разбора «Решений о выпуске» и базовый конвейер профиля.

Пакет ``extraction.templates`` — набор профилей разбора под реальные шаблоны
площадок ОИС. Здесь живёт всё, что не зависит от конкретной площадки:

* поиск значений по подписям полей (суммы, проценты, даты, в т.ч. русские
  «02 сентября 2026 года»);
* реквизиты эмитента с отсечкой реквизитов **оператора ОИС** (ИНН/ОГРН
  СПБ Биржи, ВТБ Капитал Трейдинг и т.п.) и рейтинговых агентств;
* юридические оговорки (call/put, обеспечение, ответственность) с короткой
  точной цитатой 150–300 символов и номером страницы;
* базовый конвейер :class:`BaseTermsProfile`: подкласс задаёт только
  шаблонные куски (подписи, маркеры разделов), а сборка DTO общая.

Правила конкретных площадок — в модулях пакета: :mod:`templates.cfahub`,
:mod:`templates.tokeon`, :mod:`templates.spbexchange`, :mod:`templates.vtb`.
Ни один профиль не выдумывает числа: ненайденное поле остаётся ``None``, а
вердикт (``needs_extraction``) выносит доменный валидатор.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import ClassVar, Protocol

from domain.extraction import (
    LEGAL_CLAUSE_TITLES,
    ExtractedIssueTerms,
    LegalClauseCode,
    LegalClauseFlag,
)
from domain.money import HUNDRED
from domain.types import CouponType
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

#: Подписи раздела реквизитов эмитента (шаблоны площадок отличаются).
ISSUER_SECTION_LEGACY = r"Сведения об Эмитенте"
#: Маркеры, после которых в разделе начинаются данные рейтинговых агентств
#: (в ЦФА Хаб там стоит **ИНН агентства**, а не эмитента).
ISSUER_CUT = (r"Кредитный рейтинг", r"Описание деятельности")

NAME_LABELS: tuple[str, ...] = (
    r"Полное наименование(?: Эмитента)?",
    r"Полное фирменное наименование Эмитента(?: на русском языке)?",
)
SHORT_NAME_LABELS: tuple[str, ...] = (
    r"Сокращенное наименование(?: Эмитента)?",
    r"Сокращенное фирменное наименование Эмитента(?: на русском языке)?",
    r"Сокращ[её]нное наименование(?: Эмитента)?",
)
_NAME_STOP = (
    r"(?:\d+(?:\.\d+)*\.?\s*)?"
    r"(?:Сокращенное|Сокращ[её]нное|Адрес|Место нахождения|Юридический|"
    r"Сведения о государственной|Дата государственной регистрации|Дата регистрации|"
    r"Наименование регистрирующего органа|"
    r"ОГРН|ИНН|Сайт|Лицо, подписавшее|Информация|Кредитный рейтинг|"
    r"Описание деятельности|Дополнительная информация|Электронный адрес|Телефон)"
)

#: Откуда берётся номинал одного ЦФА в разных шаблонах.
NOMINAL_LABELS: tuple[str, ...] = (
    r"Цена приобретения\s+1\s*\(одного\)\s*ЦФА",
    r"Цена приобретения\s+(?:ЦФА\s+)?при выпуске",
    r"Цена приобретения\s+(?:одного\s+)?цифрового права\s+при выпуске",
    r"Цена приобретения\s+одного\s+Цифрового права",
    # ОЗОН Капитал: «4.4. Цена приобретения: 1 000,00 российских рублей».
    r"Цена приобретения\s*:",
    r"Номинальная\s+стоимость\s*:",
)
QUANTITY_LABELS: tuple[str, ...] = (
    r"Общее количество выпускаемых ЦФА[^:]{0,48}:",
    r"Предельное количество выпускаемых Цифровых прав",
    r"Максимальное количество ЦФА",
    r"Количество выпускаемых ЦФА",
)
VOLUME_LABELS: tuple[str, ...] = (
    r"Объ[её]м выпуска",
    r"Общая сумма выпуска",
    r"Объ[её]м денежных требований",
)
PLACEMENT_LABELS: tuple[str, ...] = (
    r"Дата и время начала размещения",
    r"Дата начала размещения",
    r"Начало размещения",
)
MATURITY_LABELS: tuple[str, ...] = (
    r"Момент погашения",
    r"Дата погашения",
    r"Плановая дата погашения",
    r"Срок погашения",
)

#: Заголовки таблицы процентных периодов (даты идут парами).
#: Общий «Купонный период» сюда не входит: на стр. 2 (в глоссарии терминов) он
#: перебивал таблицу раздела 9.2 и тянул даты законов/регистрации эмитента.
SCHEDULE_HEADERS: tuple[str, ...] = (
    r"Дата окончания\s+(?:процентного|купонного|расч[её]тного)\s+периода",
    r"Дата окончания\s+периода",
    r"Дата начала\s+(?:\([^)]*\)\s+)?и\s+(?:дата\s+)?окончания\s+(?:\([^)]*\)\s+)?"
    r"(?:процентного|купонного|расч[её]тного)\s+периода",
)
#: Текстовые маркеры конца таблицы выплат (числовые не используем: «10.03.2027»).
#: Оставляем только однозначные начала разделов: абзацы внутри таблицы
#: («Если Дата платежа последней…») не должны обрывать сбор дат.
SCHEDULE_STOP: tuple[str, ...] = (
    r"Ответственность Эмитента",
    r"Событие нарушения",
    r"Событие дефолта",
    r"Порядок выплаты",
    r"Раскрытие информации",
    r"Информация о порядке",
)

#: Ключевые слова контекста, в котором процент — это ставка купона.
RATE_CONTEXT = ("ставк", "купон", "процентн", "доход", "nom", "×")
RATE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
#: Формула флоатера: «КС + 3,5%», «КС − 0,7%», «ключевая ставка – 1%».
FLOATER_RE = re.compile(
    r"(?:КС|ключев\w*\s+ставк\w*)[^.]{0,60}?([+\-\u2212\u2013\u2014])\s*(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
#: Флоатер словами: «ключевой ставки …, увеличенной на 1,5%», «уменьшенная на 1 %».
FLOATER_WORDS_RE = re.compile(
    r"(?:КС|ключев\w*\s+ставк\w*)[^.]{0,160}?"
    r"(увеличен\w*|уменьшен\w*|плюс|минус)\s*(?:на\s*)?(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
TERM_DAYS_RE = re.compile(
    r"Период обращения[^.]{0,40}?(\d+)\s*(?:\([^)]+\)\s*)?календарн\w*\s+дн?(?:ей|я|ень)",
    re.IGNORECASE,
)

#: Отрицание для опционов: «не предусмотрено», «отсутствует», «не вправе».
#: Формулировки «не может заявить о досрочном погашении части выпуска» — это
#: ограничение, а не отсутствие права, поэтому в маркеры не входят.
OPTION_NEGATION = ("не предусмотрен", "не предусматрива", "отсутству", "не вправе")

#: Якоря call-опциона (досрочное погашение/выкуп по инициативе эмитента).
CALL_ANCHORS: tuple[str, ...] = (
    r"досрочн\w*\s+(?:погашени|выкуп|исполнени)\w*[^.]{0,90}по требованию Эмитента",
    r"по требованию Эмитента[^.]{0,90}досрочн\w*",
    r"Эмитент вправе заявить о досрочном погашении",
    r"право Эмитента[^.]{0,60}досрочн\w*",
)
#: Якоря put-опциона (досрочное погашение по требованию владельца ЦФА).
PUT_ANCHORS: tuple[str, ...] = (
    r"досрочн\w*\s+(?:погашени|выкуп|исполнени)\w*[^.]{0,90}по требованию "
    r"(?:Владельца|владельца|Обладателя|обладателя|инвестора|Инвестора|Кредитора|кредитора)",
    r"по требованию "
    r"(?:Владельца|владельца|Обладателя|обладателя|инвестора|Инвестора|Кредитора|кредитора)"
    r"[^.]{0,90}досрочн\w*",
    r"(?:Владелец|Обладатель|Кредитор) вправе[^.]{0,90}досрочн\w*",
    r"право требовать досрочн\w*",
)

COLLATERAL_NEGATIVE: tuple[str, ...] = (
    r"Сведения об обеспечении[^.]{0,160}отсутству",
    r"Вид обеспечения[^.]{0,80}не предусмотрен",
    r"Обеспечение[^.]{0,80}не предусмотрен",
    r"необеспеченн\w*",
    r"не обеспечен\w*",
)
COLLATERAL_POSITIVE: tuple[str, ...] = (
    r"Вид обеспечения[^.]{0,80}(?:Поручительство|Залог|независим\w*\s+гаранти)",
    r"обеспечивается[^.]{0,40}(?:залогом|поручительством|независимой гарантией)",
    r"обеспечение[^.]{0,60}(?:залог|поручительств)",
)
DEFAULT_TERMS_PATTERNS: tuple[str, ...] = (
    r"Ответственность Эмитента",
    r"Событие нарушения",
    r"Событие дефолта",
    r"неустойк\w*",
)

#: Шаблоны круга инвесторов: «только для квалов» / «доступно всем».
QUALIFIED_POSITIVE: tuple[str, ...] = (
    r"адресовано[^.]{0,160}квалифицированными инвесторами",
    r"только[^.]{0,60}квалифицированн",
    r"могут приобретать только[^.]{0,60}квалифицированн",
    r"предназначен\w*[^.]{0,140}квалифицированн",
)
QUALIFIED_NEGATIVE: tuple[str, ...] = (
    r"Доступно неквалифицированным инвесторам",
    r"могут приобретать неквалифицированные инвесторы",
)

#: Родительный падеж месяцев — так даты пишут в решениях о выпуске.
RU_MONTHS: dict[str, int] = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
}
#: «02 сентября 2026 года», ««03» июня 2026 г.», «9 мая 2027».
RU_DATE_RE = re.compile(
    r"(\d{1,2})[»\"]?\s+(" + "|".join(RU_MONTHS) + r")\s+(\d{4})",
    re.IGNORECASE,
)


def index_of_any(text: str, patterns: tuple[str, ...], *, start: int = 0) -> int | None:
    """Индекс первого вхождения любого из шаблонов (регистронезависимо)."""
    positions = [
        match.start()
        for pattern in patterns
        if (match := re.search(pattern, text[start:], re.IGNORECASE)) is not None
    ]
    return start + min(positions) if positions else None


def section(document: PdfDocument, start_pattern: str, stop_patterns: tuple[str, ...]) -> str:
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
        stop = index_of_any(tail, stop_patterns)
        if stop is not None:
            return tail[:stop]
        following = flatten(document.page_text(page.page_number + 1))
        if not following:
            return tail
        stop_next = index_of_any(following, stop_patterns)
        return f"{tail} {following[:stop_next] if stop_next is not None else following}"
    return ""


def clean_numbering(value: str) -> str:
    """Убрать висящие номера пунктов («2.2.», «4.1.») из значения."""
    return re.sub(r"\s*\d+(?:\.\d+)*\.?\s*$", "", value).strip(" .:;,—-")


def bounded_block(
    document: PdfDocument,
    start_pattern: str,
    *,
    stop_patterns: tuple[str, ...] = (),
    max_chars: int = 2000,
) -> str:
    """Текст от подписи раздела: текущая страница + начало следующей, с лимитом.

    Нужен для таблиц, которые могут продолжаться на следующей странице, но не
    должны «утекать» в соседние разделы: длина ограничена ``max_chars``, а
    сбор обрывается на первом стоп-маркере.
    """
    for index, page in enumerate(document.pages):
        flat = flatten(page.text)
        start = re.search(start_pattern, flat, re.IGNORECASE)
        if start is None:
            continue
        block = flat[start.start() :]
        if len(block) < max_chars:
            following = flatten(document.page_text(page.page_number + 1))
            if following and index + 1 < len(document.pages):
                block = f"{block} {following}"
        stop = index_of_any(block, stop_patterns, start=1)
        if stop is not None:
            block = block[:stop]
        return block[:max_chars]
    return ""


def value_after_label(text: str, label: str, stop: str = _NAME_STOP) -> str | None:
    """Значение поля: текст после подписи до следующей подписи/раздела."""
    match = re.search(label, text, re.IGNORECASE)
    if match is None:
        return None
    tail = text[match.end() :]
    end = index_of_any(tail, (stop,))
    value = (tail[:end] if end is not None else tail[:300]).strip(" .:;,—-")
    return value or None


def value_after_any_label(text: str, labels: tuple[str, ...], stop: str = _NAME_STOP) -> str | None:
    """Значение по первому сработавшему варианту подписи поля."""
    for label in labels:
        value = value_after_label(text, label, stop=stop)
        if value is not None:
            return value
    return None


def first_amount(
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


def first_date(document: PdfDocument, labels: tuple[str, ...], *, window: int = 160) -> date | None:
    """Первая дата по списку подписей (приоритет — порядок подписей)."""
    for label in labels:
        for page in document.pages:
            flat = flatten(page.text)
            value = date_after(flat, label, window=window)
            if value is not None:
                return value
    return None


def quantity_from_labels(
    document: PdfDocument, labels: tuple[str, ...] = QUANTITY_LABELS, *, window: int = 120
) -> int | None:
    """Количество выпускаемых ЦФА (приоритет — порядок подписей, затем страницы)."""
    for label in labels:
        for page in document.pages:
            flat = flatten(page.text)
            value = amount_after(flat, label, window=window)
            if value is not None and value == value.to_integral_value() and value > 0:
                return int(value)
    return None


def volume_from_labels(
    document: PdfDocument, labels: tuple[str, ...] = VOLUME_LABELS
) -> Decimal | None:
    """Объём выпуска, если он прямо указан в документе (иначе считается)."""
    for page in document.pages:
        flat = flatten(page.text)
        value = first_amount_after(flat, labels, window=120)
        if value is not None and value > 0:
            return value
    return None


def term_days(document: PdfDocument) -> int | None:
    """Срок обращения в календарных днях («Период обращения: 365 дней»)."""
    for page in document.pages:
        match = TERM_DAYS_RE.search(flatten(page.text))
        if match is not None:
            days = int(match.group(1))
            if 1 <= days <= 3650:
                return days
    return None


def parse_ru_date(raw: str) -> date | None:
    """Разобрать русскую дату: «2 сентября 2026 года», ««03» июня 2026 г.»."""
    match = RU_DATE_RE.search(raw)
    if match is None:
        return None
    month = RU_MONTHS.get(match.group(2).lower())
    if month is None:  # pragma: no cover - защита от рассинхронизации словаря
        return None
    try:
        parsed = date(int(match.group(3)), month, int(match.group(1)))
    except ValueError:
        return None
    return parsed if 1990 <= parsed.year <= 2100 else None


NUMERIC_DATE_RE = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")


def parse_numeric_date(raw: str) -> date | None:
    """Дата ``dd.mm.yyyy`` во фрагменте, в том числе с суффиксом («26.03.2025г.»).

    :func:`extraction.text.parse_date` требует границу слова после года, поэтому
    запись «26.03.2025г.» (частая у ВТБ) через неё не разбирается.
    """
    match = NUMERIC_DATE_RE.search(raw)
    if match is None:
        return None
    try:
        parsed = date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    except ValueError:
        return None
    return parsed if 1990 <= parsed.year <= 2100 else None


def any_date_after(text: str, label: str, *, window: int = 120) -> date | None:
    """Дата после подписи в любой записи: ``dd.mm.yyyy`` или «02 сентября 2026»."""
    match = re.search(label, text, re.IGNORECASE)
    if match is None:
        return None
    fragment = text[match.end() : match.end() + window]
    return parse_numeric_date(fragment) or parse_ru_date(fragment)


def first_any_date(
    document: PdfDocument, labels: tuple[str, ...], *, window: int = 120
) -> date | None:
    """Первая дата (числовая или русская) по списку подписей."""
    for label in labels:
        for page in document.pages:
            value = any_date_after(flatten(page.text), label, window=window)
            if value is not None:
                return value
    return None


def parse_floater_spread(text: str) -> Decimal | None:
    """Извлечь спред флоатера к ключевой ставке (символьный ``±`` или словами).

    Поддерживаются формулы ``КС + 3,5%``, ``КС − 0,7%`` и словесные записи
    «ключевая ставка …, увеличенная на 1,5%» / «уменьшенная на 1 %».
    """
    floater = FLOATER_RE.search(text)
    if floater is not None:
        value = parse_amount(floater.group(2))
        if value is not None:
            negative = floater.group(1) in ("-", "\u2212", "\u2013", "\u2014")
            return -value if negative else value
    words = FLOATER_WORDS_RE.search(text)
    if words is not None:
        value = parse_amount(words.group(2))
        if value is not None:
            negative = words.group(1).lower().startswith(("уменьшен", "минус"))
            return -value if negative else value
    return None


def coupon_terms(
    document: PdfDocument,
) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
    """Тип купона, ставка и спред флоатера.

    Флоатер определяется по формуле «КС ± спред» (или словесно «увеличенная на
    X%»), фиксированная ставка — по проценту в контексте ставки купона
    («процентная ставка, равная 24% годовых», «I = Nom × 16,0% / 365»).
    Проценты вне этого контекста (неустойка 0,05%, достаточность капитала 12%)
    игнорируются.
    """
    for page in document.pages:
        spread = parse_floater_spread(flatten(page.text))
        if spread is not None:
            return CouponType.FLOATER, None, spread
    for page in document.pages:
        flat = flatten(page.text)
        for match in RATE_RE.finditer(flat):
            prefix = flat[max(0, match.start() - 140) : match.start()].lower()
            if not any(keyword in prefix for keyword in RATE_CONTEXT):
                continue
            value = parse_percent(match.group(0))
            # 100 % в формулах («... / (365 * 100%)») — множитель, а не ставка.
            if value is None or not 0 < value < 100:
                continue
            return CouponType.FIXED, value, None
    return None, None, None


def schedule_dates(document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
    """Даты начала периодов и даты выплат из таблицы процентных периодов."""
    for index, page in enumerate(document.pages):
        flat = flatten(page.text)
        header = index_of_any(flat, SCHEDULE_HEADERS)
        if header is None:
            continue
        block = flat[header:]
        for following_page in document.pages[index + 1 : index + 4]:
            following = flatten(following_page.text)
            stop = index_of_any(following, SCHEDULE_STOP)
            block = f"{block} {following[:stop] if stop is not None else following}"
            if stop is not None:
                break
        stop_here = index_of_any(block, SCHEDULE_STOP)
        if stop_here is not None:
            block = block[:stop_here]
        payments = payment_dates_from_block(block)
        if payments:
            return period_starts_from_block(block), payments
    return (), ()


def period_pairs(block: str, *, max_pairs: int = 96) -> tuple[tuple[date, date], ...]:
    """Пары «начало периода — окончание периода» из таблицы расчётных периодов.

    Дата окончания периода — это дата выплаты. Поддерживаются записи через
    пробел, через дефис/тире (Мастерчейн: ``29.11.2024-27.12.2024``) и с
    суффиксом «г.» (СПБ Биржа: ``23.08.2025 г. 22.09.2025 г.``).
    """
    pairs: list[tuple[date, date]] = []
    pattern = r"(\d{2}\.\d{2}\.\d{4})(?:\s*г\.?)?(?:\s*[-–—]\s*|\s+)(\d{2}\.\d{2}\.\d{4})"
    for match in re.finditer(pattern, block):
        start = parse_numeric_date(match.group(1))
        end = parse_numeric_date(match.group(2))
        if start is None or end is None or end <= start:
            continue
        pairs.append((start, end))
        if len(pairs) >= max_pairs:
            break
    return tuple(pairs)


def qualified_only(
    document: PdfDocument,
    *,
    positive: tuple[str, ...] = QUALIFIED_POSITIVE,
    negative: tuple[str, ...] = QUALIFIED_NEGATIVE,
) -> bool | None:
    """Круг инвесторов: только квалифицированные или доступно всем."""
    for page in document.pages:
        flat = flatten(page.text)
        positive_hit = index_of_any(flat, positive)
        negative_hit = index_of_any(flat, negative)
        if positive_hit is None and negative_hit is None:
            continue
        return bool(
            positive_hit is not None and (negative_hit is None or positive_hit < negative_hit)
        )
    return None


def option_flag(
    document: PdfDocument,
    code: LegalClauseCode,
    anchors: tuple[str, ...],
    *,
    negation: tuple[str, ...] = OPTION_NEGATION,
) -> LegalClauseFlag | None:
    """Найти опцион (call/put) и определить, предусмотрен он или исключён."""
    for index, page in enumerate(document.pages):
        flat = flatten(page.text)
        hits = [
            (match.start(), match.end())
            for pattern in anchors
            if (match := re.search(pattern, flat, re.IGNORECASE)) is not None
        ]
        if not hits:
            continue
        start, end = min(hits)
        # Заголовок пункта часто заканчивает страницу, а «Не предусмотрено.»
        # начинается на следующей — без продолжения отрицание теряется и
        # выпуск получает несуществующий опцион.
        window = flat[end : end + 120]
        if len(window) < 60 and index + 1 < len(document.pages):
            window = f"{window} {flatten(document.pages[index + 1].text)[:120]}"
        detected = not is_negated(window, markers=negation)
        return LegalClauseFlag(
            code=code,
            title=LEGAL_CLAUSE_TITLES[code],
            detected=detected,
            quote=quote_around(flat, start, end),
            page=page.page_number,
        )
    return None


def collateral_flag(
    document: PdfDocument,
    *,
    negative_patterns: tuple[str, ...] = COLLATERAL_NEGATIVE,
    positive_patterns: tuple[str, ...] = COLLATERAL_POSITIVE,
) -> LegalClauseFlag | None:
    """Обеспечение выпуска: залог/поручительство или явное «без обеспечения»."""
    for page in document.pages:
        flat = flatten(page.text)
        negative = index_of_any(flat, negative_patterns)
        positive = index_of_any(flat, positive_patterns)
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


def default_terms_flag(
    document: PdfDocument, *, patterns: tuple[str, ...] = DEFAULT_TERMS_PATTERNS
) -> LegalClauseFlag | None:
    """Условия неисполнения обязательств и ответственность эмитента.

    Приоритет — раздел «Ответственность Эмитента»: определение термина
    «Событие нарушения» тоже подходит, но оно менее информативно для инвестора.
    """
    for pattern in patterns:
        for page in document.pages:
            flat = flatten(page.text)
            anchor = index_of_any(flat, (pattern,))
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


#: Признаки индивидуального предпринимателя (для него допустим 12-значный ИНН).
_INDIVIDUAL_ISSUER_RE = re.compile(
    r"(индивидуальн\w*\s+предпринимател|\bип\b|\bогрнип\b|(?<!\d)\d{15}(?!\d))",
    re.IGNORECASE,
)
#: Признаки юридического лица: 12-значный ИНН в его разделе — это ИНН директора
#: или подписанта, его нельзя принимать за ИНН эмитента.
_LEGAL_ENTITY_ISSUER_RE = re.compile(
    r"(общество\s+с\s+ограниченной|акционерное\s+общество|"
    r"\b(?:ооо|ао|пао|оао|зао|нко|ано|пк|мкао|мкк|фгуп|гуп|муп)\b)",
    re.IGNORECASE,
)
#: Поиск ИНН с приоритетом 12-значного и защитой границ цифр (иначе `\d{10}|\d{12}`
#: отрезает первые 10 цифр от 12-значного ИНН и ломает контрольную сумму).
INN_RE = re.compile(r"ИНН\s*(?:Эмитента)?\s*:?\s*(?<!\d)(\d{12}|\d{10})(?!\d)")


def is_individual_entrepreneur(section_text: str) -> bool:
    """Определить, относится ли раздел реквизитов к ИП, а не к юрлицу."""
    has_ip = _INDIVIDUAL_ISSUER_RE.search(section_text) is not None
    has_legal_opf = _LEGAL_ENTITY_ISSUER_RE.search(section_text) is not None
    has_13_ogrn = re.search(r"(?<!\d)\d{13}(?!\d)", section_text) is not None
    return has_ip and not has_legal_opf and not has_13_ogrn


def issuer_inn(
    section_text: str,
    *,
    forbidden: frozenset[str] = frozenset(),
    allow_individual: bool | None = None,
) -> str | None:
    """ИНН эмитента из раздела реквизитов.

    Предпочтение — 10-значному ИНН юридического лица. 12-значный ИНН
    принимается **только** для индивидуального предпринимателя (ИП / ОГРНИП):
    в решениях юрлиц (ООО/АО/ПАО) 12-значные ИНН принадлежат гендиректорам и
    подписантам и не должны подменять ИНН компании. Реквизиты оператора ОИС
    отбрасываются явно (``forbidden``).
    """
    candidates = [
        match.group(1) for match in INN_RE.finditer(section_text) if match.group(1) not in forbidden
    ]
    legal_entity = [value for value in candidates if len(value) == 10]
    if legal_entity:
        return legal_entity[0]
    individual = [value for value in candidates if len(value) == 12]
    if not individual:
        return None
    can_use_individual = (
        allow_individual
        if allow_individual is not None
        else is_individual_entrepreneur(section_text)
    )
    return individual[0] if can_use_individual else None


def issuer_ogrn(section_text: str, *, forbidden: frozenset[str] = frozenset()) -> str | None:
    """ОГРН эмитента из раздела реквизитов (13 цифр, реквизиты ОИС — мимо)."""
    for match in re.finditer(r"(?<!\d)(\d{13})(?!\d)", section_text):
        if match.group(1) not in forbidden:
            return match.group(1)
    return None


class TemplateProfile(Protocol):
    """Контракт профиля разбора: имя шаблона и сборка условий выпуска."""

    @property
    def name(self) -> str:
        """Машинное имя профиля (попадает в ``source_template``)."""
        ...

    def extract(self, document: PdfDocument) -> ExtractedIssueTerms:
        """Извлечь кандидатные условия выпуска из документа."""
        ...


class BaseTermsProfile:
    """Общий конвейер разбора «Решения о выпуске».

    Подкласс задаёт только шаблонные куски (подписи полей, маркеры разделов,
    якоря юридических оговорок), а сборка DTO общая. Конвейер намеренно ничего
    не додумывает: ненайденное поле остаётся ``None``, вердикт выносит доменный
    валидатор.
    """

    #: Машинное имя профиля (``ExtractedIssueTerms.source_template``).
    name: ClassVar[str] = "unknown"

    # --- раздел реквизитов эмитента ---
    issuer_section: ClassVar[str] = ISSUER_SECTION_LEGACY
    issuer_section_stop: ClassVar[tuple[str, ...]] = ()
    #: Реквизиты **оператора ОИС** — их нельзя принимать за реквизиты эмитента.
    forbidden_inn: ClassVar[frozenset[str]] = frozenset()
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset()
    name_labels: ClassVar[tuple[str, ...]] = NAME_LABELS
    short_name_labels: ClassVar[tuple[str, ...]] = SHORT_NAME_LABELS

    # --- подписи параметров выпуска ---
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL_LABELS
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY_LABELS
    volume_labels: ClassVar[tuple[str, ...]] = VOLUME_LABELS
    placement_labels: ClassVar[tuple[str, ...]] = PLACEMENT_LABELS
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY_LABELS

    # --- якоря юридических оговорок и круга инвесторов ---
    call_anchors: ClassVar[tuple[str, ...]] = CALL_ANCHORS
    put_anchors: ClassVar[tuple[str, ...]] = PUT_ANCHORS
    collateral_negative: ClassVar[tuple[str, ...]] = COLLATERAL_NEGATIVE
    collateral_positive: ClassVar[tuple[str, ...]] = COLLATERAL_POSITIVE
    default_terms_patterns: ClassVar[tuple[str, ...]] = DEFAULT_TERMS_PATTERNS
    qualified_positive: ClassVar[tuple[str, ...]] = QUALIFIED_POSITIVE
    qualified_negative: ClassVar[tuple[str, ...]] = QUALIFIED_NEGATIVE

    #: В «Специальных условиях» Токеона дата размещения — начало первого периода.
    placement_from_first_period: ClassVar[bool] = False

    # ------------------------------------------------------------------
    # Юридические оговорки
    # ------------------------------------------------------------------
    def legal_clauses(self, document: PdfDocument) -> tuple[LegalClauseFlag, ...]:
        """Найденные оговорки в каноническом порядке (call, put, обеспечение, отв.)."""
        flags = (
            option_flag(document, LegalClauseCode.CALL_OPTION, self.call_anchors),
            option_flag(document, LegalClauseCode.PUT_OPTION, self.put_anchors),
            collateral_flag(
                document,
                negative_patterns=self.collateral_negative,
                positive_patterns=self.collateral_positive,
            ),
            default_terms_flag(document, patterns=self.default_terms_patterns),
        )
        return tuple(flag for flag in flags if flag is not None)

    # ------------------------------------------------------------------
    # Реквизиты эмитента
    # ------------------------------------------------------------------
    def issuer_requisites(self, document: PdfDocument) -> dict[str, str | None]:
        """Наименование, ИНН и ОГРН эмитента из раздела реквизитов."""
        section_text = section(document, self.issuer_section, self.issuer_section_stop)
        if not section_text:
            return {}
        cut = index_of_any(section_text, ISSUER_CUT)
        if cut is not None:
            section_text = section_text[:cut]
        name = value_after_any_label(section_text, self.name_labels)
        short_name = value_after_any_label(section_text, self.short_name_labels)
        return {
            "issuer_name": (clean_numbering(name) or None) if name else None,
            "issuer_short_name": (clean_numbering(short_name) or None) if short_name else None,
            "issuer_inn": issuer_inn(section_text, forbidden=self.forbidden_inn),
            "issuer_ogrn": issuer_ogrn(section_text, forbidden=self.forbidden_ogrn),
        }

    # ------------------------------------------------------------------
    # Параметры выпуска (подклассы переопределяют отдельные шаги)
    # ------------------------------------------------------------------
    def nominal(self, document: PdfDocument) -> Decimal | None:
        """Номинал (цена приобретения) одного ЦФА."""
        return first_amount(document, self.nominal_labels)

    def quantity(self, document: PdfDocument) -> int | None:
        """Количество выпускаемых ЦФА."""
        return quantity_from_labels(document, self.quantity_labels)

    def volume(self, document: PdfDocument) -> Decimal | None:
        """Объём выпуска, если он прямо указан в документе."""
        return volume_from_labels(document, self.volume_labels)

    def coupon(
        self, document: PdfDocument
    ) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
        """Тип купона, ставка и спред флоатера."""
        return coupon_terms(document)

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """Даты начала периодов и даты выплат из таблицы процентных периодов."""
        return schedule_dates(document)

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата размещения: по подписи поля, иначе начало первого периода."""
        if self.placement_from_first_period and starts:
            return starts[0]
        value = first_date(document, self.placement_labels)
        if value is None and starts:
            return starts[0]
        return value

    def maturity(self, document: PdfDocument, payments: tuple[date, ...]) -> date | None:
        """Дата погашения: по подписи поля, иначе последняя выплата графика."""
        return first_date(document, self.maturity_labels) or (payments[-1] if payments else None)

    def qualified(self, document: PdfDocument) -> bool | None:
        """Круг инвесторов (``True`` — только квалифицированные)."""
        return qualified_only(
            document, positive=self.qualified_positive, negative=self.qualified_negative
        )

    # ------------------------------------------------------------------
    # Конвейер
    # ------------------------------------------------------------------
    def discount_fallback(self, document: PdfDocument) -> CouponType | None:
        """Дисконтный выпуск: ставки нет, но в тексте прямо упомянут дисконт."""
        full_text = flatten(" ".join(page.text for page in document.pages)).lower()
        return CouponType.DISCOUNT if "дисконт" in full_text else None

    def trim_payments(
        self, placement: date | None, maturity: date | None, payments: tuple[date, ...]
    ) -> tuple[date, ...]:
        """Оставить только выплаты внутри срока обращения.

        В решениях ОИС погашение совпадает с последней датой графика. Если после
        обрезки последняя выплата не равна дате погашения, график извлечён не
        полностью — лучше не считать доходность, чем посчитать неверно.
        """
        if placement is None or maturity is None or not payments:
            return payments
        trimmed = tuple(item for item in payments if placement < item <= maturity)
        if trimmed and trimmed[-1] != maturity:
            return ()
        return trimmed

    def bullet_payments(self, document: PdfDocument, maturity: date) -> tuple[date, ...]:
        """Единственная выплата в дату погашения, если документ это утверждает.

        Базовый профиль ничего не додумывает: пустой график остаётся пустым.
        Профили площадок включают правило, когда текст прямо говорит, что
        выплата одна и производится в дату погашения.
        """
        return ()

    def extract(self, document: PdfDocument) -> ExtractedIssueTerms:
        """Извлечь параметры выпуска и юридические оговорки из текста PDF."""
        base = ExtractedIssueTerms(
            document_pages=document.page_count,
            document_chars=document.total_chars,
            is_scanned=document.is_scanned,
            source_template=self.name,
            legal_clauses=self.legal_clauses(document),
        )
        if document.is_scanned:
            return base

        requisites = self.issuer_requisites(document)
        nominal = self.nominal(document)
        coupon_type, coupon_rate, floater_spread = self.coupon(document)
        starts, payment_dates = self.schedule(document)
        placement = self.placement(document, starts)
        maturity = self.maturity(document, payment_dates)
        if maturity is None and placement is not None:
            # «Период обращения: 365 календарных дней» + дата размещения —
            # это прямое следствие двух извлечённых значений, а не домысел.
            days = term_days(document)
            if days is not None:
                maturity = placement + timedelta(days=days)
        payment_dates = self.trim_payments(placement, maturity, payment_dates)
        if not payment_dates and maturity is not None:
            payment_dates = self.bullet_payments(document, maturity)
        if nominal is not None and coupon_type is None:
            coupon_type = self.discount_fallback(document)

        return replace(
            base,
            issuer_inn=requisites.get("issuer_inn"),
            issuer_ogrn=requisites.get("issuer_ogrn"),
            issuer_name=requisites.get("issuer_name"),
            issuer_short_name=requisites.get("issuer_short_name"),
            nominal=nominal,
            quantity=self.quantity(document),
            issue_volume=self.volume(document),
            # Номинал = цена приобретения одного ЦФА в шаблонах ОИС,
            # поэтому размещение считается по номиналу (100 %).
            placement_price_percent=HUNDRED if nominal is not None else None,
            coupon_type=coupon_type,
            coupon_rate=coupon_rate,
            floater_spread=floater_spread,
            payments_per_year=payments_per_year(payment_dates),
            placement_date=placement,
            maturity_date=maturity,
            payment_dates=payment_dates,
            is_qualified_only=self.qualified(document),
        )


__all__ = [
    "CALL_ANCHORS",
    "COLLATERAL_NEGATIVE",
    "COLLATERAL_POSITIVE",
    "DEFAULT_TERMS_PATTERNS",
    "FLOATER_RE",
    "FLOATER_WORDS_RE",
    "INN_RE",
    "ISSUER_CUT",
    "ISSUER_SECTION_LEGACY",
    "MATURITY_LABELS",
    "NAME_LABELS",
    "NOMINAL_LABELS",
    "NUMERIC_DATE_RE",
    "OPTION_NEGATION",
    "PLACEMENT_LABELS",
    "PUT_ANCHORS",
    "QUALIFIED_NEGATIVE",
    "QUALIFIED_POSITIVE",
    "QUANTITY_LABELS",
    "RATE_CONTEXT",
    "RATE_RE",
    "RU_DATE_RE",
    "RU_MONTHS",
    "SCHEDULE_HEADERS",
    "SCHEDULE_STOP",
    "SHORT_NAME_LABELS",
    "TERM_DAYS_RE",
    "VOLUME_LABELS",
    "BaseTermsProfile",
    "TemplateProfile",
    "any_date_after",
    "bounded_block",
    "clean_numbering",
    "collateral_flag",
    "coupon_terms",
    "default_terms_flag",
    "first_amount",
    "first_any_date",
    "first_date",
    "index_of_any",
    "is_individual_entrepreneur",
    "issuer_inn",
    "issuer_ogrn",
    "option_flag",
    "parse_floater_spread",
    "parse_numeric_date",
    "parse_ru_date",
    "period_pairs",
    "qualified_only",
    "quantity_from_labels",
    "schedule_dates",
    "section",
    "term_days",
    "value_after_any_label",
    "value_after_label",
    "volume_from_labels",
]
