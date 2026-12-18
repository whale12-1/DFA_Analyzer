"""Живой коннектор ОИС «Атомайз» (`atomyze.ru/oper-docs/releases/`, этап 3А-4).

Страница реестра «Выпуски ЦФА» собирается JS, но данные приходят из **открытого
JSON-эндпоинта** BFF-платформы. Сценарий А: Playwright не нужен — эндпоинт
отвечает ``200`` обычному `httpx` в `MarketHttpClient` (проверено и браузером,
и напрямую)::

    GET https://gw.atomyze.ru/bff-platform/v1/emissions/public
        ?status=…&dfaType=DFA1&pageIndex=0&pageSize=15&sortBy=issuedAt&sortOrder=DESC

Особенности источника, которые учитывает коннектор:

* параметр ``status`` **повторяется 20 раз** — без списка статусов API отвечает
  ``HTTP 400``; ``pageSize`` принимает до 100, ``page.total`` — число страниц;
* элемент каталога: ``company.name.{full,short}`` (эмитент), ``ticker`` (тикер
  ЦФА, он же ``external_id``), ``documents[].document`` и ``issuedAt``
  (ISO-время в UTC → дата выпуска по Москве);
* ссылка на документ **подписана**: ``/files/<uuid>/stream?h=<токен>&…``.
  Без query-строки эндпоинт отвечает ``HTTP 422``, поэтому скачивается
  подписанная ссылка, а в Raw попадает стабильный адрес ``…/stream`` без токена
  (:meth:`AtomyzeConnector.document_source_url`) — иначе каждая синхронизация
  записывала бы «новый» адрес документа;
* по ``/stream`` приходит **zip** (``application/zip``, сигнатура ``PK\\x03\\x04``)
  с PDF решения и отсоединённой подписью ``.sig``: PDF распаковывается
  `ingestion.archive`, имя файла берётся из архива;
* каталог не сообщает номинал, ставку, дату погашения, календарь выплат и ИНН —
  выпуски сохраняются ``needs_extraction`` с привязанным `document_raw_id`,
  числа извлекает `./scripts/dev.ps1 extract-pdfs`. ИНН/ставка не выдумываются.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, ClassVar, Final
from urllib.parse import urlencode, urlsplit, urlunsplit

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import ensure_utc, to_moscow
from ingestion.html import normalize_whitespace
from ingestion.http import MarketHttpError
from ingestion.ois.base import (
    DocumentRef,
    OisCatalog,
    OisParseError,
    RawOisIssue,
    as_dict,
)
from ingestion.ois.documents import ArchiveDocumentConnector

logger = structlog.get_logger(__name__)

#: Публичный реестр выпусков (страница раскрытия на сайте площадки).
ATOMYZE_SITE: Final = "https://atomyze.ru/oper-docs/releases/"
#: JSON-эндпоинт BFF-платформы, из которого страница берёт таблицу выпусков.
ATOMYZE_API: Final = "https://gw.atomyze.ru/bff-platform/v1/emissions/public"

#: Тип документа «Решение о выпуске» в каталоге Атомайза.
UNITED_EMISSION_DOCUMENT: Final = "UNITED_EMISSION_DOCUMENT"
#: Статусы эмиссий, которые публикует страница реестра (обязательный фильтр API).
EMISSION_STATUSES: Final[tuple[str, ...]] = (
    "EMISSION_PAUSE",
    "EMISSION_APP_ACCEPTED",
    "INVESTMENT_STARTED",
    "TOKEN_DISTRIBUTED",
    "TRADING_STARTED",
    "EMISSION_WAITING_TOKEN_PRICE",
    "EMISSION_ENTERED_TOKEN_PRICE",
    "EMISSION_TOKENS_DISTRIBUTING",
    "EMISSION_REDEMPTION_PRICE_SET",
    "EMISSION_REDEMPTION_STARTED",
    "INVESTMENT_PAUSED",
    "INVESTMENT_CHECK_APPLICATIONS",
    "INVESTMENT_ENDED",
    "EMISSION_EXPECT_ISSUER_APPROVE",
    "EMISSION_ISSUER_APPROVED",
    "EMISSION_SUCCEED",
    "EMISSION_REDEMPTION_PROCESSING",
    "EMISSION_REDEMPTION_STARTING",
    "DEFAULT",
    "TECHNICAL_DEFAULT",
)
#: Тип ЦФА в фильтре каталога (долговые активы).
DFA_TYPE: Final = "DFA1"
#: Сортировка «сначала свежие» — так страница выводит реестр.
SORT_BY: Final = "issuedAt"
SORT_ORDER: Final = "DESC"
#: Размер страницы при прогоне «без лимита» (API принимает до 100).
MAX_PAGE_SIZE: Final = 100
#: Защита от бесконечной пагинации, если площадка перестанет отдавать `page.total`.
MAX_PAGES: Final = 40

_MIN_TIMESTAMP: Final = datetime.min.replace(tzinfo=UTC)


def catalog_url(*, page_index: int, page_size: int, dfa_type: str | None = None) -> str:
    """Адрес страницы каталога: обязательные статусы + сортировка «сначала свежие».

    По умолчанию ``dfaType`` **не** передаётся: API Атомайза возвращает все типы
    ЦФА (466+ вместо 402 только по ``DFA1``), включая гибридные и товарные выпуски.
    """
    params: list[tuple[str, str]] = [("status", status) for status in EMISSION_STATUSES]
    if dfa_type:
        params.append(("dfaType", dfa_type))
    params.extend(
        (
            ("pageIndex", str(max(0, page_index))),
            ("pageSize", str(max(1, page_size))),
            ("sortBy", SORT_BY),
            ("sortOrder", SORT_ORDER),
        )
    )
    return f"{ATOMYZE_API}?{urlencode(params)}"


def stable_document_url(link: str) -> str:
    """Адрес документа без одноразового токена подписи (хост и путь).

    Подпись (`h`, `docType`, `ukeps`) меняется от запроса к запросу, поэтому в
    Raw сохраняется стабильная часть ``…/files/<uuid>/stream``: по ней видно
    происхождение файла, и её можно сравнивать между прогонами.
    """
    parts = urlsplit(link)
    return urlunsplit(parts._replace(query="", fragment=""))


def parse_issued_at(value: Any) -> datetime | None:
    """Разобрать ``issuedAt`` (ISO-8601, обычно UTC) в aware-``datetime``."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return ensure_utc(parsed)


