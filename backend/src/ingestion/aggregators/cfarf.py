"""Клиент и сверка агрегатора `цфа.рф` (`/api/baza.php`, этап 7.3).

Открытая «База выпусков ЦФА» отдаёт JSON без авторизации:
``GET https://xn--80a3bf.xn--p1ai/api/baza.php?q=&platform=&year=&sort=date&dir=desc&page=1&per=500&filters=1``
(2411 записей по 15 площадкам; ``per`` до 500, страниц 4). Важная особенность:
с дефолтным User-Agent httpx сайт отвечает **403**, поэтому запросы идут
только через проектный :class:`ingestion.http.MarketHttpClient` с явным UA и
вежливой паузой.

Модуль разделён на чистые части (тестируются без сети):

* :func:`parse_row` / :func:`parse_baza_payload` — JSON площадки → записи;
* :func:`reconcile_records` — сверка с нашей БД по ссылке на решение, дате и
  эмитенту (лучше не связать, чем связать чужой выпуск);
* :class:`CfarfClient` — постраничная загрузка всего массива.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from urllib.parse import unquote, urlsplit

import structlog

from domain.names import clean_issuer_name, company_names_match
from domain.types import CouponType
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.ois.base import RawOisIssue

logger = structlog.get_logger(__name__)

#: Публичный JSON «Базы выпусков ЦФА».
CFARF_API_URL: Final = "https://xn--80a3bf.xn--p1ai/api/baza.php"
#: Человекочитаемая страница базы (ссылка для записей-добора).
CFARF_BAZA_PAGE: Final = "https://xn--80a3bf.xn--p1ai/baza/cfa-releases.html"
#: Сколько записей на страницу просить (максимум площадки — 500).
DEFAULT_PER_PAGE: Final = 500
#: Защитный предел страниц пагинации.
MAX_PAGES: Final = 100
#: Вежливая пауза между страницами (WAF/rate-limit площадки).
DEFAULT_PAUSE_SECONDS: Final = 0.7
#: Допуск по дате при сверке: `цфа.рф` публикует дату решения/публикации,
#: а наш `placement_date` у части площадок — дата решения (расхождение 1–5 дней).
DATE_MATCH_WINDOW_DAYS: Final = 5
#: Хвостовой серийный номер выпуска ``цфа.рф`` после имени эмитента:
#: ``ООО "Дельта-Агро" №2``, ``ПАО "Совкомбанк"№42``, ``ООО "СЗ "Эволюция" №82D2FE4E``.
_SERIAL_TAIL_RE: Final = re.compile(r"\s*№.*$")
#: Расширенное окно даты при строгом совпадении «эмитент + ставка/спред»
#: (чтобы удалённые строгие дубли не пересоздавались при следующем прогоне).
DATE_MATCH_RATE_WINDOW_DAYS: Final = 7

#: Названия площадок в `цфа.рф` → `dfa_issues.ois_name` нашего проекта.
PLATFORM_TO_OIS: Final[dict[str, str]] = {
    "А-Токен": "А-Токен (Альфа-Банк)",
    "Атомайз": "Атомайз",
    "ВТБ Капитал Трейдинг": "ВТБ Капитал Трейдинг",
    "Еврофинанс Моснарбанк": "Еврофинанс Моснарбанк",
    "Лайтхаус": "Лайтхаус",
    "Мадригал": "Мадригал ОИС",
    "Мастерчейн": "Мастерчейн",
    "Мосбиржа": "Мосбиржа",
    "МРЦ": "МРЦ",
    "Сбербанк": "Сбер (Цифровые активы)",
    "СПБ Биржа": "СПБ Биржа",
    "Статус": "СТАТУС",
    "Токеон": "Токеон",
    "Уралсиб": "Банк Уралсиб",
    "ЦФА ХАБ": "ЦФА Хаб",
}

_DATE_RE: Final = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
_RATE_RE: Final = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
_FLOATER_RATE_RE: Final = re.compile(
    r"(?:кс|ключев\w*)\s*(?:ставк\w*)?\s*([+\-−–])\s*(\d+(?:[.,]\d+)?)", re.IGNORECASE
)


class CfarfError(RuntimeError):
    """Агрегатор `цфа.рф` не отдал данные или ответ не соответствует схеме."""


def platform_ois_name(platform: str | None) -> str:
    """Название ОИС в нашей БД для площадки `цфа.рф` (неизвестная — как есть)."""
    cleaned = " ".join((platform or "").split())
    return PLATFORM_TO_OIS.get(cleaned, cleaned or "Неизвестная площадка")


def _text(value: Any) -> str | None:
    """Непустая строка записи без лишних пробелов (``None`` — пусто)."""
    if value is None or isinstance(value, (bool, float)):
        return None
    cleaned = " ".join(str(value).split())
    return cleaned or None


def _parse_date(value: Any) -> date | None:
    """Дата ``ДД.ММ.ГГГГ`` из строки (``None`` — пусто/мусор)."""
    text = _text(value)
    if text is None:
        return None
    match = _DATE_RE.search(text)
    if match is None:
        return None
    try:
        return date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
    except ValueError:
        return None


def _decimal(value: Any) -> Decimal | None:
    """Денежное/числовое поле ``цфа.рф`` → ``Decimal`` (``float`` не принимается)."""
    text = _text(value)
    if text is None:
        return None
    cleaned = text.replace(" ", "").replace("\u00a0", "").replace(",", ".")
    try:
        parsed = Decimal(cleaned)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def parse_rate(value: str | None) -> tuple[Decimal | None, Decimal | None]:
    """Разобрать текстовую ставку ``цфа.рф``: ``(фикс. ставка, спред флоатера)``.

    ``18%`` / ``14,35%`` → ``(18, None)``; ``КС + 3%`` → ``(None, 3)``;
    пустая строка/мусор → ``(None, None)``. Тип купона определяется по тому,
    какое из значений заполнено.
    """
    text = _text(value)
    if text is None:
        return None, None
    floater = _FLOATER_RATE_RE.search(text)
    if floater is not None:
        spread = _decimal(floater.group(2))
        if spread is None:
            return None, None
        negative = floater.group(1) in ("-", "\u2212", "\u2013")
        return None, (-spread if negative else spread)
    match = _RATE_RE.search(text)
    if match is None:
        return None, None
    rate = _decimal(match.group(1))
    if rate is None or rate <= 0:
        return None, None
    return rate, None


@dataclass(frozen=True, slots=True)
class CfarfRecord:
    """Одна строка «Базы выпусков ЦФА» (выпуск из агрегатора)."""

    ordinal: str
    platform: str
    record_date: date | None
    issuer: str | None
    softcap: Decimal | None
    hardcap: Decimal | None
    rate_text: str | None
    rate: Decimal | None
    floater_spread: Decimal | None
    placement_start: date | None
    placement_end: date | None
    maturity: date | None
    cfa_type: str | None
    conditions: str | None
    decision_url: str | None
    state: str | None

    @property
    def ois_name(self) -> str:
        """Название ОИС в нашей БД."""
        return platform_ois_name(self.platform)

    @property
    def key(self) -> str:
        """Ключ дедупликации записей между страницами."""
        if self.ordinal:
            return self.ordinal
        return "|".join(
            part or ""
            for part in (
                self.platform,
                self.record_date.isoformat() if self.record_date else "",
                self.issuer or "",
                self.decision_url or "",
            )
        )


@dataclass(frozen=True, slots=True)
class CfarfPage:
    """Одна страница ответа ``/api/baza.php``."""

    records: tuple[CfarfRecord, ...]
    page: int
    pages: int
    total: int
    elements: int
    platforms: tuple[str, ...] = ()


def parse_row(row: Mapping[str, Any]) -> CfarfRecord | None:
    """Строка JSON `цфа.рф` → :class:`CfarfRecord` (``None`` — пустая строка)."""
    platform = _text(row.get("платформа ЦФА"))
    ordinal = _text(row.get("порядковый номер")) or ""
    raw_issuer = _text(row.get("Эмитент"))
    issuer = (clean_issuer_name(raw_issuer) or None) if raw_issuer is not None else None
    decision_url = _text(row.get("ссылка на решение"))
    if platform is None and issuer is None and decision_url is None and not ordinal:
        return None
    rate_text = _text(row.get("%"))
    rate, spread = parse_rate(rate_text)
    return CfarfRecord(
        ordinal=ordinal,
        platform=platform or "Неизвестная площадка",
        record_date=_parse_date(row.get("Дата")),
        issuer=issuer,
        softcap=_decimal(row.get("Softcap")),
        hardcap=_decimal(row.get("Hardcap")),
        rate_text=rate_text,
        rate=rate,
        floater_spread=spread,
        placement_start=_parse_date(row.get("дата начала размещения")),
        placement_end=_parse_date(row.get("дата завершения размещения")),
        maturity=_parse_date(row.get("дата погашения")),
        cfa_type=_text(row.get("тип ЦФА")),
        conditions=_text(row.get("доп условия")),
        decision_url=decision_url,
        state=_text(row.get("состояние")),
    )


def _flatten_items(items: Any) -> list[Mapping[str, Any]]:
    """Развернуть ``items`` ответа: одиночные ``row`` и сгруппированные ``rows``."""
    if not isinstance(items, list):
        return []
    rows: list[Mapping[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        single = item.get("row")
        if isinstance(single, Mapping):
            rows.append(single)
            continue
        grouped = item.get("rows")
        if isinstance(grouped, list):
            rows.extend(entry for entry in grouped if isinstance(entry, Mapping))
    return rows


def parse_baza_payload(payload: Any) -> CfarfPage:
    """Разобрать ответ ``/api/baza.php`` в страницу записей.

    :raises CfarfError: ответ не JSON-объект или в нём нет массива ``items``.
    """
    if not isinstance(payload, Mapping):
        msg = "цфа.рф: ответ /api/baza.php имеет неожиданный тип"
        raise CfarfError(msg)
    items = payload.get("items")
    if not isinstance(items, list):
        msg = "цфа.рф: в ответе /api/baza.php нет массива items"
        raise CfarfError(msg)
    records: list[CfarfRecord] = []
    seen: set[str] = set()
    for row in _flatten_items(items):
        record = parse_row(row)
        if record is None or record.key in seen:
            continue
        seen.add(record.key)
        records.append(record)
    raw_platforms = payload.get("площадки")
    platforms = (
        tuple(str(item) for item in raw_platforms) if isinstance(raw_platforms, list) else ()
    )
    return CfarfPage(
        records=tuple(records),
        page=_int(payload.get("страница"), default=1),
        pages=_int(payload.get("страниц"), default=1),
        total=_int(payload.get("найдено", payload.get("всего")), default=len(records)),
        elements=_int(payload.get("элементов"), default=len(records)),
        platforms=platforms,
    )


def _int(value: Any, *, default: int) -> int:
    """Целое поле ответа (``str``/``int``); мусор → ``default``."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return default


