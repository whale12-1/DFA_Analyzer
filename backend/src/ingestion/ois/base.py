"""Базовый контракт живых коннекторов ОИС (этап 2Б).

Коннектор отвечает только за **сбор и сохранение сырых данных**:

1. забирает публичный каталог выпусков и сохраняет снимок в ``raw_documents``;
2. превращает элементы каталога в :class:`RawOisIssue` (структурированные поля
   ровно в том виде, в котором их отдал источник — без домыслов);
3. скачивает PDF «Решения о выпуске» в ``FileStorage`` и регистрирует его в
   ``raw_documents`` (идемпотентно, по SHA-256).

Нормализация в аналитические таблицы — отдельный шаг
(`ingestion.ois.normalizer`), чтобы её можно было перезапустить без сети.
"""

from __future__ import annotations

import abc
import asyncio
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar, Final
from urllib.parse import unquote, urlsplit

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import now_utc
from domain.types import CouponType, DocumentUnavailableReason
from ingestion.http import MarketHttpClient
from ingestion.raw import (
    PDF_CONTENT_TYPE,
    find_raw_document,
    pdf_payload,
    store_raw_binary_document,
    validate_pdf_document,
)

logger = structlog.get_logger(__name__)


class OisParseError(ValueError):
    """Ответ ОИС не соответствует ожидаемой схеме."""


#: Дата в российском формате `ДД.ММ.ГГГГ` (встречается в подписях документов).
_RU_DATE_RE: Final = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")


def parse_ru_date(text: str | None) -> date | None:
    """Вытащить первую дату `ДД.ММ.ГГГГ` из текста (``None`` — даты нет).

    Каталоги ОИС не публикуют дату размещения, но подпись документа содержит
    дату решения («Решение о выпуске от 21.08.2025 …»). Это единственная опорная
    дата: она сохраняется как ``placement_date`` и не выдумывается заново.
    """
    if not text:
        return None
    match = _RU_DATE_RE.search(text)
    if match is None:
        return None
    day, month, year = (int(group) for group in match.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def document_file_name(url: str, *, fallback: str) -> str:
    """Имя файла документа из адреса (кириллица в URL раскодируется).

    Площадки кодируют кириллицу в пути (`%D0%A0…`), поэтому имя приводится
    к читаемому виду; если в адресе имени нет — ``<fallback>.pdf``.
    """
    path = unquote(urlsplit(url).path)
    name = path.rsplit("/", 1)[-1].strip()
    return name or f"{fallback}.pdf"


def as_dict(value: Any) -> dict[str, Any]:
    """Привести значение источника к словарю (``{}`` для всего остального)."""
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True, slots=True)
class RawOisIssue:
    """Выпуск ЦФА в том виде, в котором его отдал каталог ОИС.

    ``None`` означает «источник не сообщил» — нормализатор не имеет права
    подставлять сюда придуманные значения (номинал, ставку, даты, ИНН).
    """

    ois_name: str
    external_id: str
    title: str
    source_url: str | None = None
    pdf_url: str | None = None
    issuer_name: str | None = None
    issuer_inn: str | None = None
    coupon_type: CouponType | None = None
    nominal: Decimal | None = None
    issue_volume: Decimal | None = None
    placement_price_percent: Decimal | None = None
    coupon_rate: Decimal | None = None
    floater_spread: Decimal | None = None
    placement_date: date | None = None
    maturity_date: date | None = None
    #: Момент окончания сбора заявок из каталога ОИС (UTC), если площадка его
    #: публикует (Сбер — ``subscriptionEndDate``, Токеон — ``dfa_listing_end_date``).
    subscription_end_date: datetime | None = None
    payment_dates: tuple[date, ...] = ()
    is_qualified_only: bool = False
    has_call_option: bool = False
    status: str | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OisCatalog:
    """Снимок каталога: адрес, тело ответа как есть и отобранные выпуски.

    ``payload`` — компактное описание каталога для ``raw_documents.raw_payload``
    (JSONB). ``raw_bytes`` — снимок ответа **как есть** (например, HTML-страница
    раскрытия на 2.9 МБ): такой ответ сохраняется в ``FileStorage`` файлом, а не
    раздувает JSONB. Для JSON-каталогов ``raw_bytes`` остаётся ``None``.
    """

    source_url: str
    payload: Any
    issues: tuple[RawOisIssue, ...]
    #: Тело ответа для хранения файлом (`None` — сохраняется только `payload`).
    raw_bytes: bytes | None = None
    #: `Content-Type` снимка (`text/html` для HTML-каталогов).
    raw_content_type: str = "application/json"


@dataclass(frozen=True, slots=True)
class DocumentRef:
    """Ссылка на сохранённый в Raw документ выпуска."""

    raw_document_id: int
    sha256: str
    #: ``True`` — файл уже был в хранилище и повторно не скачивался.
    reused: bool


