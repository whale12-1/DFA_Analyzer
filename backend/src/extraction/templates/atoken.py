"""Профиль разбора «Решений о выпуске» ОИС «А-Токен» (этап 4Б).

Документ — «РЕШЕНИЕ № <КОД> О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ (цифровых
прав, удостоверяющих денежные требования) от «ДД» месяца ГГГГ года» (10–35
страниц; после раздела 2.14 идут приложения с бухотчётностью — часто сканы).
Площадка определяется по маркерам «цифровых прав, удостоверяющих денежные
требования» и сайту оператора ``alfabank.ru/corporate/a-token``.

Структура (по реальным PDF ленты, декабрь 2026):

* раздел 2.1 «Сведения об Эмитенте» — «Полное наименование Эмитента на русском
  языке», «Сокращенное наименование …», ОГРН; **ИНН в решении не публикуется**
  (восстанавливается по ОГРН из ГИР БО ФНС), а реквизиты оператора — в 2.2
  «Оператор информационной системы» (АО «АЛЬФА-БАНК», ОГРН 1027700067328);
* 2.4 — цена приобретения одного ЦФА («… является фиксированной и составляет:
  1 000,00»), 2.6 — hardcap (количество и сумма), 2.7 — дата размещения;
* 2.11 — фиксированная ставка («применяется фиксированная процентная ставка …
  в размере 14,00 процентов годовых») либо флоатер «ДД% = ∑КСᵢ/T + 1,35%»;
* график купонных периодов — таблица «Дата начала расчетного периода / Дата
  окончания расчетного периода / … / Дата Выплаты по ЦФА»; дата выплаты —
  окончание периода (запись даты с суффиксом «г.»);
* у части выпусков (например, Термолэнд) погашение **амортизируется** частями
  («Выплаты … в размере части Цены приобретения ЦФА»). Домен пока не умеет
  частичные погашения, поэтому такие выпуски честно остаются
  ``needs_extraction``, а не получают неверную доходность.

Профиль не отсекает ИНН/ОГРН Альфа-Банка глобально: эмитентом может быть сам
банк, поэтому реквизиты берутся строго из раздела 2.1, а раздел оператора
обрезается стоп-маркером до чтения.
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
    COLLATERAL_NEGATIVE,
    FLOATER_RE,
    MATURITY_LABELS,
    PLACEMENT_LABELS,
    PUT_ANCHORS,
    QUANTITY_LABELS,
    RU_MONTHS,
    SCHEDULE_STOP,
    VOLUME_LABELS,
    BaseTermsProfile,
    first_amount,
    first_any_date,
    index_of_any,
    parse_floater_spread,
    parse_numeric_date,
    parse_ru_date,
    period_pairs,
    volume_from_labels,
)
from extraction.text import flatten, parse_amount

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "atoken_decision"

#: Раздел 2.1 решения (в старых/альтернативных шаблонах — «Сведения о лице, выпускающем ЦФА»);
#: стоп — раздел 2.2 «Оператор информационной системы».
ISSUER_SECTION = (
    r"(?:Сведения об Эмитенте|"
    r"Сведения о лице,\s*выпускающем\s+(?:ЦФА|цифровые\s+финансовые\s+активы))"
)
ISSUER_SECTION_STOP: tuple[str, ...] = (
    r"Оператор информационной системы",
    r"Сведения об Операторе",
    r"Вид и объ[её]м прав",
)
#: Реквизиты оператора ИС (АО «АЛЬФА-БАНК»). Они нужны только как справочные:
#: эмитентом может быть сам банк, поэтому глобально не отсекаются.
OPERATOR_NAME = "АО «АЛЬФА-БАНК»"
OPERATOR_INN = "7728168971"
OPERATOR_OGRN = "1027700067328"

NAME: tuple[str, ...] = (r"Полное наименование Эмитента на русском языке",)
SHORT_NAME: tuple[str, ...] = (r"Сокращ[её]нное наименование Эмитента на русском языке",)

NOMINAL: tuple[str, ...] = (
    r"Цена приобретения ЦФА в течение Периода сбора заявок",
    r"Цена приобретения ЦФА при их размещении[^.]{0,140}?составляет",
)
#: Табличный номинал в п. 2.4 («… Цена приобретения … Валюта 1 000,00»).
_NOMINAL_TABLE_RE = re.compile(
    r"2\.4\.\s*Цена приобретения.{0,360}?Валюта\s+"
    r"(\d{1,3}(?:[ \u00a0\u2007\u202f]\d{3})*(?:[.,]\d+)?)",
    re.IGNORECASE,
)
#: Текстовый номинал 2024–2025 гг. («в течение Периода размещения, п. 2.7. … составляет 1 000,00»).
_NOMINAL_TEXT_RE = re.compile(
    r"Цена приобретения(?:\s+ЦФА)?\s+в течение Периода размещения.{0,220}?"
    r"составляет\s*:?\s*(\d{1,3}(?:[ \u00a0\u2007\u202f]\d{3})*(?:[.,]\d+)?)"
    r"\s*(?:\([^)]+\)\s*)?(?:российск|рубл|₽)",
    re.IGNORECASE,
)
QUANTITY: tuple[str, ...] = (
    r"Максимальное\s+значение\s*\(Hardcap\)\s*Предельное\s*\(максимальное\)",
    r"Предельное \(максимальное\) количество (?:размещаемых|выпускаемых) ЦФА",
    r"Максимальное количество (?:размещаемых|выпускаемых) ЦФА",
    *QUANTITY_LABELS,
)
VOLUME: tuple[str, ...] = (
    r"Предельная \(максимальная\) сумма денежных средств",
    *VOLUME_LABELS,
)
PLACEMENT: tuple[str, ...] = (r"Дата Размещения ЦФА:", *PLACEMENT_LABELS)

#: «применяется фиксированная процентная ставка … в размере 14,00 (Четырнадцать) процентов».
FIXED_RATE_RE = re.compile(
    r"(?:фиксированн\w*\s+)?процентн\w*\s+ставк\w*[^.]{0,140}?"
    r"(?:в размере|равн\w*|составляет)\s*(\d+(?:[.,]\d+)?)"
    r"(?:\s*\([^)]+\))?\s*(?:%|процент)",
    re.IGNORECASE,
)
#: Формула флоатера А-Токена: «ДД%ᵢ = ∑КCᵢ / T + 1,35%», «ПВ%ᵢ = ∑КCᵢ / T + 3,6%».
FLOATER_FORMULA_RE = re.compile(
    r"(?:ДД|ПВ)%\S{0,4}\s*=\s*[^%]{0,180}?([+\-\u2212\u2013\u2014])\s*(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
#: Короткая форма «КС + 1,5%» (на случай иной вёрстки того же шаблона).
FLOATER_KEY_RATE_RE = re.compile(
    r"(?:КС|КC|ключев\w*\s+ставк\w*)[^%]{0,80}?([+\-\u2212\u2013\u2014])\s*(\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)

#: Заголовок таблицы купонных периодов (после склейки мягких переносов дефисом).
#: Предпочтение отдаётся заголовку столбца («Дата окончания расчетного периода»),
#: чтобы абзац-преамбула после «График Периодических выплат…:» не обрывал таблицу.
SCHEDULE_ANCHOR = (
    r"(?:Дата окончания\s+расч[её]тного\s+периода|"
    r"График\s+Периодических\s+выплат(?:\s*\(выплаты\))?\s+по\s+ЦФА\s*:|"
    r"График\s+выплаты\s+Дополнительного\s+дохода\s*:)"
)
#: После таблицы идёт пояснение «Расчетные периоды начисления …», затем формулы.
SCHEDULE_STOP_ATOKEN: tuple[str, ...] = (
    r"Расчетные периоды начисления Дополнительного дохода",
    r"Расчет суммы Дополнительного дохода",
    r"Начисление Дополнительного дохода",
    r"Периодические выплаты \(выплата\) по ЦФА осуществляются",
    r"Адресность размещаемых ЦФА",
    r"Приложение № 1",
    *SCHEDULE_STOP,
)
#: Защита от «утечки» таблицы в приложения, если стоп-маркер не найден.
MAX_SCHEDULE_CHARS = 14_000
#: Единый токен даты в таблицах А-Токена: ``07.12.2026 г.`` или ``25 сентября 2026 г.``.
_ATOKEN_DATE_TOKEN = (
    r"(?:\d{2}\.\d{2}\.\d{4}\s*(?:г\.)?|"
    r"[«\"]?\d{1,2}[»\"]?\s+(?:" + "|".join(RU_MONTHS) + r")\s+\d{4}\s*(?:г\.|года)?)"
)
#: Строка периода: начало — окончание — дни — дата выплаты (числовые или русские даты).
SCHEDULE_ROW_RE = re.compile(
    rf"({_ATOKEN_DATE_TOKEN})\s+"
    rf"({_ATOKEN_DATE_TOKEN})\s+"
    r"\d+\s+"
    rf"({_ATOKEN_DATE_TOKEN})",
    re.IGNORECASE,
)
#: Фолбэк: пары «начало — окончание» без даты выплаты (числовые или русские даты).
SCHEDULE_PAIR_RE = re.compile(
    rf"({_ATOKEN_DATE_TOKEN})\s+({_ATOKEN_DATE_TOKEN})",
    re.IGNORECASE,
)
#: Одиночная русская/числовая дата в таблице выплат (например, «26 июня 2025 г.»).
_SINGLE_PAYMENT_DATE_RE = re.compile(_ATOKEN_DATE_TOKEN, re.IGNORECASE)
#: Склейка дефисных переносов слов в узких колонках таблиц («окон- чания» → «окончания»).
_HYPHEN_WRAP_RE = re.compile(r"([а-яёА-ЯЁ])-\s+([а-яёА-ЯЁ])")

#: Признак амортизации: погашение частями (Термолэнд и подобные).
PARTIAL_REDEMPTION_MARKER = "части цены приобретения"
#: График погашения для выпусков без купонов: «Сумма погашения» / цена приобретения.
REDEMPTION_ANCHOR = r"Графиком выплаты (?:Суммы погашения|Цены приобретения ЦФА)"
REDEMPTION_STOP: tuple[str, ...] = (
    r"Условия досрочного исполнения",
    r"Адресность размещаемых ЦФА",
    r"Приложение № 1",
)
#: Даты в графике погашения (числовая запись, в т.ч. «21.12.2026 г.»).
_REDEMPTION_DATE_RE = re.compile(r"(\d{2}\.\d{2}\.\d{4})")
#: Пояснение «досрочное исполнение … не предусмотрено» в выпусках без опционов.
#: Якорь обрывается **до** отрицания: `option_flag` ищет «не предусмотрено» уже
#: в окне после совпадения.
NO_EARLY_EXECUTION = r"досрочн\w*\s+исполнени\w*\s+обязательств\s+Решением о выпуске"
CALL_ANCHORS_ATOKEN: tuple[str, ...] = (
    r"досрочн\w*\s+(?:исполнени|погашени|выкуп)\w*[^.]{0,140}по усмотрению Эмитента",
    NO_EARLY_EXECUTION,
    *CALL_ANCHORS,
)
PUT_ANCHORS_ATOKEN: tuple[str, ...] = (
    r"досрочн\w*\s+(?:исполнени|погашени|выкуп)\w*[^.]{0,140}по инициативе Пользователя",
    NO_EARLY_EXECUTION,
    *PUT_ANCHORS,
)
COLLATERAL_NEGATIVE_ATOKEN: tuple[str, ...] = (
    r"Обеспечение исполнения обязательств[^.]{0,220}не предусмотрено",
    *COLLATERAL_NEGATIVE,
)
#: Ответственность эмитента: раздел 2.10 «…размера ответственности Эмитента».
DEFAULT_TERMS_PATTERNS_ATOKEN: tuple[str, ...] = (
    r"ответственност\w*\s+Эмитента",
    r"Эмитент несет ответственность",
)


def _dehyphenate(text: str) -> str:
    """Склеить перенесённые дефисом слова в заголовках таблиц («окон- чания»)."""
    return _HYPHEN_WRAP_RE.sub(r"\1\2", text)


def _parse_atoken_date(raw: str) -> date | None:
    """Разобрать числовую или русскую дату из таблицы А-Токена."""
    return parse_numeric_date(raw) or parse_ru_date(raw)


def schedule_block(document: PdfDocument) -> str:
    """Текст таблицы купонных периодов от заголовка до стоп-маркера.

    Таблица может продолжаться на следующей странице; сбор обрывается на
    пояснении после графика и на приложениях, чтобы даты из отчётности не
    попали в выплаты. Слова в узких столбцах («окон- чания») предварительно
    склеиваются. Если текст «График Периодических выплат…:» стоит перед
    абзацем-пояснением, а сама таблица идёт ниже — ищем первую позицию,
    содержащую хотя бы одну дату.
    """
    best_fallback = ""
    for start_index, page in enumerate(document.pages):
        flat = _dehyphenate(flatten(page.text))
        for header in re.finditer(SCHEDULE_ANCHOR, flat, re.IGNORECASE):
            block = flat[header.end() :]
            for following in document.pages[start_index + 1 : start_index + 5]:
                block = f"{block} {_dehyphenate(flatten(following.text))}"
                if index_of_any(block, SCHEDULE_STOP_ATOKEN) is not None:
                    break
                if len(block) > MAX_SCHEDULE_CHARS:
                    break
            stop = index_of_any(block, SCHEDULE_STOP_ATOKEN)
            if stop is not None:
                block = block[:stop]
            block = block[:MAX_SCHEDULE_CHARS]
            if _SINGLE_PAYMENT_DATE_RE.search(block) is not None:
                return block
            if not best_fallback:
                best_fallback = block
    return best_fallback


def period_dates(block: str) -> tuple[tuple[date, ...], tuple[date, ...]]:
    """Даты начала периодов и даты выплат из таблицы А-Токена.

    Основной разбор — строки «начало — окончание — дни — дата выплаты»
    (числовые ``07.12.2026 г.`` и русские ``25 сентября 2026 г.``). Если
    разметка иная, используется фолбэк по парам «начало — окончание», а затем
    по одиночным датам в таблице графика выплат.
    """
    starts: list[date] = []
    payments: list[date] = []
    for match in SCHEDULE_ROW_RE.finditer(block):
        start = _parse_atoken_date(match.group(1))
        end = _parse_atoken_date(match.group(2))
        payment = _parse_atoken_date(match.group(3))
        if start is None or end is None or payment is None:
            continue
        if end <= start or payment < end:
            continue
        starts.append(start)
        payments.append(payment)
    if payments:
        return tuple(starts), tuple(payments)

    pairs = period_pairs(block)
    if pairs:
        return tuple(start for start, _ in pairs), tuple(end for _, end in pairs)
    fallback_starts: list[date] = []
    fallback_ends: list[date] = []
    for match in SCHEDULE_PAIR_RE.finditer(block):
        start = _parse_atoken_date(match.group(1))
        end = _parse_atoken_date(match.group(2))
        if start is not None and end is not None and end > start:
            fallback_starts.append(start)
            fallback_ends.append(end)
    if fallback_ends:
        return tuple(fallback_starts), tuple(fallback_ends)
    singles: list[date] = []
    for match in _SINGLE_PAYMENT_DATE_RE.finditer(block):
        parsed = _parse_atoken_date(match.group(0))
        if parsed is not None and parsed not in singles:
            singles.append(parsed)
    return (), tuple(singles)


def redemption_dates(document: PdfDocument) -> tuple[date, ...]:
    """Даты графика погашения (для выпусков без купонов, например KHD).

    У благотворительного выпуска «Чужих детей не бывает» купона нет: в графике
    «Суммы погашения» стоит символические ``0,01 ₽``. Дату погашения взять
    полезно (она показывается в карточке), но доходность по такому выпуску не
    считается — тип купона остаётся неопределённым.
    """
    block = ""
    for page in document.pages:
        flat = flatten(page.text)
        if not block:
            header = re.search(REDEMPTION_ANCHOR, flat, re.IGNORECASE)
            if header is None:
                continue
            block = flat[header.end() :]
        else:
            block = f"{block} {flat}"
        stop = index_of_any(block, REDEMPTION_STOP)
        if stop is not None:
            block = block[:stop]
            break
        if len(block) > 4000:
            break
    dates: list[date] = []
    for match in _SINGLE_PAYMENT_DATE_RE.finditer(block):
        parsed = _parse_atoken_date(match.group(0))
        if parsed is not None:
            dates.append(parsed)
    return tuple(sorted(set(dates)))


def is_amortizing(document: PdfDocument) -> bool:
    """Выпуск гасится частями: домен не умеет такие графики, доходность не считаем."""
    full_text = flatten(" ".join(page.text for page in document.pages)).lower()
    return PARTIAL_REDEMPTION_MARKER in full_text


class AtokenProfile(BaseTermsProfile):
    """Правила разбора «Решений о выпуске» ОИС «А-Токен» (Альфа-Банк)."""

    name: ClassVar[str] = TEMPLATE
    issuer_section: ClassVar[str] = ISSUER_SECTION
    issuer_section_stop: ClassVar[tuple[str, ...]] = ISSUER_SECTION_STOP
    #: Реквизиты Альфа-Банка не отсекаются глобально: банк бывает эмитентом.
    forbidden_inn: ClassVar[frozenset[str]] = frozenset()
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset()
    name_labels: ClassVar[tuple[str, ...]] = NAME
    short_name_labels: ClassVar[tuple[str, ...]] = SHORT_NAME
    nominal_labels: ClassVar[tuple[str, ...]] = NOMINAL
    quantity_labels: ClassVar[tuple[str, ...]] = QUANTITY
    volume_labels: ClassVar[tuple[str, ...]] = VOLUME
    placement_labels: ClassVar[tuple[str, ...]] = PLACEMENT
    maturity_labels: ClassVar[tuple[str, ...]] = MATURITY_LABELS
    call_anchors: ClassVar[tuple[str, ...]] = CALL_ANCHORS_ATOKEN
    put_anchors: ClassVar[tuple[str, ...]] = PUT_ANCHORS_ATOKEN
    collateral_negative: ClassVar[tuple[str, ...]] = COLLATERAL_NEGATIVE_ATOKEN
    default_terms_patterns: ClassVar[tuple[str, ...]] = DEFAULT_TERMS_PATTERNS_ATOKEN

    # ------------------------------------------------------------------
    # Параметры выпуска
    # ------------------------------------------------------------------
    def nominal(self, document: PdfDocument) -> Decimal | None:
        """Цена приобретения одного ЦФА: таблица 2.4 («Валюта <сумма>») или текст 2024–2025 гг."""
        for pattern in (_NOMINAL_TABLE_RE, _NOMINAL_TEXT_RE):
            for page in document.pages:
                match = pattern.search(flatten(page.text))
                if match is None:
                    continue
                value = parse_amount(match.group(1))
                if value is not None and value > 0:
                    return value
        return first_amount(document, self.nominal_labels, window=320)

    def volume(self, document: PdfDocument) -> Decimal | None:
        """Объём выпуска — предельная сумма из раздела 2.6."""
        return volume_from_labels(document, self.volume_labels)

    def coupon(
        self, document: PdfDocument
    ) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
        """Тип купона: формула флоатера «ДД% = ∑КСᵢ/T + спред» или фикс. ставка."""
        for page in document.pages:
            flat = flatten(page.text)
            for pattern in (FLOATER_FORMULA_RE, FLOATER_KEY_RATE_RE, FLOATER_RE):
                match = pattern.search(flat)
                if match is None:
                    continue
                value = parse_amount(match.group(2))
                if value is None:
                    continue
                negative = match.group(1) in ("-", "\u2212", "\u2013", "\u2014")
                return CouponType.FLOATER, None, (-value if negative else value)
            spread = parse_floater_spread(flat)
            if spread is not None:
                return CouponType.FLOATER, None, spread
        for page in document.pages:
            match = FIXED_RATE_RE.search(flatten(page.text))
            if match is None:
                continue
            value = parse_amount(match.group(1))
            if value is not None and 0 < value <= 100:
                return CouponType.FIXED, value, None
        return None, None, None

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата размещения — из подписи 2.7 (в т.ч. «02» декабря 2026 г.)."""
        value = first_any_date(document, self.placement_labels, window=140)
        if value is not None:
            return value
        return starts[0] if starts else None

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """График купонных периодов (амортизируемые выпуски — без графика)."""
        if is_amortizing(document):
            return (), ()
        block = schedule_block(document)
        if not block:
            return (), ()
        return period_dates(block)

    def maturity(self, document: PdfDocument, payments: tuple[date, ...]) -> date | None:
        """Дата погашения из графика выплат.

        Для купонных выпусков — последняя дата графика, для выпусков без купонов
        (например, благотворительного KHD) — дата графика «Суммы погашения».
        Амортизируемые выпуски не считаются: домен не умеет частичные погашения.
        """
        if is_amortizing(document):
            return None
        value = super().maturity(document, payments)
        if value is not None:
            return value
        dates = redemption_dates(document)
        return dates[-1] if dates else None

    def qualified(self, document: PdfDocument) -> bool | None:
        """Круг инвесторов из PDF не определяется (в тексте — только физлица)."""
        return None