def page_count(payload: Any) -> int:
    """Сколько страниц обещает каталог (``0`` — площадка не сообщила)."""
    page = as_dict(as_dict(payload).get("page"))
    value = page.get("total")
    return value if isinstance(value, int) and value > 0 else 0


def page_items_total(payload: Any) -> int:
    """Сколько выпусков всего в каталоге (``0`` — площадка не сообщила)."""
    value = as_dict(payload).get("total")
    return value if isinstance(value, int) and value > 0 else 0


def page_size_for(limit: int) -> int:
    """Размер запрашиваемой страницы: ``limit`` свежих выпусков или все (100)."""
    if limit <= 0:
        return MAX_PAGE_SIZE
    return max(1, min(limit, MAX_PAGE_SIZE))


def select_document(documents: Any) -> dict[str, Any] | None:
    """Выбрать «Решение о выпуске» из документов эмиссии.

    Приоритет — тип ``UNITED_EMISSION_DOCUMENT``; если площадка заведёт другие
    типы, берётся первый документ со ссылкой (без ссылки скачивать нечего).
    """
    if not isinstance(documents, list):
        return None
    entries = [entry for entry in documents if isinstance(entry, dict)]
    for entry in entries:
        if entry.get("type") == UNITED_EMISSION_DOCUMENT and _document_link(entry):
            return entry
    for entry in entries:
        if _document_link(entry):
            return entry
    return None


def _document_link(entry: dict[str, Any]) -> str | None:
    """Подписанная ссылка на файл документа из элемента ``documents[]``."""
    link = normalize_whitespace(str(as_dict(entry.get("document")).get("link") or ""))
    return link or None


def _title(ticker: str, file_name: str | None) -> str:
    """Название выпуска: имя файла решения, при необходимости с тикером."""
    base = normalize_whitespace(file_name or "") or "Решение о выпуске цифровых финансовых активов"
    if ticker and ticker not in base:
        base = f"{base} ({ticker})"
    return base[:512]


