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
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, ClassVar

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import now_utc
from domain.types import CouponType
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
    payment_dates: tuple[date, ...] = ()
    is_qualified_only: bool = False
    has_call_option: bool = False
    status: str | None = None
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OisCatalog:
    """Снимок каталога: адрес, тело ответа как есть и отобранные выпуски."""

    source_url: str
    payload: Any
    issues: tuple[RawOisIssue, ...]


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

    def __init__(
        self,
        *,
        client: MarketHttpClient,
        request_pause_seconds: float | None = None,
    ) -> None:
        self._client = client
        self._pause_seconds = (
            self.request_pause_seconds if request_pause_seconds is None else request_pause_seconds
        )

    @abc.abstractmethod
    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать каталог и вернуть не более ``limit`` выпусков (``0`` — без лимита)."""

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
        if not issue.pdf_url:
            return None

        existing = await find_raw_document(
            session,
            source=self.source,
            external_id=issue.external_id,
            content_type=PDF_CONTENT_TYPE,
        )
        if existing is not None and await storage.exists(existing.storage_path):
            logger.debug(
                "ois_document_reused",
                ois=self.slug,
                external_id=issue.external_id,
                sha256=existing.sha256[:12],
            )
            return DocumentRef(existing.id, existing.sha256, reused=True)

        data = await self._client.get_bytes(issue.pdf_url)
        digest = validate_pdf_document(data)
        file_name = issue.pdf_url.rsplit("/", 1)[-1] or f"{issue.external_id}.pdf"
        document = await store_raw_binary_document(
            session,
            storage,
            source=self.source,
            external_id=issue.external_id,
            content_type=PDF_CONTENT_TYPE,
            data=data,
            payload=pdf_payload(
                source_url=issue.pdf_url,
                file_name=file_name,
                sha256=digest,
                size_bytes=len(data),
            ),
            fetched_at=now_utc(),
        )
        logger.info(
            "ois_document_stored",
            ois=self.slug,
            external_id=issue.external_id,
            sha256=digest[:12],
            bytes=len(data),
        )
        return DocumentRef(document.id, document.sha256, reused=False)

    def __repr__(self) -> str:  # pragma: no cover - отладочный вывод
        return f"<{type(self).__name__} ois={self.ois_name!r}>"
