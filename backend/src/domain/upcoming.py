"""Чистый разбор и матчинг анонсов размещений ЦФА (этап 6.1).

Модуль не делает ввода-вывода и не знает про БД: на вход — уже полученный
текст поста/новости, на выход — структурированный анонс. Это позволяет
тестировать правила без сети и использовать их и в CLI, и в API.

Правила намеренно консервативные:

* текст без маркеров размещения (или с маркерами рекламы/дайджеста) — шум;
* ставка, объём и даты извлекаются только регулярками по явным формам
  («22,5 % годовых», «КС + 3%», «8 млрд ₽», «Размещение: 23.11.2026–27.11.2026»,
  «сбор заявок с 27 ноября по 2 декабря»);
* если в тексте нет ни одного факта выпуска и нет глагола-анонса
  («готовит», «планирует», «выпустит»), это новость, а не анонс;
* стадия (``open_book`` / ``scheduled`` / ``early_announcement`` / ``expired``)
  считается по датам сбора заявок относительно переданного момента времени;
* матчинг с БД — только по ИНН из текста, точному нормализованному
  наименованию или консервативному сравнению наименований
  (:func:`domain.names.company_names_match`); лучше не связать, чем связать
  чужого эмитента.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from domain.inn import InvalidInnError, validate_inn
from domain.names import company_names_match, normalize_company_name
from domain.types import AnnouncementCouponKind, AnnouncementStage

#: Московское время: даты и время сбора заявок в анонсах указаны по Москве.
MOSCOW_TZ = ZoneInfo("Europe/Moscow")
#: Раньше этого года даты в источниках — мусор (``0001-01-01`` у Токеона).
MIN_YEAR = 2000
#: Допустимое расхождение даты выпуска при матчинге анонса с выпуском ОИС.
MATCH_DATE_WINDOW_DAYS = 45
#: Допустимое расхождение ставки при матчинге, п.п.
MATCH_RATE_TOLERANCE = Decimal("0.5")
#: Предел длины заголовка анонса (колонка `title` — 512 символов).
TITLE_LIMIT = 200

#: Маркеры размещения: без них текст считается общей новостью.
PLACEMENT_MARKERS: tuple[str, ...] = (
    "сбор заявок",
    "размещени",
    "разместит",
    "выходит на рынок",
    "ориентир",
    "купон",
    "цфа",
    "выпуск",
    "выпуст",
    "погашени",
    "доходност",
    "hardcap",
    "softcap",
    "номинал",
)
#: Маркеры шума: дайджесты прошедшей недели, реклама, обучение и розыгрыши.
NOISE_MARKERS: tuple[str, ...] = (
    "дайджест",
    "розыгрыш",
    "промокод",
    "вебинар",
    "вакансия",
    "подписывайтесь",
    "итоги недели",
    "курс валют",
)
#: Глаголы-анонсы: разрешают ранний анонс без ставки и сроков.
ANNOUNCE_VERBS: tuple[str, ...] = (
    "готовит",
    "готовятся",
    "планирует",
    "выпустит",
    "разместит",
    "выйдет",
    "состоится",
    "запустит",
    "привлечёт",
    "привлечет",
    "привлекут",
)

#: Месяцы в русских датах («27 ноября»).
MONTHS: dict[str, int] = {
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
_MONTH_PATTERN = "|".join(MONTHS)

#: Названия ОИС в тексте → слаг площадки (как в `ingestion.ois`).
OIS_SLUG_MARKERS: dict[str, tuple[str, ...]] = {
    "atomyze": ("атомайз", "atomyze"),
    "tokeon": ("токеон", "tokeon"),
    "cfahub": ("цфа хаб", "цфа хаб", "cfahub"),
    "sber": ("сбербанк", "сбер (цифровые активы)", "сбер", "dfa.sber"),
    "atoken": ("а-токен", "а токен", "атокен", "альфа-банк"),
    "spbexchange": ("спб биржа", "спб бирж"),
    "vtbcapital": ("втб капитал",),
    "vtb": ("втб",),
    "uralsib": ("уралсиб",),
    "lighthouse": ("лайтхаус", "lighthouse"),
    "mrz": ("мрц",),
    "madrigal": ("мадригал",),
    "gazprombank": ("газпромбанк", "банк гпб", "gazprombank"),
    # «СТАТУС» — слишком общее слово («статус выпуска»), поэтому только явные маркеры.
    "rostatus": ("ро «статус»", 'ро "статус"', "ро статус", "rostatus", "dfa.rostatus.ru"),
    "masterchain": ("мастерчейн", "masterchain"),
    "efbank": ("еврофинанс", "моснарбанк", "efbank"),
    "sputnik": ("спутник цфа", "спутник-cfa", "sputnik-cfa", "спутник cfa"),
}
#: Слаг площадки → `dfa_issues.ois_name` (для матчинга с выпусками ОИС).
OIS_SLUG_TO_NAME: dict[str, str] = {
    "atomyze": "Атомайз",
    "tokeon": "Токеон",
    "cfahub": "ЦФА Хаб",
    "sber": "Сбер (Цифровые активы)",
    "atoken": "А-Токен (Альфа-Банк)",
    "spbexchange": "СПБ Биржа",
    "vtb": "ВТБ",
    "vtbcapital": "ВТБ Капитал Трейдинг",
    "uralsib": "Банк Уралсиб",
    "lighthouse": "Лайтхаус",
    "mrz": "МРЦ",
    "madrigal": "Мадригал ОИС",
    "gazprombank": "Газпромбанк",
    "rostatus": "СТАТУС",
    "masterchain": "Мастерчейн",
    "efbank": "Еврофинанс Моснарбанк",
    "sputnik": "Спутник ЦФА",
}

#: Идентификатор web-источника радара для известных доменов (без `www.`).
WEB_SOURCE_NAMES: dict[str, str] = {
    "cbonds.ru": "web:cbonds",
}


def web_source_name(locator: str) -> str:
    """Идентификатор web-источника: ``web:cbonds`` для cbonds.ru, иначе ``web:<хост>``."""
    host = (urlsplit(locator).hostname or locator).casefold()
    host = host.removeprefix("www.")
    known = WEB_SOURCE_NAMES.get(host)
    if known is not None:
        return known
    return f"web:{host}"[:64]


_SPACES_RE = re.compile(r"[\s\u00a0]+")
#: Строки рекламной маркировки: не участвуют в разборе.
_AD_LINE_RE = re.compile(r"^\s*(?:реклама|erid)\b.*$", re.IGNORECASE | re.MULTILINE)
_INN_RE = re.compile(r"(?<!\d)(\d{10}|\d{12})(?!\d)")

#: Флоатер: «КС + 3%», «ключевая ставка − 0,75 п.п.».
_FLOATER_RE = re.compile(
    r"(?:кс|ключевая\s+ставка)\s*(?:\([^)]*\))?\s*([+\-−–])\s*(\d{1,2}(?:[.,]\d{1,2})?)\s*(?:%|п\.\s?п\.)",
    re.IGNORECASE,
)
#: Фиксированная ставка с явным словом-маркером: «Ставка 20%», «доходность 22,5%».
_FIXED_RATE_RE = re.compile(
    r"(?:ставка|купон\w*|доходность|ориентир)\s*(?:составляет|—|–|-|:)?\s*"
    r"(\d{1,2}(?:[.,]\d{1,2})?)\s*%",
    re.IGNORECASE,
)
#: «до 19%» — только при наличии в тексте слова-контекста ставки: иначе «до 30%»
#: в обзоре про субсидии/скидки превратилось бы в ставку выпуска.
_UP_TO_RATE_RE = re.compile(r"до\s*(\d{1,2}(?:[.,]\d{1,2})?)\s*%", re.IGNORECASE)
_RATE_CONTEXT_RE = re.compile(r"ставк|купон|доходност", re.IGNORECASE)
#: Любой процент с «годовых»: «22,5 % годовых».
_ANNUAL_PERCENT_RE = re.compile(
    r"(\d{1,2}(?:[.,]\d{1,2})?)\s*%\s*годовы\w*",
    re.IGNORECASE,
)
_DISCOUNT_RE = re.compile(r"\bдисконт", re.IGNORECASE)

#: Объём: «Hardcap: 1 000 000 000 ₽», «объём 8 млрд рублей», «на сумму 2,5 млрд ₽».
_VOLUME_RE = re.compile(
    r"(?:hardcap|softcap|объ[её]м(?:\s+выпуска)?|на\s+сумму)\s*(?:составляет|—|–|-|:)?\s*"
    r"([\d\s\u00a0.,]+?)\s*(млрд|млн|тыс\.?|₽|руб\w*\.?)",
    re.IGNORECASE,
)
#: Множители объёма к рублям.
VOLUME_MULTIPLIERS: dict[str, Decimal] = {
    "тыс": Decimal(1_000),
    "млн": Decimal(1_000_000),
    "млрд": Decimal(1_000_000_000),
}

#: Диапазон дат в числовом виде: «23.11.2026–27.11.2026».
_DOTTED_RANGE_RE = re.compile(r"(\d{1,2})\.(\d{2})\.(\d{4})\s*[–—\-]\s*(\d{1,2})\.(\d{2})\.(\d{4})")
#: Диапазон «с 20.12.2026 по 25.12.2026» (без тире).
_DOTTED_FROM_TO_RE = re.compile(
    r"с\s*(\d{1,2})\.(\d{2})\.(\d{4})\s*(?:по|до)\s*(\d{1,2})\.(\d{2})\.(\d{4})",
    re.IGNORECASE,
)
#: Диапазон дат с месяцами: «с 27 ноября, 10:00 МСК, до 2 декабря, 15:00 МСК».
_MONTH_RANGE_RE = re.compile(
    rf"с\s*(\d{{1,2}})\s+({_MONTH_PATTERN})(?:\s*,?\s*(\d{{4}}))?"
    rf"(?:[,\s]+(\d{{1,2}}):(\d{{2}}))?"
    rf"(?:[^.;\n]{{0,40}}?до\s*(\d{{1,2}})\s+({_MONTH_PATTERN})"
    rf"(?:\s*,?\s*(\d{{4}}))?(?:[,\s]+(\d{{1,2}}):(\d{{2}}))?)?",
    re.IGNORECASE,
)
#: Дата погашения: «погашение 22.05.2027».
_MATURITY_DATE_RE = re.compile(
    r"погашени\w*\s*(?:—|–|-|:)?\s*(\d{1,2})\.(\d{2})\.(\d{4})",
    re.IGNORECASE,
)
#: Срок: «9 месяцев», «365 дней», «погашение 365 дней».
_TERM_RE = re.compile(
    r"(?<![\d.,])(\d{1,3})\s*(дней|дня|день|месяцев|месяца|месяц|лет|года|год)\b",
    re.IGNORECASE,
)
#: Круг инвесторов.
_QUALIFIED_ONLY_RE = re.compile(r"только\s+(?:для\s+)?квалифицированн\w*", re.IGNORECASE)
_NON_QUALIFIED_RE = re.compile(r"неквалифицированн\w*", re.IGNORECASE)
#: Наименование с ОПФ: «ООО "АЛЬФА-ФАКТОРИНГ"», «АО «Гознак»».
_LEGAL_ISSUER_RE = re.compile(r"\b(?:ООО|АО|ПАО|ЗАО|ОАО|ИП)\s*[«\"“']([^»\"”'\n]{2,160})[»\"”']")
#: Явное указание эмитента: «Эмитент: …».
_EXPLICIT_ISSUER_RE = re.compile(
    r"(?:эмитент|компания)\s*(?:—|–|-|:)\s*([^\n.;]{2,160})", re.IGNORECASE
)
#: Наименование в начале фразы перед глаголом-действием: «Termoland снова выходит…».
_ACTION_ISSUER_RE = re.compile(
    r"^([A-ZА-ЯЁ][\w\-.«»\" ]{1,60}?)\s+(?:снова\s+)?"
    r"(?:выходит|готовит|выпустит|разместит|привлекает|планирует)\b",
    re.MULTILINE,
)


def normalize_text(value: str) -> str:
    """Привести текст к сравнимому виду: без рекламных строк и лишних пробелов."""
    cleaned = _AD_LINE_RE.sub(" ", value)
    return _SPACES_RE.sub(" ", cleaned).strip()


def parse_decimal(value: str) -> Decimal | None:
    """Разобрать число из текста («1 000 000,5» → ``Decimal``), мусор → ``None``."""
    cleaned = value.replace(" ", "").replace("\u00a0", "").replace(",", ".")
    if not cleaned or cleaned.count(".") > 1:
        return None
    try:
        parsed = Decimal(cleaned)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def _moscow_moment(
    day: int, month: int, year: int, hour: int | None, minute: int | None
) -> datetime | None:
    """Момент по Москве с необязательным временем → aware-``datetime`` (UTC)."""
    try:
        moment = datetime(year, month, day, hour or 0, minute or 0, tzinfo=MOSCOW_TZ)
    except ValueError:
        return None
    return moment.astimezone(ZoneInfo("UTC"))


def _published_year(published_at: datetime | None, now: datetime) -> int:
    """Год для дат без года: год публикации поста (или текущий)."""
    reference = published_at or now
    return reference.astimezone(MOSCOW_TZ).year


def detect_ois_slug(text: str) -> str | None:
    """Определить площадку ОИС по упоминанию в тексте (``None`` — не упомянута)."""
    lowered = text.casefold()
    for slug, markers in OIS_SLUG_MARKERS.items():
        if any(marker in lowered for marker in markers):
            return slug
    return None


def find_inn(text: str) -> str | None:
    """Первая валидная по контрольной сумме последовательность из 10/12 цифр."""
    for match in _INN_RE.finditer(text):
        try:
            return validate_inn(match.group(1))
        except InvalidInnError:
            continue
    return None


def title_from_text(text: str) -> str:
    """Заголовок анонса — первая непустая строка (обрезается до 200 символов)."""
    for line in text.splitlines():
        cleaned = line.strip(" \t—-•✅📊📚👉🔗")
        if cleaned:
            return cleaned[:TITLE_LIMIT]
    return "Анонс размещения ЦФА"


def is_placement_announcement(text: str) -> bool:
    """Похож ли текст на анонс размещения (а не на общую новость или рекламу)."""
    normalized = normalize_text(text).casefold()
    if not normalized:
        return False
    if any(marker in normalized for marker in NOISE_MARKERS):
        return False
    hits = sum(1 for marker in PLACEMENT_MARKERS if marker in normalized)
    return hits >= 2


def _extract_rate(
    text: str,
) -> tuple[AnnouncementCouponKind, Decimal | None, str | None]:
    """Ставка из текста: ``(тип купона, ставка % годовых, текст ставки)``."""
    floater = _FLOATER_RE.search(text)
    if floater is not None:
        sign = "-" if floater.group(1) in "-−–" else "+"
        spread = parse_decimal(floater.group(2))
        if spread is not None:
            return (
                AnnouncementCouponKind.FLOATER,
                None,
                f"КС {sign} {_rate_text(spread)}%",
            )
    patterns = [_FIXED_RATE_RE, _ANNUAL_PERCENT_RE]
    if _RATE_CONTEXT_RE.search(text):
        patterns.append(_UP_TO_RATE_RE)
    for pattern in patterns:
        match = pattern.search(text)
        if match is None:
            continue
        rate = parse_decimal(match.group(1))
        if rate is not None and rate > 0:
            return AnnouncementCouponKind.FIXED, rate, f"{_rate_text(rate)}% годовых"
    if _DISCOUNT_RE.search(text):
        return AnnouncementCouponKind.DISCOUNT, None, "дисконт"
    return AnnouncementCouponKind.UNKNOWN, None, None


def extract_volume_rub(text: str) -> Decimal | None:
    """Объём выпуска из текста в рублях («8 млрд ₽» → ``8000000000``).

    Если в карточке есть и softcap, и hardcap, берётся **hardcap** — это
    декларируемый максимальный объём выпуска, а не минимальный порог.
    """
    match: re.Match[str] | None = None
    for candidate in _VOLUME_RE.finditer(text):
        if match is None:
            match = candidate
        if candidate.group(0).casefold().startswith("hardcap"):
            match = candidate
            break
    if match is None:
        return None
    amount = parse_decimal(match.group(1))
    if amount is None or amount <= 0:
        return None
    unit = match.group(2).casefold()
    for prefix, multiplier in VOLUME_MULTIPLIERS.items():
        if unit.startswith(prefix):
            return (amount * multiplier).quantize(Decimal("0.01"))
    return amount.quantize(Decimal("0.01"))


def extract_book_period(
    text: str,
    *,
    published_at: datetime | None,
    now: datetime,
) -> tuple[datetime | None, datetime | None]:
    """Сроки сбора заявок (UTC): сначала числовой диапазон, затем «с … до …»."""
    match = _DOTTED_RANGE_RE.search(text) or _DOTTED_FROM_TO_RE.search(text)
    if match is not None:
        start = _moscow_moment(int(match.group(1)), int(match.group(2)), int(match.group(3)), 0, 0)
        end = _moscow_moment(int(match.group(4)), int(match.group(5)), int(match.group(6)), 23, 59)
        if start is not None and end is not None and end >= start:
            return start, end

    month_range = _MONTH_RANGE_RE.search(text)
    if month_range is None:
        return None, None
    year = _published_year(published_at, now)
    start_year = int(month_range.group(3)) if month_range.group(3) else year
    start = _moscow_moment(
        int(month_range.group(1)),
        MONTHS[month_range.group(2).casefold()],
        start_year,
        int(month_range.group(4)) if month_range.group(4) else None,
        int(month_range.group(5)) if month_range.group(5) else None,
    )
    if start is None:
        return None, None
    if month_range.group(6) is None:
        return start, None
    end_year = int(month_range.group(8)) if month_range.group(8) else start_year
    end = _moscow_moment(
        int(month_range.group(6)),
        MONTHS[month_range.group(7).casefold()],
        end_year,
        int(month_range.group(9)) if month_range.group(9) else None,
        int(month_range.group(10)) if month_range.group(10) else None,
    )
    if end is None:
        return start, None
    if end < start:
        # Диапазон через Новый год: «с 27 декабря до 10 января».
        end = _moscow_moment(
            int(month_range.group(6)),
            MONTHS[month_range.group(7).casefold()],
            end_year + 1,
            int(month_range.group(9)) if month_range.group(9) else None,
            int(month_range.group(10)) if month_range.group(10) else None,
        )
    return start, end


def extract_maturity_date(text: str) -> date | None:
    """Дата погашения из текста («погашение 22.05.2027»)."""
    match = _MATURITY_DATE_RE.search(text)
    if match is None:
        return None
    try:
        return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    except ValueError:
        return None


def extract_term_days(text: str) -> int | None:
    """Срок выпуска в днях («9 месяцев» → 270, «365 дней» → 365)."""
    match = _TERM_RE.search(text)
    if match is None:
        return None
    amount = int(match.group(1))
    unit = match.group(2).casefold()
    if unit.startswith("месяц"):
        return amount * 30
    if unit.startswith(("год", "лет")):
        return amount * 365
    return amount


def extract_qualified_only(text: str) -> bool | None:
    """Круг инвесторов: ``True`` — только квалы, ``False`` — доступно неквалам."""
    if _NON_QUALIFIED_RE.search(text):
        return False
    if _QUALIFIED_ONLY_RE.search(text):
        return True
    return None


def extract_issuer_name(text: str) -> str | None:
    """Наименование эмитента из текста анонса (``None`` — не распознано).

    Рекламная маркировка («Реклама: … erid: …») отбрасывается: там указан
    рекламодатель, а не обязательно эмитент.
    """
    cleaned = _AD_LINE_RE.sub(" ", text)
    legal = _LEGAL_ISSUER_RE.search(cleaned)
    if legal is not None:
        return legal.group(1).strip()[:256]
    explicit = _EXPLICIT_ISSUER_RE.search(cleaned)
    if explicit is not None:
        return explicit.group(1).strip(" «»\"'")[:256]
    action = _ACTION_ISSUER_RE.search(cleaned)
    if action is not None:
        candidate = action.group(1).strip()
        if candidate and len(candidate) <= 80:
            return candidate[:256]
    return _card_issuer_name(cleaned)


#: Поля карточки выпуска: строка перед ними — наименование эмитента.
_CARD_FIELD_RE = re.compile(
    r"^\s*(?:размещение|softcap|hardcap|ставка|погашение)\s*:", re.IGNORECASE
)


def _card_issuer_name(text: str) -> str | None:
    """Эмитент из карточки выпуска: строка прямо перед полями «Размещение:/Hardcap:»."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for index in range(1, len(lines)):
        if not _CARD_FIELD_RE.match(lines[index]):
            continue
        candidate = lines[index - 1].strip(" «»\"'—-•")
        if 2 <= len(candidate) <= 120:
            return candidate[:256]
    return None