@dataclass(frozen=True, slots=True)
class AtomyzeEmission:
    """Выпуск ЦФА из каталога Атомайза (в том виде, в котором его отдал API)."""

    #: Тикер ЦФА — он же `external_id` (`NDM_TBNK-PP-FIXPRCNT-12.26-55`).
    ticker: str
    #: Наименование эмитента из поля `company.name`.
    issuer_name: str | None
    company_full_name: str | None
    title: str
    #: Подписанная ссылка на файл решения (нужна для скачивания).
    pdf_url: str | None
    document_id: str | None
    document_type: str | None
    file_name: str | None
    document_size_bytes: int | None
    document_hash: str | None
    #: Момент выпуска (``issuedAt``) как его отдал источник — в UTC.
    issued_at: datetime | None

    @property
    def placement_date(self) -> date | None:
        """Дата выпуска по Москве (``issuedAt`` приходит в UTC)."""
        return to_moscow(self.issued_at).date() if self.issued_at is not None else None

    @property
    def stable_url(self) -> str | None:
        """Адрес документа без одноразового токена подписи."""
        return stable_document_url(self.pdf_url) if self.pdf_url else None

    def as_payload(self) -> dict[str, Any]:
        """Компактное описание выпуска для `raw_documents.raw_payload` и логов."""
        return {
            "ticker": self.ticker,
            "issuer_name": self.issuer_name,
            "company_full_name": self.company_full_name,
            "document_id": self.document_id,
            "document_type": self.document_type,
            "document_file_name": self.file_name,
            "document_size_bytes": self.document_size_bytes,
            "document_hash": self.document_hash,
            "document_url": self.stable_url,
            "issued_at": self.issued_at.isoformat() if self.issued_at is not None else None,
        }

    def to_raw_issue(self, ois_name: str) -> RawOisIssue:
        """DTO сырого выпуска: только то, что сообщил источник (без ИНН и ставки)."""
        return RawOisIssue(
            ois_name=ois_name,
            external_id=self.ticker[:128],
            title=self.title,
            source_url=ATOMYZE_SITE,
            pdf_url=self.pdf_url,
            issuer_name=self.issuer_name,
            # Других дат и параметров выпуска каталог не публикует.
            placement_date=self.placement_date,
            payload=self.as_payload(),
        )


def _parse_item(item: dict[str, Any]) -> AtomyzeEmission | None:
    """Один элемент каталога → описание выпуска (``None`` — нет тикера)."""
    ticker = normalize_whitespace(str(item.get("ticker") or ""))
    if not ticker:
        return None
    names = as_dict(as_dict(item.get("company")).get("name"))
    full_name = normalize_whitespace(str(names.get("full") or "")) or None
    issuer_name = normalize_whitespace(str(names.get("short") or "")) or full_name

    entry = select_document(item.get("documents"))
    document = as_dict(entry.get("document")) if entry is not None else {}
    file_name = normalize_whitespace(str(document.get("fileName") or "")) or None
    size = document.get("size")
    document_type = entry.get("type") if entry is not None else None

    return AtomyzeEmission(
        ticker=ticker,
        issuer_name=issuer_name,
        company_full_name=full_name,
        title=_title(ticker, file_name),
        pdf_url=_document_link(entry) if entry is not None else None,
        document_id=str(document.get("id") or "") or None,
        document_type=str(document_type) if document_type else None,
        file_name=file_name,
        document_size_bytes=size if isinstance(size, int) else None,
        document_hash=str(document.get("hash") or "") or None,
        issued_at=parse_issued_at(item.get("issuedAt")),
    )


