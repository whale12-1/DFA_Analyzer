"""Резолверы и безопасная загрузка документов решений для выпусков `цфа.рф` (Фаза 1).

Поддерживает:

* раннюю отсечку заведомо недоступных/неподдерживаемых URL без сетевых запросов
  (:mod:`ingestion.aggregators.cfarf_links`);
* резолвер просмотрщика Сбера ``dfa.sber.ru/dfa/view/<id>`` через публичный
  ``/api/v2/smart-contract/decision/public`` (``multipart/form-data``);
* резолвер страниц Токеона ``tokeon.ru/vypuski/<ТИКЕР>`` через лениво
  кэшируемый индекс ``partnerapi.tokeon.ru/dfa`` + ``/dfa/{dfa_id}`` (с
  fallback-поиском ``userapi.tokeon.ru/files/shared/.../*.pdf`` в HTML);
* прямую загрузку PDF, DOCX (``word/document.xml``) и ZIP-архивов (PDF с
  fallback на DOCX и отсечкой пустых/подписных архивов НРД/МРЦ через
  :exc:`ingestion.archive.EmptyArchiveError`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlencode, urlsplit, urlunsplit

import structlog

from ingestion.aggregators.cfarf_links import (
    DecisionUrlKind,
    SkipReason,
    classify_decision_url,
    extract_flipbook_text,
    extract_tokeon_html_pdf_url,
    sber_contract_id,
    skip_reason_for,
    tokeon_ticker,
    tokeon_ticker_index,
)
from ingestion.archive import (
    ArchiveError,
    EmptyArchiveError,
    extract_document_from_zip,
    extract_pdf_from_rar,
    is_rar_payload,
)
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.ois.sber import (
    DECISION_PDF_PART,
    SberMultipartError,
    decision_error_code,
    parse_multipart,
)
from ingestion.ois.sber import (
    DECISION_URL as SBER_DECISION_URL,
)
from ingestion.ois.sber import (
    SKIPPABLE_DECISION_STATUSES as SBER_SKIPPABLE_STATUSES,
)
from ingestion.ois.tokeon import TOKEON_API_BASE, TOKEON_FILES_BASE
from ingestion.raw import (
    DOCX_CONTENT_TYPE,
    DOCX_SIGNATURE,
    PDF_CONTENT_TYPE,
    PDF_SIGNATURE,
    RawDocumentError,
    docx_payload,
    is_docx_bytes,
    pdf_payload,
    validate_docx_document,
    validate_pdf_document,
)

logger = structlog.get_logger(__name__)

__all__ = [
    "TEXT_CONTENT_TYPE",
    "CfarfDocumentFetcher",
    "DocumentFetchOutcome",
    "ResolvedDocument",
    "looks_like_html",
    "parse_binary_document",
    "rewrite_alfabank_mirror",
]

ALFABANK_BLOCKED_HOSTS = frozenset({"alfabank.st", "www.alfabank.st"})
ALFABANK_MIRROR_HOST = "alfabank.servicecdn.ru"


def rewrite_alfabank_mirror(url: str) -> str | None:
    """Переписать заблокированный ``alfabank.st`` на официальное зеркало ``servicecdn``."""
    parts = urlsplit(url)
    if (parts.hostname or "").lower() not in ALFABANK_BLOCKED_HOSTS:
        return None
    netloc = ALFABANK_MIRROR_HOST if parts.port is None else f"{ALFABANK_MIRROR_HOST}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


TEXT_CONTENT_TYPE = "text/plain"
_HTML_PREFIXES = (b"<!doctype", b"<html", b"<head", b"<body", b"<script", b"<!--")


@dataclass(frozen=True, slots=True)
class ResolvedDocument:
    """Валидный документ решения (PDF или DOCX), готовый к записи в Raw."""

    data: bytes
    content_type: str
    suffix: str
    file_name: str
    sha256: str
    resolved_url: str
    extra_payload: dict[str, Any] = field(default_factory=dict)

    def build_raw_payload(self, *, source_url: str, platform: str, ordinal: str) -> dict[str, Any]:
        """Собрать JSON-конверт для ``raw_documents.raw_payload``."""
        if self.suffix == "docx":
            payload = docx_payload(
                source_url=source_url,
                file_name=self.file_name,
                sha256=self.sha256,
                size_bytes=len(self.data),
            )
        elif self.suffix == "txt":
            payload = {
                "source_url": source_url,
                "content_kind": "flipbook_text",
                "file_format": "txt",
                "file_name": self.file_name,
                "sha256": self.sha256,
                "size_bytes": len(self.data),
            }
        else:
            payload = pdf_payload(
                source_url=source_url,
                file_name=self.file_name,
                sha256=self.sha256,
                size_bytes=len(self.data),
            )
        payload["cfarf_platform"] = platform
        payload["cfarf_ordinal"] = ordinal
        if self.resolved_url != source_url:
            payload["resolved_url"] = self.resolved_url
        payload.update(self.extra_payload)
        return payload


@dataclass(frozen=True, slots=True)
class DocumentFetchOutcome:
    """Результат попытки получить документ по ссылке `цфа.рф`."""

    document: ResolvedDocument | None = None
    skip_reason: SkipReason | None = None
    error: str | None = None
    http_attempted: bool = False


def looks_like_html(data: bytes) -> bool:
    """Байты похожи на HTML-страницу (ошибка, заглушка, просмотрщик)."""
    head = data.lstrip()[:64].lower()
    return head.startswith(_HTML_PREFIXES)


def _file_name_from_url(url: str, *, suffix: str) -> str:
    """Имя файла из URL с гарантированным расширением ``suffix``."""
    path = unquote(urlsplit(url).path)
    name = path.rsplit("/", 1)[-1].strip()
    if not name:
        return f"decision.{suffix}"
    if not name.lower().endswith(f".{suffix}"):
        return f"{name}.{suffix}"
    return name[:200]


def parse_binary_document(
    data: bytes,
    *,
    resolved_url: str,
    file_name: str | None = None,
) -> DocumentFetchOutcome:
    """Проверить/распаковать скачанные байты в PDF или DOCX (без сети).

    Корректно различает:
    * прямой PDF (``%PDF-``);
    * прямой DOCX (``PK\\x03\\x04`` с ``word/document.xml``);
    * ZIP-архив (PDF, при отсутствии — DOCX; пустой/подписной → ``EMPTY_ARCHIVE``);
    * HTML-страницу вместо файла (``HTML_RESPONSE``).
    """
    if not data:
        return DocumentFetchOutcome(
            error="RawDocumentError: Пустой ответ источника",
            http_attempted=True,
        )
    if looks_like_html(data):
        return DocumentFetchOutcome(
            skip_reason=SkipReason.HTML_RESPONSE,
            http_attempted=True,
        )
    if data.startswith(PDF_SIGNATURE):
        try:
            digest = validate_pdf_document(data)
        except RawDocumentError as exc:
            return DocumentFetchOutcome(
                error=f"{type(exc).__name__}: {exc}",
                http_attempted=True,
            )
        return DocumentFetchOutcome(
            document=ResolvedDocument(
                data=data,
                content_type=PDF_CONTENT_TYPE,
                suffix="pdf",
                file_name=file_name or _file_name_from_url(resolved_url, suffix="pdf"),
                sha256=digest,
                resolved_url=resolved_url,
            ),
            http_attempted=True,
        )
    if is_rar_payload(data):
        try:
            extracted_name, extracted_bytes = extract_pdf_from_rar(data)
            digest = validate_pdf_document(extracted_bytes)
        except EmptyArchiveError:
            return DocumentFetchOutcome(
                skip_reason=SkipReason.EMPTY_ARCHIVE,
                http_attempted=True,
            )
        except (ArchiveError, RawDocumentError) as exc:
            return DocumentFetchOutcome(
                error=f"{type(exc).__name__}: {exc}",
                http_attempted=True,
            )
        return DocumentFetchOutcome(
            document=ResolvedDocument(
                data=extracted_bytes,
                content_type=PDF_CONTENT_TYPE,
                suffix="pdf",
                file_name=extracted_name,
                sha256=digest,
                resolved_url=resolved_url,
                extra_payload={
                    "unpacked_from_rar": True,
                    "archive_url": resolved_url,
                    "archive_size_bytes": len(data),
                },
            ),
            http_attempted=True,
        )
    if data.startswith(DOCX_SIGNATURE):
        if is_docx_bytes(data):
            try:
                digest = validate_docx_document(data)
            except RawDocumentError as exc:
                return DocumentFetchOutcome(
                    error=f"{type(exc).__name__}: {exc}",
                    http_attempted=True,
                )
            return DocumentFetchOutcome(
                document=ResolvedDocument(
                    data=data,
                    content_type=DOCX_CONTENT_TYPE,
                    suffix="docx",
                    file_name=file_name or _file_name_from_url(resolved_url, suffix="docx"),
                    sha256=digest,
                    resolved_url=resolved_url,
                ),
                http_attempted=True,
            )
        try:
            extracted_name, extracted_bytes, kind = extract_document_from_zip(data)
            if kind == "docx":
                digest = validate_docx_document(extracted_bytes)
                content_type = DOCX_CONTENT_TYPE
            else:
                digest = validate_pdf_document(extracted_bytes)
                content_type = PDF_CONTENT_TYPE
        except EmptyArchiveError:
            return DocumentFetchOutcome(
                skip_reason=SkipReason.EMPTY_ARCHIVE,
                http_attempted=True,
            )
        except (ArchiveError, RawDocumentError) as exc:
            return DocumentFetchOutcome(
                error=f"{type(exc).__name__}: {exc}",
                http_attempted=True,
            )
        return DocumentFetchOutcome(
            document=ResolvedDocument(
                data=extracted_bytes,
                content_type=content_type,
                suffix=kind,
                file_name=extracted_name,
                sha256=digest,
                resolved_url=resolved_url,
                extra_payload={
                    "unpacked_from_zip": True,
                    "archive_url": resolved_url,
                    "archive_size_bytes": len(data),
                },
            ),
            http_attempted=True,
        )
    return DocumentFetchOutcome(
        skip_reason=SkipReason.NOT_A_DOCUMENT,
        http_attempted=True,
    )


class CfarfDocumentFetcher:
    """Скачивает документы решений по ссылкам из `цфа.рф` с резолверами ОИС."""

    def __init__(
        self,
        client: MarketHttpClient,
        *,
        pause_seconds: float = 0.0,
    ) -> None:
        self._client = client
        self._pause_seconds = max(0.0, pause_seconds)
        self._tokeon_index: dict[str, str] | None = None

    async def _sleep(self) -> None:
        if self._pause_seconds > 0:
            await asyncio.sleep(self._pause_seconds)

    async def fetch(self, url: str | None) -> DocumentFetchOutcome:
        """Получить документ решения или вернуть детерминированную причину пропуска."""
        kind = classify_decision_url(url)
        early = skip_reason_for(kind)
        if early is not None or not url:
            return DocumentFetchOutcome(
                skip_reason=early or SkipReason.EMPTY_URL,
                http_attempted=False,
            )
        cleaned = " ".join(url.split())
        await self._sleep()
        if kind is DecisionUrlKind.SBER_VIEWER:
            return await self._fetch_sber(cleaned)
        if kind is DecisionUrlKind.TOKEON_PAGE:
            return await self._fetch_tokeon(cleaned)
        if kind is DecisionUrlKind.CFARF_FLIPBOOK:
            return await self._fetch_flipbook(cleaned)
        return await self._fetch_direct(cleaned)

    async def _fetch_flipbook(self, url: str) -> DocumentFetchOutcome:
        """Извлечь текст решения из ``<div id="text-container">`` HTML5-флипбука."""
        try:
            response = await self._client.get_response(url, raise_for_status=False)
        except MarketHttpError as exc:
            return DocumentFetchOutcome(
                error=f"{type(exc).__name__}: {exc}",
                http_attempted=True,
            )
        if response.status_code == 403:
            return DocumentFetchOutcome(
                skip_reason=SkipReason.HTTP_FORBIDDEN,
                http_attempted=True,
            )
        if response.status_code in {404, 410}:
            return DocumentFetchOutcome(
                skip_reason=SkipReason.CFARF_FLIPBOOK,
                http_attempted=True,
            )
        if response.is_error:
            return DocumentFetchOutcome(
                error=f"MarketHttpError: GET {url} -> HTTP {response.status_code}",
                http_attempted=True,
            )
        text = extract_flipbook_text(response.text)
        if not text:
            return DocumentFetchOutcome(
                skip_reason=SkipReason.CFARF_FLIPBOOK,
                http_attempted=True,
            )
        data = text.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        return DocumentFetchOutcome(
            document=ResolvedDocument(
                data=data,
                content_type=TEXT_CONTENT_TYPE,
                suffix="txt",
                file_name=_file_name_from_url(url, suffix="txt"),
                sha256=digest,
                resolved_url=url,
                extra_payload={"flipbook_url": url, "extracted_chars": len(text)},
            ),
            http_attempted=True,
        )

    async def _fetch_direct(self, url: str) -> DocumentFetchOutcome:
        """Прямая загрузка PDF/DOCX/ZIP/RAR с проверкой HTTP-кода и сигнатуры.

        Для ``alfabank.st`` при ``HTTP 403`` выполняется штатный fallback на
        официальное зеркало ``alfabank.servicecdn.ru``.
        """
        resolved_url = url
        try:
            response = await self._client.get_response(url, raise_for_status=False)
        except MarketHttpError as exc:
            return DocumentFetchOutcome(
                error=f"{type(exc).__name__}: {exc}",
                http_attempted=True,
            )
        if response.status_code == 403:
            mirror_url = rewrite_alfabank_mirror(url)
            if mirror_url is not None:
                logger.info(
                    "cfarf_alfabank_mirror_fallback",
                    original_url=url,
                    mirror_url=mirror_url,
                )
                try:
                    response = await self._client.get_response(mirror_url, raise_for_status=False)
                    resolved_url = mirror_url
                except MarketHttpError as exc:
                    return DocumentFetchOutcome(
                        error=f"{type(exc).__name__}: {exc}",
                        http_attempted=True,
                    )
        if response.status_code == 403:
            return DocumentFetchOutcome(
                skip_reason=SkipReason.HTTP_FORBIDDEN,
                http_attempted=True,
            )
        if response.is_error:
            return DocumentFetchOutcome(
                error=f"MarketHttpError: GET {resolved_url} -> HTTP {response.status_code}",
                http_attempted=True,
            )
        if not response.content:
            return DocumentFetchOutcome(
                skip_reason=SkipReason.EMPTY_ARCHIVE,
                http_attempted=True,
            )
        return parse_binary_document(response.content, resolved_url=resolved_url)

    async def _fetch_sber(self, url: str) -> DocumentFetchOutcome:
        """Резолвер ``dfa.sber.ru/dfa/view/<id>`` → decision-API (``multipart/form-data``)."""
        contract_id = sber_contract_id(url)
        if not contract_id:
            return DocumentFetchOutcome(
                skip_reason=SkipReason.EMPTY_URL,
                http_attempted=False,
            )
        decision_url = f"{SBER_DECISION_URL}?{urlencode({'smartContractId': contract_id})}"
        try:
            response = await self._client.get_response(decision_url, raise_for_status=False)
        except MarketHttpError as exc:
            return DocumentFetchOutcome(
                error=f"{type(exc).__name__}: {exc}",
                http_attempted=True,
            )
        if response.status_code in SBER_SKIPPABLE_STATUSES:
            code = decision_error_code(response.content)
            logger.info(
                "cfarf_sber_decision_unavailable",
                contract_id=contract_id,
                status=response.status_code,
                error_code=code,
            )
            return DocumentFetchOutcome(
                skip_reason=SkipReason.SBER_UNAVAILABLE,
                http_attempted=True,
            )
        if response.status_code != 200:
            return DocumentFetchOutcome(
                error=f"MarketHttpError: GET {decision_url} -> HTTP {response.status_code}",
                http_attempted=True,
            )
        try:
            parts = parse_multipart(response.headers.get("content-type"), response.content)
        except SberMultipartError as exc:
            return DocumentFetchOutcome(
                error=f"{type(exc).__name__}: {exc}",
                http_attempted=True,
            )
        pdf = parts.get(DECISION_PDF_PART)
        if pdf is None or not pdf.data.startswith(PDF_SIGNATURE):
            return DocumentFetchOutcome(
                skip_reason=SkipReason.SBER_UNAVAILABLE,
                http_attempted=True,
            )
        file_name = pdf.file_name or f"decision_{contract_id}.pdf"
        return parse_binary_document(pdf.data, resolved_url=decision_url, file_name=file_name)

    async def _load_tokeon_index(self) -> dict[str, str] | None:
        """Один раз за прогон загрузить индекс тикеров ``partnerapi.tokeon.ru/dfa``."""
        if self._tokeon_index is not None:
            return self._tokeon_index
        try:
            text = await self._client.get_text(f"{TOKEON_API_BASE}/dfa")
            payload = json.loads(text)
        except (MarketHttpError, ValueError) as exc:
            logger.warning(
                "cfarf_tokeon_catalog_failed",
                error=type(exc).__name__,
                detail=str(exc)[:200],
            )
            return None
        self._tokeon_index = tokeon_ticker_index(payload)
        return self._tokeon_index

    async def _resolve_tokeon_via_api(self, ticker: str) -> str | None:
        """По тикеру Токеона получить прямой ``userapi.tokeon.ru/.../*.pdf``."""
        index = await self._load_tokeon_index()
        if not index:
            return None
        dfa_id = index.get(ticker.upper())
        if not dfa_id:
            return None
        try:
            detail_text = await self._client.get_text(f"{TOKEON_API_BASE}/dfa/{dfa_id}")
            detail = json.loads(detail_text)
        except (MarketHttpError, ValueError) as exc:
            logger.warning(
                "cfarf_tokeon_detail_failed",
                ticker=ticker,
                dfa_id=dfa_id,
                error=type(exc).__name__,
                detail=str(exc)[:200],
            )
            return None
        if not isinstance(detail, dict):
            return None
        data_text = detail.get("data_text")
        if not isinstance(data_text, dict):
            return None
        file_name = str(data_text.get("issue_decision") or "").strip()
        if not file_name:
            return None
        resolved_id = str(detail.get("dfa_id") or dfa_id).strip()
        return f"{TOKEON_FILES_BASE}/files/shared/{resolved_id}/{file_name}"

    async def _resolve_tokeon_via_html(self, url: str) -> str | None:
        """Fallback: вытащить ``userapi.tokeon.ru/files/shared/.../*.pdf`` из HTML."""
        response = await self._client.get_response(url, raise_for_status=False)
        if response.status_code in {404, 410}:
            return None
        if response.is_error:
            msg = f"GET {url} -> HTTP {response.status_code}"
            raise MarketHttpError(msg)
        return extract_tokeon_html_pdf_url(response.text)

    async def _fetch_tokeon(self, url: str) -> DocumentFetchOutcome:
        """Резолвер ``tokeon.ru/vypuski/<ТИКЕР>`` → ``userapi.tokeon.ru/.../*.pdf``."""
        ticker = tokeon_ticker(url)
        pdf_url: str | None = None
        if ticker:
            pdf_url = await self._resolve_tokeon_via_api(ticker)
        if pdf_url is None:
            try:
                pdf_url = await self._resolve_tokeon_via_html(url)
            except MarketHttpError as exc:
                return DocumentFetchOutcome(
                    error=f"{type(exc).__name__}: {exc}",
                    http_attempted=True,
                )
        if pdf_url is None:
            return DocumentFetchOutcome(
                skip_reason=SkipReason.TOKEON_NO_PDF,
                http_attempted=True,
            )
        return await self._fetch_direct(pdf_url)