def _rate_text(value: Decimal) -> str:
    """Число ставки без экспоненты и лишних нулей: ``20``, ``22.5``, ``18.25``."""
    text = format(value.quantize(Decimal("0.0001")), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def classify_stage(
    *,
    book_start_at: datetime | None,
    book_end_at: datetime | None,
    now: datetime,
) -> AnnouncementStage:
    """Стадия анонса по срокам сбора заявок относительно ``now`` (UTC)."""
    if book_end_at is not None and book_end_at < now:
        return AnnouncementStage.EXPIRED
    if book_start_at is not None and book_start_at <= now:
        return AnnouncementStage.OPEN_BOOK
    if book_start_at is not None:
        return AnnouncementStage.SCHEDULED
    if book_end_at is not None:
        # Известен только дедлайн: до него сбор считается открытым.
        return AnnouncementStage.OPEN_BOOK
    return AnnouncementStage.EARLY_ANNOUNCEMENT


@dataclass(frozen=True, slots=True)
class ParsedAnnouncement:
    """Структурированный анонс размещения, извлечённый из текста источника."""

    title: str
    issuer_name_raw: str | None
    ois_slug: str | None
    rate_text: str | None
    coupon_kind: AnnouncementCouponKind
    expected_rate_pct: Decimal | None
    volume_rub: Decimal | None
    book_start_at: datetime | None
    book_end_at: datetime | None
    maturity_date: date | None
    term_days: int | None
    qualified_only: bool | None
    stage: AnnouncementStage

    @property
    def has_facts(self) -> bool:
        """Есть ли в анонсе хотя бы один параметр выпуска."""
        return (
            any(
                value is not None
                for value in (
                    self.expected_rate_pct,
                    self.volume_rub,
                    self.book_start_at,
                    self.book_end_at,
                    self.maturity_date,
                    self.term_days,
                )
            )
            or self.coupon_kind is not AnnouncementCouponKind.UNKNOWN
        )


def parse_announcement(
    text: str,
    *,
    published_at: datetime | None,
    now: datetime,
) -> ParsedAnnouncement | None:
    """Разобрать текст поста/новости в анонс (``None`` — это не анонс размещения).

    :param published_at: момент публикации (UTC) — по нему восстанавливается год
        у дат без года («с 27 ноября»).
    :param now: текущий момент (UTC) для классификации стадии.
    """
    if not is_placement_announcement(text):
        return None
    normalized = normalize_text(text)
    coupon_kind, expected_rate, rate_text = _extract_rate(normalized)
    book_start, book_end = extract_book_period(normalized, published_at=published_at, now=now)
    parsed = ParsedAnnouncement(
        title=title_from_text(text),
        issuer_name_raw=extract_issuer_name(text),
        ois_slug=detect_ois_slug(normalized),
        rate_text=rate_text,
        coupon_kind=coupon_kind,
        expected_rate_pct=expected_rate,
        volume_rub=extract_volume_rub(normalized),
        book_start_at=book_start,
        book_end_at=book_end,
        maturity_date=extract_maturity_date(normalized),
        term_days=extract_term_days(normalized),
        qualified_only=extract_qualified_only(normalized),
        stage=classify_stage(book_start_at=book_start, book_end_at=book_end, now=now),
    )
    if parsed.has_facts and (parsed.issuer_name_raw or parsed.book_start_at is not None):
        return parsed
    lowered = normalized.casefold()
    if any(verb in lowered for verb in ANNOUNCE_VERBS):
        return parsed
    return None


@dataclass(frozen=True, slots=True)
class IssuerCandidate:
    """Кандидат на сопоставление из таблицы ``issuers`` (без ORM в домене)."""

    id: int
    inn: str
    name: str
    short_name: str | None = None


@dataclass(frozen=True, slots=True)
class IssueCandidate:
    """Кандидат на сопоставление из таблицы ``dfa_issues`` (без ORM в домене)."""

    id: int
    issuer_inn: str | None
    issuer_name: str | None
    ois_name: str
    external_id: str
    placement_date: date | None
    coupon_rate: Decimal | None
    maturity_date: date | None


@dataclass(frozen=True, slots=True)
class IssuerMatch:
    """Результат сопоставления анонса с эмитентом."""

    issuer: IssuerCandidate
    confidence: Decimal


@dataclass(frozen=True, slots=True)
class IssueMatch:
    """Результат сопоставления анонса с официальным выпуском ОИС."""

    issue: IssueCandidate
    confidence: Decimal


_CONFIDENCE_INN = Decimal("1.000")
_CONFIDENCE_EXACT_NAME = Decimal("0.900")
_CONFIDENCE_FUZZY_NAME = Decimal("0.750")


def match_issuer(
    parsed: ParsedAnnouncement,
    *,
    text: str,
    candidates: list[IssuerCandidate],
) -> IssuerMatch | None:
    """Сопоставить анонс с эмитентом из БД (ИНН → точное имя → сравнение имён)."""
    inn = find_inn(text)
    if inn is not None:
        for candidate in candidates:
            if candidate.inn == inn:
                return IssuerMatch(candidate, _CONFIDENCE_INN)

    name = parsed.issuer_name_raw
    if not name:
        return None
    normalized = normalize_company_name(name)
    if not normalized:
        return None
    for candidate in candidates:
        if normalize_company_name(candidate.name) == normalized:
            return IssuerMatch(candidate, _CONFIDENCE_EXACT_NAME)
    for candidate in candidates:
        if candidate.short_name and normalize_company_name(candidate.short_name) == normalized:
            return IssuerMatch(candidate, _CONFIDENCE_EXACT_NAME)

    for candidate in candidates:
        for variant in (candidate.name, candidate.short_name):
            if variant and company_names_match(name, variant):
                return IssuerMatch(candidate, _CONFIDENCE_FUZZY_NAME)
    return None


def match_issue(
    parsed: ParsedAnnouncement,
    *,
    issuer: IssuerCandidate | None,
    candidates: list[IssueCandidate],
) -> IssueMatch | None:
    """Найти официальный выпуск ОИС, которому соответствует анонс.

    Учитываются эмитент (ИНН или наименование), площадка (если упомянута),
    близость даты размещения и совпадение ставки. Уверенность растёт с числом
    совпавших признаков: 0.600 — только эмитент, до 0.950 — все признаки.
    """
    issuer_inn = issuer.inn if issuer is not None else None
    issuer_name = issuer.name if issuer is not None else parsed.issuer_name_raw
    ois_name = OIS_SLUG_TO_NAME.get(parsed.ois_slug) if parsed.ois_slug else None
    book_anchor = parsed.book_start_at or parsed.book_end_at
    anchor = book_anchor.date() if book_anchor is not None else None

    best: IssueMatch | None = None
    for candidate in candidates:
        same_issuer = (issuer_inn is not None and candidate.issuer_inn == issuer_inn) or (
            issuer_name is not None
            and candidate.issuer_name is not None
            and company_names_match(issuer_name, candidate.issuer_name)
        )
        if not same_issuer:
            continue
        confidence = Decimal("0.600")
        if ois_name is not None:
            if candidate.ois_name != ois_name:
                continue
            confidence += Decimal("0.200")
        if anchor is not None:
            if candidate.placement_date is None:
                continue
            delta = abs((candidate.placement_date - anchor).days)
            if delta > MATCH_DATE_WINDOW_DAYS:
                continue
            confidence += Decimal("0.150") if delta <= 7 else Decimal("0.100")
        if parsed.expected_rate_pct is not None and candidate.coupon_rate is not None:
            if abs(candidate.coupon_rate - parsed.expected_rate_pct) > MATCH_RATE_TOLERANCE:
                continue
            confidence += Decimal("0.050")
        if (
            parsed.maturity_date is not None
            and candidate.maturity_date is not None
            and abs((candidate.maturity_date - parsed.maturity_date).days) > MATCH_DATE_WINDOW_DAYS
        ):
            continue
        confidence = min(confidence, Decimal("0.950"))
        if best is None or confidence > best.confidence:
            best = IssueMatch(candidate, confidence.quantize(Decimal("0.001")))
    return best


def time_left(target: datetime | None, *, now: datetime) -> tuple[int | None, int | None]:
    """Сколько осталось до ``target``: ``(дней, часов)``; ``None`` — срока нет."""
    if target is None:
        return None, None
    delta = target - now
    total_hours = int(delta.total_seconds() // 3600)
    if total_hours <= 0:
        return 0, 0
    return total_hours // 24, total_hours % 24


def reason_score(reasons: list[dict[str, object]]) -> int | None:
    """Суммарный вес причин риска эмитента (``risk_reasons[].points``)."""
    if not reasons:
        return None
    total = 0
    for reason in reasons:
        points = reason.get("points")
        if isinstance(points, int):
            total += points
        elif isinstance(points, str) and points.lstrip("-").isdigit():
            total += int(points)
    return total


__all__ = [
    "ANNOUNCE_VERBS",
    "MATCH_DATE_WINDOW_DAYS",
    "MOSCOW_TZ",
    "NOISE_MARKERS",
    "OIS_SLUG_MARKERS",
    "OIS_SLUG_TO_NAME",
    "PLACEMENT_MARKERS",
    "WEB_SOURCE_NAMES",
    "AnnouncementCouponKind",
    "AnnouncementStage",
    "IssueCandidate",
    "IssueMatch",
    "IssuerCandidate",
    "IssuerMatch",
    "ParsedAnnouncement",
    "classify_stage",
    "detect_ois_slug",
    "extract_book_period",
    "extract_issuer_name",
    "extract_maturity_date",
    "extract_qualified_only",
    "extract_term_days",
    "extract_volume_rub",
    "find_inn",
    "is_placement_announcement",
    "match_issue",
    "match_issuer",
    "normalize_text",
    "parse_announcement",
    "parse_decimal",
    "reason_score",
    "time_left",
    "title_from_text",
    "web_source_name",
]