__all__ = [
    "CALL_ANCHORS_ATOKEN",
    "COLLATERAL_NEGATIVE_ATOKEN",
    "DEFAULT_TERMS_PATTERNS_ATOKEN",
    "FIXED_RATE_RE",
    "FLOATER_FORMULA_RE",
    "FLOATER_KEY_RATE_RE",
    "ISSUER_SECTION",
    "ISSUER_SECTION_STOP",
    "MAX_SCHEDULE_CHARS",
    "NAME",
    "NOMINAL",
    "NO_EARLY_EXECUTION",
    "OPERATOR_INN",
    "OPERATOR_NAME",
    "OPERATOR_OGRN",
    "PARTIAL_REDEMPTION_MARKER",
    "PLACEMENT",
    "PUT_ANCHORS_ATOKEN",
    "QUANTITY",
    "REDEMPTION_ANCHOR",
    "REDEMPTION_STOP",
    "SCHEDULE_ANCHOR",
    "SCHEDULE_PAIR_RE",
    "SCHEDULE_ROW_RE",
    "SCHEDULE_STOP_ATOKEN",
    "SHORT_NAME",
    "TEMPLATE",
    "VOLUME",
    "AtokenProfile",
    "is_amortizing",
    "period_dates",
    "redemption_dates",
    "schedule_block",
]