def normalize_url(value: str | None) -> str | None:
    """Нормализовать адрес документа для сверки ссылок (`http/https`, без query).

    Агрегатор и официальные коннекторы могут отдавать относительные или
    по-разному закодированные ссылки на один PDF, поэтому схема/хост и путь
    приводятся к нижнему регистру, query/fragment отбрасываются.
    """
    if value is None:
        return None
    text = " ".join(value.split())
    if not text:
        return None
    parts = urlsplit(text)
    if not parts.scheme or not parts.netloc:
        return unquote(text).rstrip("/").lower()
    path = unquote(parts.path).rstrip("/")
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{path}"


#: Более узкое окно, когда имя эмитента в нашей БД не заполнено.
DATE_MATCH_TIGHT_DAYS: Final = 3


def _strip_serial(name: str | None) -> str:
    if not name:
        return ""
    return _SERIAL_TAIL_RE.sub("", name).strip()


def _rates_equal(
    record: CfarfRecord,
    issue: ExistingIssue,
) -> bool:
    """Совпадают ли непустые ставка или спред флоатера."""
    if record.rate is not None and issue.coupon_rate is not None:
        return record.rate == issue.coupon_rate
    if record.floater_spread is not None and issue.floater_spread is not None:
        return record.floater_spread == issue.floater_spread
    return False


