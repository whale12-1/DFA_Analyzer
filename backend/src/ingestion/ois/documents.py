"""Документы выпусков, которые площадка публикует `.zip`-архивом (этап 3А-2).

СПБ Биржа (153 из 154 решений) и ВТБ (все 16) выкладывают «Решение о выпуске»
архивом: внутри PDF и отсоединённая подпись `.sig`/`.p7s`. Коннектор такого типа
работает как обычный, но при скачивании документа:

1. прямой `.pdf` забирается как есть;
2. `.zip` распаковывается через :func:`ingestion.archive.extract_pdf_from_zip`,
   в `raw_documents`/`FileStorage` сохраняется **распакованный PDF** (SHA-256 от
   PDF), а `raw_payload` помнит адрес и имя архива — видно происхождение файла;
3. битый архив или архив без PDF не роняет шаг синхронизации: выпуск остаётся
   в статусе ``needs_extraction`` без привязанного документа (одна площадка
   не должна терять данные из-за одного файла).
"""

from __future__ import annotations

from typing import Any, Final
from urllib.parse import unquote, urlsplit

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from domain.types import DocumentUnavailableReason
from ingestion.archive import ArchiveError, extract_pdf_from_zip
from ingestion.html import ExtractedLink
from ingestion.ois.base import BaseOisConnector, DocumentRef, RawOisIssue, document_file_name
from ingestion.raw import RawDocumentError

logger = structlog.get_logger(__name__)

#: Расширение архива, который коннектор умеет распаковывать.
ZIP_SUFFIX = ".zip"
#: Сигнатура zip-архива: часть площадок отдаёт архив по адресу **без расширения**
#: (`gw.atomyze.ru/…/files/<uuid>/stream`), поэтому тип определяется по байтам.
ZIP_SIGNATURE: Final[bytes] = b"PK\x03\x04"
#: Приоритет документа решения: прямой PDF важнее архива.
DOCUMENT_PRIORITY: Final[dict[str, int]] = {"pdf": 0, "zip": 1}


def is_archive_url(url: str) -> bool:
    """Адрес документа ведёт на zip-архив (регистр расширения не важен)."""
    return urlsplit(unquote(url)).path.lower().endswith(ZIP_SUFFIX)


def is_zip_payload(data: bytes) -> bool:
    """Ответ источника — zip-архив (проверка по сигнатуре, а не по адресу)."""
    return data.startswith(ZIP_SIGNATURE)


def document_kind(link: ExtractedLink) -> str | None:
    """Тип документа ссылки: ``pdf``, ``zip`` или ``None`` (не документ решения)."""
    if link.is_pdf:
        return "pdf"
    if is_archive_url(link.url):
        return "zip"
    return None


class ArchiveDocumentConnector(BaseOisConnector):
    """Коннектор, у которого «Решение о выпуске» может лежать в `.zip`."""

    async def _load_document_payload(
        self,
        issue: RawOisIssue,
    ) -> tuple[bytes, str, dict[str, Any]]:
        """Скачать документ и, если это архив, достать из него PDF."""
        url = issue.pdf_url
        if not url:
            return await super()._load_document_payload(issue)

        # Вежливая пауза перед скачиванием документа (`OIS_REQUEST_PAUSE_SECONDS`).
        await self._sleep_between_requests()
        data = await self._client.get_bytes(url)
        source_name = document_file_name(url, fallback=issue.external_id)
        if not is_archive_url(url) and not is_zip_payload(data):
            return data, source_name, {}

        file_name, pdf_bytes = extract_pdf_from_zip(data)
        logger.info(
            "ois_archive_unpacked",
            ois=self.slug,
            external_id=issue.external_id,
            archive_bytes=len(data),
            pdf_bytes=len(pdf_bytes),
            file_name=file_name,
        )
        return (
            pdf_bytes,
            file_name,
            {
                # Стабильный адрес (без одноразовых токенов подписи), см.
                # `BaseOisConnector.document_source_url`.
                "archive_url": self.document_source_url(issue),
                "archive_file_name": source_name,
                "archive_size_bytes": len(data),
                "unpacked_from_zip": True,
            },
        )

    async def fetch_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
    ) -> DocumentRef | None:
        """Скачать документ, не прерывая синхронизацию из-за одного битого архива."""
        try:
            return await super().fetch_document(session, storage, issue=issue)
        except ArchiveError as exc:
            detail = str(exc).lower()
            self.last_unavailable_reason = (
                DocumentUnavailableReason.NOT_A_DOCUMENT
                if "не pdf и не архив" in detail
                else DocumentUnavailableReason.EMPTY_ARCHIVE
            )
            logger.warning(
                "ois_document_skipped",
                ois=self.slug,
                external_id=issue.external_id,
                url=issue.pdf_url,
                error=type(exc).__name__,
                detail=str(exc)[:300],
            )
            return None
        except RawDocumentError as exc:
            self.last_unavailable_reason = DocumentUnavailableReason.NOT_A_DOCUMENT
            logger.warning(
                "ois_document_skipped",
                ois=self.slug,
                external_id=issue.external_id,
                url=issue.pdf_url,
                error=type(exc).__name__,
                detail=str(exc)[:300],
            )
            return None