class BaseOisConnector(abc.ABC):
    """Общий интерфейс коннекторов ОИС."""

    #: Человекочитаемое имя ОИС (попадает в ``dfa_issues.ois_name``).
    ois_name: ClassVar[str]
    #: Идентификатор источника в ``raw_documents.source`` и ``sync_runs.source``.
    source: ClassVar[str]
    #: Короткий машинный слаг (используется в логах и CLI).
    slug: ClassVar[str]
    #: Вежливая пауза между запросами к публичному API ОИС, секунды.
    request_pause_seconds: ClassVar[float] = 0.2
    #: Коннектор понимает отсечку по дате `--since` (иначе параметр не передаётся).
    supports_since: ClassVar[bool] = False
    #: Коннектор понимает `--include-closed` (добор погашенных/закрытых выпусков).
    supports_include_closed: ClassVar[bool] = False

    def __init__(
        self,
        *,
        client: MarketHttpClient,
        request_pause_seconds: float | None = None,
        since: date | None = None,
    ) -> None:
        self._client = client
        self._pause_seconds = (
            self.request_pause_seconds if request_pause_seconds is None else request_pause_seconds
        )
        #: Нижняя граница отсечки ``--since`` (``None`` — без ограничения).
        self._since = since
        #: Терминальная причина недоступности документа в последнем ``fetch_document``.
        self.last_unavailable_reason: DocumentUnavailableReason | None = None

    @abc.abstractmethod
    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать каталог и вернуть не более ``limit`` выпусков (``0`` — без лимита)."""

    async def fetch_document_index(self) -> tuple[RawOisIssue, ...]:
        """Весь каталог с адресами документов, но **без** скачивания архивов.

        Используется возобновляемой докачкой PDF (`scripts.backfill_pdfs`):
        коннектору с защитным лимитом документов (Газпромбанк) нужны ссылки на
        все выпуски сразу, а не только на первые ``limit``.
        """
        catalog = await self.fetch_catalog(limit=0)
        return catalog.issues

    async def _get_json(self, url: str, *, params: Mapping[str, str] | None = None) -> Any:
        """GET + разбор JSON с понятной ошибкой схемы."""
        body = await self._client.get_text(url, params=dict(params) if params else None)
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            msg = f"{self.slug}: ответ {url} не является JSON ({exc})"
            raise OisParseError(msg) from exc

    async def _sleep_between_requests(self) -> None:
        """Выдержать паузу перед следующим запросом к площадке."""
        await asyncio.sleep(max(0.0, self._pause_seconds))

    async def fetch_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
    ) -> DocumentRef | None:
        """Скачать и зарегистрировать PDF «Решения о выпуске» (идемпотентно).

        Повторный запуск не скачивает файл заново: если для выпуска уже есть
        сохранённый PDF в хранилище, возвращается ссылка на существующую строку
        ``raw_documents``.
        """
        self.last_unavailable_reason = None
        if not issue.pdf_url:
            self.last_unavailable_reason = DocumentUnavailableReason.EMPTY_URL
            return None

        existing = await self._reuse_document(session, storage, issue=issue)
        if existing is not None:
            return existing

        data, file_name, extra_payload = await self._load_document_payload(issue)
        return await self._store_pdf_document(
            session,
            storage,
            issue=issue,
            data=data,
            file_name=file_name,
            extra_payload=extra_payload,
        )

    async def _reuse_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
    ) -> DocumentRef | None:
        """Найти уже сохранённый PDF выпуска (``None`` — нужно скачивать)."""
        existing = await find_raw_document(
            session,
            source=self.source,
            external_id=issue.external_id,
            content_type=PDF_CONTENT_TYPE,
        )
        if existing is None or not await storage.exists(existing.storage_path):
            return None
        logger.debug(
            "ois_document_reused",
            ois=self.slug,
            external_id=issue.external_id,
            sha256=existing.sha256[:12],
        )
        return DocumentRef(existing.id, existing.sha256, reused=True)

    def document_source_url(self, issue: RawOisIssue) -> str:
        """Адрес документа для `raw_payload` (по умолчанию — `pdf_url` как есть).

        Площадки с подписанными ссылками (Атомайз) отдают одноразовый токен в
        query-строке: в Raw должен попадать стабильный адрес без него, иначе
        каждый прогон записывал бы «новый» адрес одного и того же документа.
        """
        return issue.pdf_url or ""

    async def _load_document_payload(self, issue: RawOisIssue) -> tuple[bytes, str, dict[str, Any]]:
        """Получить документ выпуска: ``(байты PDF, имя файла, доп. поля Raw)``.

        Базовая реализация скачивает файл по адресу ``issue.pdf_url``. Коннекторы,
        у которых решение публикуется архивом, переопределяют метод и распаковывают
        PDF (см. :class:`ingestion.ois.documents.ArchiveDocumentConnector`).
        """
        url = issue.pdf_url
        if not url:  # pragma: no cover - вызывается после проверки в fetch_document
            msg = f"{self.slug}: у выпуска {issue.external_id} нет адреса документа"
            raise OisParseError(msg)
        data = await self._client.get_bytes(url)
        return data, document_file_name(url, fallback=issue.external_id), {}

    async def _store_pdf_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
        data: bytes,
        file_name: str,
        extra_payload: Mapping[str, Any],
    ) -> DocumentRef:
        """Проверить сигнатуру PDF и сохранить документ в Raw (идемпотентно)."""
        digest = validate_pdf_document(data)
        payload = pdf_payload(
            source_url=self.document_source_url(issue),
            file_name=file_name,
            sha256=digest,
            size_bytes=len(data),
        )
        payload.update(extra_payload)
        document = await store_raw_binary_document(
            session,
            storage,
            source=self.source,
            external_id=issue.external_id,
            content_type=PDF_CONTENT_TYPE,
            data=data,
            payload=payload,
            fetched_at=now_utc(),
        )
        logger.info(
            "ois_document_stored",
            ois=self.slug,
            external_id=issue.external_id,
            sha256=digest[:12],
            bytes=len(data),
            file_name=file_name,
        )
        return DocumentRef(document.id, document.sha256, reused=False)

    def __repr__(self) -> str:  # pragma: no cover - отладочный вывод
        return f"<{type(self).__name__} ois={self.ois_name!r}>"