@dataclass(frozen=True, slots=True)
class ExistingIssue:
    """Минимальный срез выпуска нашей БД для сверки с `цфа.рф`."""

    issue_id: int
    ois_name: str
    external_id: str
    issuer_name: str | None
    placement_date: date | None
    maturity_date: date | None
    coupon_rate: Decimal | None = None
    floater_spread: Decimal | None = None


@dataclass(frozen=True, slots=True)
class ExistingDocumentLink:
    """Ссылка на документ решения из наших `raw_documents`."""

    ois_name: str
    external_id: str
    url: str


@dataclass(frozen=True, slots=True)
class PlatformStat:
    """Строка отчёта сверки по одной площадке."""

    platform: str
    ois_name: str
    cfarf_total: int
    matched: int
    missing: int
    db_total: int

    def as_line(self) -> str:
        """Строка таблицы для консоли."""
        return (
            f"{self.ois_name:<26} | цфа.рф: {self.cfarf_total:>5} | "
            f"у нас: {self.db_total:>5} | сверено: {self.matched:>5} | "
            f"нет в БД: {self.missing:>4}"
        )


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    """Итог сверки записей `цфа.рф` с нашей БД."""

    platforms: tuple[PlatformStat, ...]
    records_total: int
    matched_total: int
    missing_total: int
    missing_records: tuple[CfarfRecord, ...]

    def as_lines(self) -> list[str]:
        """Таблица полноты по каждой площадке + итог."""
        lines = [
            f"{'ОИС':<26} | {'записей':>9} | {'в БД':>9} | {'сверено':>9} | {'пробелы':>10}",
            "-" * 80,
        ]
        lines.extend(stat.as_line() for stat in self.platforms)
        lines.append("-" * 80)
        lines.append(
            f"итого записей цфа.рф: {self.records_total}, сверено: {self.matched_total}, "
            f"нет в БД: {self.missing_total}"
        )
        return lines


