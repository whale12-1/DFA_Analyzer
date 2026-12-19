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
from core.time import now_utc
from domain.types import DocumentUnavailableReason
from ingestion.archive import (
    ArchiveError,
    extract_document_from_zip,
    extract_pdf_from_rar,
    is_rar_payload,
)
from ingestion.html import ExtractedLink
from ingestion.ois.base import (
    BaseOisConnector,
    DocumentRef,
    RawOisIssue,
    document_file_name,
)
from ingestion.raw import (
    DOCX_CONTENT_TYPE,
    RawDocumentError,
    docx_payload,
    find_raw_document,
    is_docx_bytes,
    store_raw_binary_document,
    validate_docx_document,
)

logger = structlog.get_logger(__name__)

#: Расширение zip-архива, который коннектор умеет распаковывать.
ZIP_SUFFIX = ".zip"
#: Расширение rar-архива (ВТБ Капитал Трейдинг).
RAR_SUFFIX = ".rar"
#: Расширение документа WordprocessingML (СПБ Биржа, ЦФА Хаб, МРЦ).
DOCX_SUFFIX = ".docx"
#: Сигнатура zip-архива: часть площадок отдаёт архив по адресу **без расширения**
#: (`gw.atomyze.ru/…/files/<uuid>/stream`), поэтому тип определяется по байтам.
ZIP_SIGNATURE: Final[bytes] = b"PK\x03\x04"
#: Приоритет документа решения: прямой PDF важнее архивов и DOCX.
DOCUMENT_PRIORITY: Final[dict[str, int]] = {"pdf": 0, "zip": 1, "rar": 2, "docx": 3}


def is_archive_url(url: str) -> bool:
    """Адрес документа ведёт на zip-архив (регистр расширения не важен)."""
    return urlsplit(unquote(url)).path.lower().endswith(ZIP_SUFFIX)


def is_rar_url(url: str) -> bool:
    """Адрес документа ведёт на rar-архив (регистр расширения не важен)."""
    return urlsplit(unquote(url)).path.lower().endswith(RAR_SUFFIX)


def is_docx_url(url: str) -> bool:
    """Адрес документа ведёт на файл ``.docx`` (регистр расширения не важен)."""
    return urlsplit(unquote(url)).path.lower().endswith(DOCX_SUFFIX)


def is_zip_payload(data: bytes) -> bool:
    """Ответ источника — zip-архив (проверка по сигнатуре, а не по адресу)."""
    return data.startswith(ZIP_SIGNATURE)


def document_kind(
    link: ExtractedLink,
    *,
    allow_rar: bool = False,
    allow_docx: bool = False,
) -> str | None:
    """Тип документа ссылки: ``pdf``, ``zip``, опционально ``rar``/``docx`` или ``None``."""
    if link.is_pdf:
        return "pdf"
    if is_archive_url(link.url):
        return "zip"
    if allow_rar and is_rar_url(link.url):
        return "rar"
    if allow_docx and is_docx_url(link.url):
        return "docx"
    return None


class ArchiveDocumentConnector(BaseOisConnector):
    """Коннектор, у которого «Решение о выпуске» может лежать в `.zip`/`.rar` или `.docx`."""

    async def _reuse_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
    ) -> DocumentRef | None:
        """Найти уже сохранённый PDF или DOCX выпуска (``None`` — нужно скачивать)."""
        existing = await super()._reuse_document(session, storage, issue=issue)
        if existing is not None:
            return existing
        docx_doc = await find_raw_document(
            session,
            source=self.source,
            external_id=issue.external_id,
            content_type=DOCX_CONTENT_TYPE,
        )
        if docx_doc is None or not await storage.exists(docx_doc.storage_path):
            return None
        logger.debug(
            "ois_document_reused",
            ois=self.slug,
            external_id=issue.external_id,
            sha256=docx_doc.sha256[:12],
            content_type=DOCX_CONTENT_TYPE,
        )
        return DocumentRef(docx_doc.id, docx_doc.sha256, reused=True)

    async def _store_docx_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
        data: bytes,
        file_name: str,
        extra_payload: dict[str, Any],
    ) -> DocumentRef:
        """Проверить DOCX (``word/document.xml``) и сохранить в Raw (идемпотентно)."""
        digest = validate_docx_document(data)
        payload = docx_payload(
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
            content_type=DOCX_CONTENT_TYPE,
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
            content_type=DOCX_CONTENT_TYPE,
        )
        return DocumentRef(document.id, document.sha256, reused=False)

    async def _load_document_payload(
        self,
        issue: RawOisIssue,
    ) -> tuple[bytes, str, dict[str, Any]]:
        """Скачать документ и, если это архив, достать из него PDF (или DOCX)."""
        url = issue.pdf_url
        if not url:
            return await super()._load_document_payload(issue)

        # Вежливая пауза перед скачиванием документа (`OIS_REQUEST_PAUSE_SECONDS`).
        await self._sleep_between_requests()
        data = await self._client.get_bytes(url)
        source_name = document_file_name(url, fallback=issue.external_id)

        if is_rar_url(url) or is_rar_payload(data):
            file_name, pdf_bytes = extract_pdf_from_rar(data)
            logger.info(
                "ois_archive_unpacked",
                ois=self.slug,
                external_id=issue.external_id,
                archive_format="rar",
                archive_bytes=len(data),
                pdf_bytes=len(pdf_bytes),
                file_name=file_name,
            )
            return (
                pdf_bytes,
                file_name,
                {
                    "archive_url": self.document_source_url(issue),
                    "archive_file_name": source_name,
                    "archive_size_bytes": len(data),
                    "unpacked_from_rar": True,
                },
            )

        if is_docx_bytes(data):
            docx_name = (
                source_name
                if source_name.lower().endswith(DOCX_SUFFIX)
                else (f"{source_name}{DOCX_SUFFIX}")
            )
            return data, docx_name, {"document_format": "docx"}

        if not is_archive_url(url) and not is_zip_payload(data):
            return data, source_name, {}

        file_name, doc_bytes, kind = extract_document_from_zip(data)
        logger.info(
            "ois_archive_unpacked",
            ois=self.slug,
            external_id=issue.external_id,
            archive_format="zip",
            archive_bytes=len(data),
            extracted_bytes=len(doc_bytes),
            extracted_kind=kind,
            file_name=file_name,
        )
        return (
            doc_bytes,
            file_name,
            {
                # Стабильный адрес (без одноразовых токенов подписи), см.
                # `BaseOisConnector.document_source_url`.
                "archive_url": self.document_source_url(issue),
                "archive_file_name": source_name,
                "archive_size_bytes": len(data),
                "unpacked_from_zip": True,
                "document_format": kind,
            },
        )

    async def fetch_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
    ) -> DocumentRef | None:
        """Скачать документ (PDF/DOCX/ZIP/RAR), не прерывая синхронизацию из-за одного файла."""
        self.last_unavailable_reason = None
        if not issue.pdf_url:
            self.last_unavailable_reason = DocumentUnavailableReason.EMPTY_URL
            return None

        existing = await self._reuse_document(session, storage, issue=issue)
        if existing is not None:
            return existing

        try:
            data, file_name, extra_payload = await self._load_document_payload(issue)
            if extra_payload.get("document_format") == "docx" or is_docx_bytes(data):
                return await self._store_docx_document(
                    session,
                    storage,
                    issue=issue,
                    data=data,
                    file_name=file_name,
                    extra_payload=extra_payload,
                )
            return await self._store_pdf_document(
                session,
                storage,
                issue=issue,
                data=data,
                file_name=file_name,
                extra_payload=extra_payload,
            )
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