def parse_emissions(payload: Any) -> tuple[AtomyzeEmission, ...]:
    """Разобрать страницу каталога в выпуски (порядок — «сначала свежие»).

    :raises OisParseError: ответ не похож на каталог ``/emissions/public``.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("list"), list):
        msg = "atomyze: ожидался JSON-объект с массивом list в /emissions/public"
        raise OisParseError(msg)

    emissions: list[AtomyzeEmission] = []
    for item in payload["list"]:
        if not isinstance(item, dict):
            continue
        emission = _parse_item(item)
        if emission is not None:
            emissions.append(emission)
    # «Сначала свежие»; внутри одной даты — по тикеру (стабильный порядок).
    emissions.sort(key=lambda emission: emission.ticker)
    emissions.sort(key=lambda emission: emission.issued_at or _MIN_TIMESTAMP, reverse=True)
    return tuple(emissions)


class AtomyzeConnector(ArchiveDocumentConnector):
    """Реестр выпусков ОИС «Атомайз» (`gw.atomyze.ru/bff-platform`)."""

    ois_name: ClassVar[str] = "Атомайз"
    source: ClassVar[str] = "ois_atomyze"
    slug: ClassVar[str] = "atomyze"
    request_pause_seconds: ClassVar[float] = 0.2

    def parse_catalog(self, payload: Any) -> tuple[RawOisIssue, ...]:
        """Разобрать страницу каталога в сырые выпуски (сначала свежие)."""
        return tuple(emission.to_raw_issue(self.ois_name) for emission in parse_emissions(payload))

    def catalog_payload(
        self,
        *,
        issues: tuple[AtomyzeEmission, ...],
        total_items: int,
        pages_fetched: int,
    ) -> dict[str, Any]:
        """Компактный снимок каталога для `raw_documents.raw_payload`.

        Содержимое детерминировано (без токенов подписи и времени запроса),
        поэтому повторный прогон в тот же день не создаёт новую строку Raw.
        """
        return {
            "content_kind": "json",
            "issues_total": total_items,
            "pages_fetched": pages_fetched,
            "issues": [emission.as_payload() for emission in issues],
        }

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать каталог постранично и отобрать ``limit`` свежих выпусков.

        ``limit <= 0`` — все выпуски (страницы по 100 записей); ``limit > 0`` —
        столько страниц, сколько нужно, чтобы набрать ``limit`` выпусков.
        """
        page_size = page_size_for(limit)
        collected: list[AtomyzeEmission] = []
        seen: set[str] = set()
        total_items = 0
        total_pages = 0
        page_index = 0

        while True:
            url = catalog_url(page_index=page_index, page_size=page_size)
            payload = await self._get_json(url)
            total_pages = page_count(payload)
            total_items = page_items_total(payload) or total_items
            page_emissions = parse_emissions(payload)
            for emission in page_emissions:
                # Один тикер = один выпуск: страницы могут пересекаться, если
                # между запросами появился новый выпуск.
                if emission.ticker in seen:
                    continue
                seen.add(emission.ticker)
                collected.append(emission)
            page_index += 1

            if not page_emissions:
                break
            if limit > 0 and len(collected) >= limit:
                break
            if page_index >= MAX_PAGES:
                logger.warning("ois_atomyze_page_limit_reached", ois=self.slug, pages=page_index)
                break
            if total_pages > 0 and page_index >= total_pages:
                break
            await self._sleep_between_requests()

        selected = tuple(collected[:limit]) if limit > 0 else tuple(collected)
        logger.info(
            "ois_atomyze_catalog_fetched",
            ois=self.slug,
            issues_total=total_items,
            pages_fetched=page_index,
            selected=len(selected),
        )
        return OisCatalog(
            source_url=ATOMYZE_API,
            payload=self.catalog_payload(
                issues=tuple(collected),
                total_items=total_items,
                pages_fetched=page_index,
            ),
            issues=tuple(emission.to_raw_issue(self.ois_name) for emission in selected),
        )

    def document_source_url(self, issue: RawOisIssue) -> str:
        """Стабильный адрес документа без одноразового токена подписи."""
        return stable_document_url(issue.pdf_url or "")

    async def fetch_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
    ) -> DocumentRef | None:
        """Скачать решение о выпуске, не роняя шаг из-за просроченной ссылки.

        Подпись в ссылке живёт ограниченное время. Если PDF уже в Raw, он
        переиспользуется (идемпотентность по `(source, external_id)`), поэтому
        протухшая ссылка важна только для нового выпуска: тогда она логируется,
        а выпуск остаётся ``needs_extraction`` без документа.
        """
        try:
            return await super().fetch_document(session, storage, issue=issue)
        except MarketHttpError as exc:
            logger.warning(
                "ois_document_link_rejected",
                ois=self.slug,
                external_id=issue.external_id,
                url=self.document_source_url(issue),
                error=type(exc).__name__,
                detail=str(exc)[:300],
            )
            return None