def reconcile_records(
    records: Sequence[CfarfRecord],
    issues: Sequence[ExistingIssue],
    links: Sequence[ExistingDocumentLink] = (),
) -> ReconcileReport:
    """Сверить записи `цфа.рф` с нашими выпусками и вернуть отчёт.

    Приоритет сопоставления:
    1. нормализованная ссылка на решение (самый надёжный признак);
    2. дата размещения/публикации + совпадение наименования эмитента;
    3. дата + дата погашения (если наименование эмитента не заполнено);
    4. погашение + наименование эмитента (когда даты размещения расходятся).
    """
    by_link: dict[tuple[str, str], str] = {}
    for link in links:
        normalized = normalize_url(link.url)
        if normalized:
            by_link[(link.ois_name, normalized)] = link.external_id
    by_date: dict[tuple[str, date], list[ExistingIssue]] = defaultdict(list)
    by_maturity: dict[tuple[str, date], list[ExistingIssue]] = defaultdict(list)
    by_ois: dict[str, list[ExistingIssue]] = defaultdict(list)
    for issue in issues:
        by_ois[issue.ois_name].append(issue)
        if issue.placement_date is not None:
            by_date[(issue.ois_name, issue.placement_date)].append(issue)
        if issue.maturity_date is not None:
            by_maturity[(issue.ois_name, issue.maturity_date)].append(issue)

    def names_match(left: str | None, right: str | None) -> bool:
        if not left or not right:
            return False
        return company_names_match(_strip_serial(left), _strip_serial(right))

    def find_match(record: CfarfRecord) -> str | None:
        ois_name = record.ois_name
        normalized = normalize_url(record.decision_url)
        if normalized and (ois_name, normalized) in by_link:
            return by_link[(ois_name, normalized)]
        dates = {d for d in (record.placement_start, record.record_date) if d is not None}
        candidates: list[ExistingIssue] = []
        for day in dates:
            candidates.extend(by_date.get((ois_name, day), []))
        for issue in candidates:
            if names_match(record.issuer, issue.issuer_name):
                return issue.external_id
        if record.maturity is not None:
            for issue in candidates:
                if issue.maturity_date == record.maturity:
                    return issue.external_id
            for issue in by_maturity.get((ois_name, record.maturity), []):
                if names_match(record.issuer, issue.issuer_name):
                    return issue.external_id
            if record.issuer:
                for issue in by_ois.get(ois_name, []):
                    if issue.maturity_date == record.maturity and names_match(
                        record.issuer, issue.issuer_name
                    ):
                        return issue.external_id
        if not dates:
            return None
        window: list[tuple[int, ExistingIssue]] = []
        for issue in by_ois.get(ois_name, []):
            if issue.placement_date is None:
                continue
            delta = min(abs((issue.placement_date - day).days) for day in dates)
            if delta <= DATE_MATCH_WINDOW_DAYS:
                window.append((delta, issue))
        for _delta, issue in window:
            if names_match(record.issuer, issue.issuer_name):
                return issue.external_id
        # Расширенное окно до 7 дней при точном совпадении ставки/спреда
        # (не пересоздаёт удалённые строгие дубли СПБ Биржи / Атомайза / ЦФА Хаб).
        if record.rate is not None or record.floater_spread is not None:
            for issue in by_ois.get(ois_name, []):
                if issue.placement_date is None or not names_match(
                    record.issuer, issue.issuer_name
                ):
                    continue
                delta = min(abs((issue.placement_date - day).days) for day in dates)
                if delta <= DATE_MATCH_RATE_WINDOW_DAYS and _rates_equal(record, issue):
                    return issue.external_id
        tight = [issue for delta, issue in window if delta <= DATE_MATCH_TIGHT_DAYS]
        if len(tight) == 1:
            candidate = tight[0]
            if not record.issuer or not candidate.issuer_name:
                return candidate.external_id
        return None

    grouped: dict[str, list[CfarfRecord]] = defaultdict(list)
    for record in records:
        grouped[record.ois_name].append(record)

    stats: list[PlatformStat] = []
    missing_records: list[CfarfRecord] = []
    matched_total = 0
    for ois_name in sorted(grouped):
        items = grouped[ois_name]
        matched = 0
        for record in items:
            if find_match(record) is not None:
                matched += 1
            else:
                missing_records.append(record)
        matched_total += matched
        stats.append(
            PlatformStat(
                platform=items[0].platform,
                ois_name=ois_name,
                cfarf_total=len(items),
                matched=matched,
                missing=len(items) - matched,
                db_total=len(by_ois.get(ois_name, [])),
            )
        )
    return ReconcileReport(
        platforms=tuple(stats),
        records_total=len(records),
        matched_total=matched_total,
        missing_total=len(missing_records),
        missing_records=tuple(missing_records),
    )


