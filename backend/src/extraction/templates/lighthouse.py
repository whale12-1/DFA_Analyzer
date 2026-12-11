"""Профиль разбора решений о выпуске ОИС «Лайтхаус» (`ois_lighthouse`).

Шаблон восстановлен по реальным PDF (октябрь 2022 — декабрь 2023): «РЕШЕНИЕ
№ N О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ (ТОКЕНОВ) С ОПЛАТОЙ ДЕНЕЖНЫМИ
СРЕДСТВАМИ от «DD» месяца ГГГГ», 3–16 страниц. Площадка — мультиэмитентная:
в каждом решении свой эмитент (лизинг, факторинг, промышленность), а оператор
один — **ООО «Лайтхаус»** (ИНН 9723031631, ОГРН 1177746670089, раздел 2.3).

Особенности записи, под которые написаны правила:

* эмитент — «1.1.1. … далее – Эмитент: Общество с ограниченной
  ответственностью "НТС "Градиент"»; ОГРН — «ОГРН Эмитента: 1027739304570»;
  ИНН публикуется не во всех решениях, а **ИНН/КПП оператора** (9723031631)
  стоит в разделе 2.3 — он отсекается и в реквизиты эмитента не попадает;
* количество — «Количество выпускаемых цифровых финансовых активов: 100
  Токенов» (в части решений — «Количество выпускаемых Токенов: 100 (сто)»);
* номинал — «Цена приобретения цифровых финансовых активов при их выпуске
  составляет: 1 000 000 руб. (…) за 1 (один) Токен». Если цена номинирована не
  в рублях («58 000 (Пятьдесят восемь тысяч) китайских юаней»), номинал
  **не** подставляется: расчёт в рублях был бы неверным;
* дата размещения — «1.4.3. Датой начала размещения выпускаемых … «20»
  октября 2022г. (дата выпуска)»;
* срок — «1.3.2. Срок (дата) исполнения обязательств …: 57 (пятьдесят семь)
  календарных дней от даты выпуска ЦФА» (дата погашения = дата размещения +
  срок) либо прямая дата «1.3.4. … «31» июля 2023 г.»;
* доход описан двумя способами:
  - **флоатер** — «процентную ставку, определяемую как результат деления
    увеличенной на 0,2 % годовых Ключевой ставки на 365» (``floater``,
    спред = 0,2 %);
  - **фиксированная сумма к погашению** — «1.3.1. Объем прав … подлежащим
    погашению): 1 016 397,26 руб.». Отдельной ставки в документе нет, поэтому
    профиль считает **эквивалентную годовую ставку** (ACT/365) из трёх явно
    указанных чисел: цена приобретения, сумма к погашению, срок в днях. Это не
    домысел: денежный поток repayment совпадает с документом до копейки
    (``coupon = Nom × r × T / 365`` при том же ``T``).
* обеспечение и ответственность — «1.5.1. Данные об обеспечении … не
  осуществляется» / «Исполнение обязательств по Токенам обеспечивается
  залогом прав требования»; «неустойки в виде пени», «ограничение оснований
  и/или размера ответственности … отсутствует».

Если структура решения не совпала ни с одним из вариантов (например, длинное
решение с поручителями и графиком на 35 страниц) — числа не выдумываются:
выпуск остаётся ``needs_extraction`` с замечаниями доменного валидатора.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal
from typing import ClassVar

from domain.money import HUNDRED
from domain.types import CouponType
from extraction.reader import PdfDocument
from extraction.templates.common import FLOATER_RE, BaseTermsProfile, first_any_date
from extraction.text import flatten, parse_amount

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "lighthouse_decision"

#: Реквизиты оператора ОИС — ООО «Лайтхаус» (раздел 2.3 любого решения).
OPERATOR_INN = "9723031631"
OPERATOR_OGRN = "1177746670089"

#: Наименование эмитента: «далее – Эмитент: Общество с ограниченной …».
NAME_RE = re.compile(
    r"Эмитент[»\"]?\s*\)?\s*:\s*(?P<name>"
    r"(?:Общество|Акционерное|Публичное|Открытое|Закрытое|ПАО|АО|ООО|ЗАО|Банк)"
    r"[^.;]{3,160})",
    re.IGNORECASE,
)
SHORT_NAME_RE = re.compile(
    r"Краткое наименование Эмитента\s*:\s*(?P<name>[^.;]{2,80})", re.IGNORECASE
)
#: Границы наименования эмитента внутри пункта 1.1.1 (дальше идут реквизиты).
NAME_CUT = (
    "Краткое наименование",
    "Сокращенное наименование",
    "Сокращённое наименование",
    "ИНН",
    "ОГРН",
    "Адрес",
    "Сведения о государственной регистрации",
)
OGRN_RE = re.compile(r"ОГРН Эмитента\s*:\s*(?P<ogrn>\d{13})", re.IGNORECASE)
INN_RE = re.compile(r"ИНН Эмитента?\s*:?\s*(?P<inn>\d{10}|\d{12})", re.IGNORECASE)

#: Количество и цена приобретения (площадка пишет две формулировки подписи).
QUANTITY_RE = re.compile(
    r"Количество выпускаемых (?:цифровых финансовых активов|Токенов|Токенами)\s*:"
    r"\s*(?P<tail>[\d\s\u00a0]{1,24})",
    re.IGNORECASE,
)
NOMINAL_RE = re.compile(
    r"Цена приобретения (?:цифровых финансовых активов|Токенов) при их выпуске\s*"
    r"составляет\s*:?\s*(?P<tail>[^.;]{0,90})",
    re.IGNORECASE,
)
#: Сумма к погашению на один Токен (фиксированная выплата в дату погашения).
#: В документе она может быть записана двумя слагаемыми: «50 000 руб. (…) – цена
#: приобретения … и 657,53 руб. (…) - начисленные проценты», поэтому фрагмент
#: собирается до конца пункта и суммы в рублях складываются.
PAYOFF_RE = re.compile(
    r"подлежащим погашению\)\s*:\s*(?P<tail>[^;]{0,200})",
    re.IGNORECASE,
)
#: Срок обращения в календарных днях: «57 (пятьдесят семь) календарных дней
#: от даты выпуска ЦФА». Привязка «от даты выпуска» обязательна: иначе в срок
#: попадут «10 календарных дней с даты неисполнения» из раздела о неустойке.
TERM_DAYS_RE = re.compile(
    r"(?P<days>\d{1,4})\s*\([^)]{0,40}\)\s*календарных\s+дн\w*\s+"
    r"от\s+даты\s+(?:выпуска|признания)",
    re.IGNORECASE,
)
#: Прямая дата погашения: «1.3.4. Срок (дата) исполнения обязательств …: «31»
#: июля 2023 г.» / «Срок (дата) исполнения Эмитентом своих обязательств …:
#: 28 декабря 2023 г.».
MATURITY_LABELS: tuple[str, ...] = (r"Срок \(дата\) исполнения[^:]{0,80}обязательств",)
PLACEMENT_LABELS: tuple[str, ...] = (
    r"Датой начала размещения",
    r"Дата начала размещения",
)
#: Флоатер площадки: «увеличенной на 2,35 % годовых Ключевой ставки».
FLOATER_SPREAD_RE = re.compile(
    r"увеличенн\w*\s+на\s+(?P<spread>\d+(?:[.,]\d+)?)\s*%\s*годовых\s+Ключев\w*\s+ставк",
    re.IGNORECASE,
)
#: Явная фиксированная ставка, если площадка её назвала прямо.
FIXED_RATE_RE = re.compile(
    r"процентн\w*\s+ставк\w*[^.]{0,60}?равн\w*\s*(?P<rate>\d+(?:[.,]\d+)?)\s*%",
    re.IGNORECASE,
)
#: Маркеры единственной выплаты в дату погашения (графика купонов у площадки нет).
SINGLE_PAYMENT: tuple[str, ...] = (
    r"календарных дней от даты выпуска",
    r"Срок \(дата\) исполнения обязательств",
    r"в дату погашения Токенов",
    r"в Дату исполнения",
)
#: Обеспечение выпуска: залог прав требования либо явное «не осуществляется».
COLLATERAL_NEGATIVE: tuple[str, ...] = (
    r"обеспечение выпуска[^.]{0,120}не осуществляется",
    r"обеспечени\w*[^.]{0,120}не осуществляется",
    r"необеспеченн\w*",
    r"не обеспечен\w*",
)
COLLATERAL_POSITIVE: tuple[str, ...] = (
    r"обеспечивается залогом",
    r"Вид предоставляемого обеспечения\s*:\s*залог",
    r"Исполнение обязательств по Токенам обеспечивается",
)
#: Ответственность эмитента: неустойка/пени и оговорка об ограничении.
#: Порядок важен: сначала конкретные разделы о неустойке («пени в размере»),
#: иначе первой сработает общая формулировка из терминов.
DEFAULT_TERMS: tuple[str, ...] = (
    r"неустойк\w*\s+в\s+виде",
    r"пени в размере",
    r"неустойк\w*",
    r"ограничение оснований и/или размера ответственности",
)


def _rub_amount(tail: str) -> Decimal | None:
    """Сумма из фрагмента, только если она номинирована в рублях."""
    if "руб" not in tail.lower():
        return None
    value = parse_amount(tail)
    return value if value is not None and value > 0 else None


def _payoff_amount(tail: str) -> Decimal | None:
    """Сумма к погашению из фрагмента (в рублях).

    Площадка пишет объём прав одной суммой («1 025 520,55 (…) рублей»,
    «1 016 397,26 руб.») либо двумя слагаемыми («500,00 руб. (…) – цена
    приобретения … и 9,70 руб. (…) - начисленные проценты»). Сложение явно
    указанных в документе сумм — не домысел: результат совпадает с фактической
    выплатой при погашении. Валютные выпуски (юани) сюда не попадают: без слова
    «руб» функция возвращает ``None``.
    """
    if "руб" not in tail.lower():
        return None
    first = parse_amount(tail)
    if first is None or first <= 0:
        return None
    extra = re.search(r"\bи\s+(?P<amount>\d[\d\s\u00a0]*[.,]?\d*)\s*руб", tail, re.IGNORECASE)
    if extra is None:
        return first
    second = parse_amount(extra.group("amount"))
    return first + second if second is not None and second > 0 else first


def _cut_name(raw: str) -> str | None:
    """Обрезать наименование эмитента по началу реквизитов («ИНН», «Адрес», …)."""
    name = raw
    for marker in NAME_CUT:
        index = name.find(marker)
        if index > 0:
            name = name[:index]
    cleaned = name.strip(" .,:;—-\t")
    return cleaned or None


class LighthouseProfile(BaseTermsProfile):
    """Правила разбора решений о выпуске ООО «Лайтхаус»."""

    name: ClassVar[str] = TEMPLATE
    forbidden_inn: ClassVar[frozenset[str]] = frozenset({OPERATOR_INN})
    forbidden_ogrn: ClassVar[frozenset[str]] = frozenset({OPERATOR_OGRN})
    collateral_negative: ClassVar[tuple[str, ...]] = COLLATERAL_NEGATIVE
    collateral_positive: ClassVar[tuple[str, ...]] = COLLATERAL_POSITIVE
    default_terms_patterns: ClassVar[tuple[str, ...]] = DEFAULT_TERMS

    # ------------------------------------------------------------------
    # Реквизиты эмитента
    # ------------------------------------------------------------------
    def issuer_requisites(self, document: PdfDocument) -> dict[str, str | None]:
        """Наименование, ИНН и ОГРН эмитента из раздела 1.1.

        Раздел размечен пунктами 1.1.1–1.1.4, а не таблицей «подпись —
        значение», поэтому реквизиты ищутся по подписям во всём тексте; ИНН и
        ОГРН оператора ОИС (раздел 2.3) отбрасываются явно.
        """
        text = flatten(" ".join(page.text for page in document.pages))
        name_match = NAME_RE.search(text)
        short_match = SHORT_NAME_RE.search(text)
        ogrn_match = OGRN_RE.search(text)
        inn_match = INN_RE.search(text)
        inn = inn_match.group("inn") if inn_match is not None else None
        ogrn = ogrn_match.group("ogrn") if ogrn_match is not None else None
        name = _cut_name(name_match.group("name")) if name_match is not None else None
        short_name = _cut_name(short_match.group("name")) if short_match is not None else None
        return {
            "issuer_name": name,
            "issuer_short_name": short_name,
            "issuer_inn": None if inn in self.forbidden_inn else inn,
            "issuer_ogrn": None if ogrn in self.forbidden_ogrn else ogrn,
        }

    # ------------------------------------------------------------------
    # Параметры выпуска
    # ------------------------------------------------------------------
    def nominal(self, document: PdfDocument) -> Decimal | None:
        """Цена приобретения одного Токена — только для рублёвых выпусков."""
        for page in document.pages:
            flat = flatten(page.text)
            for match in NOMINAL_RE.finditer(flat):
                value = _rub_amount(match.group("tail"))
                if value is not None:
                    return value
        return None

    def quantity(self, document: PdfDocument) -> int | None:
        """Количество выпускаемых Токенов («100 Токенов», «1 (Один) Токен»)."""
        for page in document.pages:
            match = QUANTITY_RE.search(flatten(page.text))
            if match is None:
                continue
            value = parse_amount(match.group("tail"))
            if value is not None and value == value.to_integral_value() and value > 0:
                return int(value)
        return None

    def payoff(self, document: PdfDocument) -> Decimal | None:
        """Сумма к погашению одного Токена (пункт 1.3.1), если она в рублях."""
        for page in document.pages:
            flat = flatten(page.text)
            for match in PAYOFF_RE.finditer(flat):
                value = _payoff_amount(match.group("tail"))
                if value is not None:
                    return value
        return None

    def term_days(self, document: PdfDocument) -> int | None:
        """Срок обращения в календарных днях («57 (пятьдесят семь) дней»)."""
        for page in document.pages:
            match = TERM_DAYS_RE.search(flatten(page.text))
            if match is None:
                continue
            days = int(match.group("days"))
            if 1 <= days <= 3650:
                return days
        return None

    def derived_rate(self, document: PdfDocument) -> Decimal | None:
        """Эквивалентная годовая ставка (ACT/365) из суммы к погашению.

        Ставки в документе нет, зато есть цена приобретения, сумма к погашению
        и срок. Ставка возвращается только когда все три числа найдены и
        результат лежит в разумных границах; иначе ``None`` (числа не
        выдумываются).
        """
        nominal = self.nominal(document)
        payoff = self.payoff(document)
        days = self.term_days(document)
        if nominal is None or payoff is None or days is None or payoff <= nominal:
            return None
        rate = (payoff - nominal) / nominal * Decimal(365) / Decimal(days) * HUNDRED
        return rate if 0 < rate <= HUNDRED else None

    def coupon(
        self, document: PdfDocument
    ) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
        """Флоатер «Ключевая ставка + спред», ставка текстом или из погашения."""
        for page in document.pages:
            flat = flatten(page.text)
            spread_match = FLOATER_SPREAD_RE.search(flat)
            if spread_match is not None:
                spread = parse_amount(spread_match.group("spread"))
                if spread is not None:
                    return CouponType.FLOATER, None, spread
            floater = FLOATER_RE.search(flat)
            if floater is not None:
                spread = parse_amount(floater.group(2))
                if spread is not None:
                    negative = floater.group(1) in ("-", "\u2212", "\u2013", "\u2014")
                    return CouponType.FLOATER, None, (-spread if negative else spread)
            fixed = FIXED_RATE_RE.search(flat)
            if fixed is not None:
                rate = parse_amount(fixed.group("rate"))
                if rate is not None and 0 < rate <= HUNDRED:
                    return CouponType.FIXED, rate, None

        derived = self.derived_rate(document)
        if derived is not None:
            return CouponType.FIXED, derived, None
        return None, None, None

    def placement(self, document: PdfDocument, starts: tuple[date, ...]) -> date | None:
        """Дата размещения: «Датой начала размещения выпускаемых … «20» октября 2022г.»."""
        value = first_any_date(document, PLACEMENT_LABELS, window=240)
        if value is None and starts:
            return starts[0]
        return value

    def maturity(self, document: PdfDocument, payments: tuple[date, ...]) -> date | None:
        """Дата погашения: прямая дата из пункта 1.3.4 либо размещение + срок.

        Площадка публикует дату погашения не всегда: в части решений указан
        только срок в календарных днях от даты выпуска. Сложение двух
        извлечённых значений — прямое следствие документа, а не домысел.
        """
        explicit = first_any_date(document, MATURITY_LABELS, window=200)
        if explicit is not None:
            return explicit
        placement = self.placement(document, ())
        days = self.term_days(document)
        if placement is not None and days is not None:
            return placement + timedelta(days=days)
        return payments[-1] if payments else None

    def schedule(self, document: PdfDocument) -> tuple[tuple[date, ...], tuple[date, ...]]:
        """Графика купонных выплат у площадки нет — только выплата при погашении."""
        return (), ()

    def bullet_payments(self, document: PdfDocument, maturity: date) -> tuple[date, ...]:
        """Единственная выплата в дату погашения (срок или дата исполнения)."""
        for page in document.pages:
            text = flatten(page.text)
            if any(re.search(pattern, text, re.IGNORECASE) for pattern in SINGLE_PAYMENT):
                return (maturity,)
        return ()


__all__ = [
    "COLLATERAL_NEGATIVE",
    "COLLATERAL_POSITIVE",
    "DEFAULT_TERMS",
    "FLOATER_SPREAD_RE",
    "OPERATOR_INN",
    "OPERATOR_OGRN",
    "PLACEMENT_LABELS",
    "TEMPLATE",
    "LighthouseProfile",
]