def cfarf_external_id(record: CfarfRecord) -> str:
    """Стабильный ``external_id`` выпуска из записи `цфа.рф` (``CFARF-<номер>``)."""
    if record.ordinal:
        return f"CFARF-{record.ordinal}"[:128]
    digest = hashlib.sha256(record.key.encode("utf-8")).hexdigest()[:10].upper()
    return f"CFARF-{digest}"


def raw_issue_from_record(record: CfarfRecord) -> RawOisIssue:
    """Запись `цфа.рф` → сырой выпуск для добора в нашу БД.

    Код выпуска — ``CFARF-<порядковый номер>``: тикера в базе агрегатора нет,
    а порядковый номер стабилен между прогонами. Числа не выдумываются:
    ``Hardcap``/``Softcap`` остаются в ``payload`` (в каком они измерении,
    агрегатор не уточняет), номинал/объём не подставляются.
    """
    code = cfarf_external_id(record)
    coupon_type: CouponType | None = None
    if record.floater_spread is not None:
        coupon_type = CouponType.FLOATER
    elif record.rate is not None:
        coupon_type = CouponType.FIXED
    day = record.placement_start or record.record_date
    title_base = record.issuer or record.cfa_type or "Выпуск ЦФА"
    title = f"{title_base} — {day.isoformat() if day else record.platform}"[:512]
    return RawOisIssue(
        ois_name=record.ois_name,
        external_id=code[:128],
        title=title,
        source_url=CFARF_BAZA_PAGE,
        pdf_url=record.decision_url,
        issuer_name=record.issuer,
        coupon_type=coupon_type,
        coupon_rate=record.rate,
        floater_spread=record.floater_spread,
        placement_date=record.placement_start or record.record_date,
        maturity_date=record.maturity,
        payload={
            "cfarf_ordinal": record.ordinal,
            "cfarf_platform": record.platform,
            "cfarf_date": record.record_date.isoformat() if record.record_date else None,
            "cfarf_placement_start": (
                record.placement_start.isoformat() if record.placement_start else None
            ),
            "cfarf_placement_end": (
                record.placement_end.isoformat() if record.placement_end else None
            ),
            "cfarf_maturity": record.maturity.isoformat() if record.maturity else None,
            "cfarf_softcap": str(record.softcap) if record.softcap is not None else None,
            "cfarf_hardcap": str(record.hardcap) if record.hardcap is not None else None,
            "cfarf_rate": record.rate_text,
            "cfarf_type": record.cfa_type,
            "cfarf_state": record.state,
            "cfarf_decision_url": record.decision_url,
        },
    )


@dataclass(frozen=True, slots=True)
class CfarfSnapshot:
    """Снимок «Базы выпусков ЦФА» за один прогон."""

    records: tuple[CfarfRecord, ...]
    total: int
    pages: int
    platforms: tuple[str, ...]

    def as_lines(self) -> list[str]:
        """Пара строк отчёта для консоли."""
        return [
            f"цфа.рф: страниц {self.pages}, записей получено {len(self.records)}, "
            f"всего на площадке {self.total}, площадок {len(self.platforms)}"
        ]


class CfarfClient:
    """Постраничная загрузка «Базы выпусков ЦФА» через проектный `MarketHttpClient`."""

    def __init__(
        self,
        client: MarketHttpClient,
        *,
        per_page: int = DEFAULT_PER_PAGE,
        pause_seconds: float = DEFAULT_PAUSE_SECONDS,
    ) -> None:
        self._client = client
        self._per_page = max(1, min(per_page, DEFAULT_PER_PAGE))
        self._pause_seconds = max(0.0, pause_seconds)

    async def _fetch_page(self, page: int) -> CfarfPage:
        """Загрузить и разобрать одну страницу `/api/baza.php`."""
        params = {
            "q": "",
            "platform": "",
            "year": "",
            "sort": "date",
            "dir": "desc",
            "page": str(page),
            "per": str(self._per_page),
        }
        if page == 1:
            params["filters"] = "1"
        try:
            text = await self._client.get_text(CFARF_API_URL, params=params)
        except MarketHttpError as exc:
            detail = str(exc)
            if "403" in detail:
                msg = (
                    "цфа.рф вернул 403: запрос должен идти через MarketHttpClient "
                    "с проектным User-Agent (дефолтный UA блокируется WAF)"
                )
                raise CfarfError(msg) from exc
            msg = f"цфа.рф: не удалось получить данные: {detail}"
            raise CfarfError(msg) from exc
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            msg = f"цфа.рф: ответ /api/baza.php не является JSON ({exc})"
            raise CfarfError(msg) from exc
        return parse_baza_payload(payload)

    async def fetch_all(self) -> CfarfSnapshot:
        """Скачать все страницы базы и вернуть дедуплицированный снимок."""
        first = await self._fetch_page(1)
        records: list[CfarfRecord] = list(first.records)
        pages = min(max(1, first.pages), MAX_PAGES)
        platforms = list(first.platforms)
        for page in range(2, pages + 1):
            await asyncio.sleep(self._pause_seconds)
            page_data = await self._fetch_page(page)
            if not page_data.records:
                break
            records.extend(page_data.records)
            if not platforms and page_data.platforms:
                platforms = list(page_data.platforms)
        deduped: dict[str, CfarfRecord] = {}
        for record in records:
            deduped.setdefault(record.key, record)
        unique = tuple(deduped.values())
        return CfarfSnapshot(
            records=unique,
            total=first.total or len(unique),
            pages=pages,
            platforms=tuple(platforms),
        )


__all__ = [
    "CFARF_API_URL",
    "CFARF_BAZA_PAGE",
    "DEFAULT_PAUSE_SECONDS",
    "DEFAULT_PER_PAGE",
    "MAX_PAGES",
    "PLATFORM_TO_OIS",
    "CfarfClient",
    "CfarfError",
    "CfarfPage",
    "CfarfRecord",
    "CfarfSnapshot",
    "ExistingDocumentLink",
    "ExistingIssue",
    "PlatformStat",
    "ReconcileReport",
    "cfarf_external_id",
    "normalize_url",
    "parse_baza_payload",
    "parse_rate",
    "parse_row",
    "platform_ois_name",
    "raw_issue_from_record",
    "reconcile_records",
]
