"""Живой коннектор ОИС «Еврофинанс Моснарбанк» (`efbank.ru`, этап 7.3).

Рабочий сайт площадки — ``https://efbank.ru/`` (реестровые домены
``mosnarbank.ru``/``evrofinance.ru`` отдают 502). Страница
``/finassets/release_dfa/`` — статический HTML с архивом решений:

* прямые PDF (``release_dfa_САТ-01-03-2024.pdf``, ``release_dfa_UOMZ1-1223.pdf``);
* DOCX (``Решение о выпуске ЦФА АО АКБ ЕВРОФИНАНС МОСНАРБАНК от 18.03.2024.docx``);
* legacy DOC (``Решение о выпуске ЦФА_НОВИКОМ_191224.doc``).

Рядом с каждым документом лежит отсоединённая подпись ``.sig`` — она
игнорируется. Коннектор сохраняет документ в Raw с честным ``content_type``:
PDF разбирает PyMuPDF, DOCX — лёгкий stdlib-экстрактор (`extraction.docx`),
legacy DOC — best-effort извлечение текста (если текст не восстановился,
выпуск помечается ``needs_review`` и метаданные остаются в Raw).
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from typing import Any, ClassVar, Final
from urllib.parse import unquote, urlsplit

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import now_utc
from ingestion.html import extract_document_links, normalize_whitespace
from ingestion.ois.base import (
    BaseOisConnector,
    DocumentRef,
    OisCatalog,
    RawOisIssue,
    parse_ru_date,
)
from ingestion.ois.codes import ascii_code
from ingestion.raw import RawDocumentError, find_raw_document, store_raw_binary_document

logger = structlog.get_logger(__name__)

#: Страница архива решений о выпуске ЦФА Еврофинанс Моснарбанка.
EFBANK_RELEASE_URL: Final = "https://efbank.ru/finassets/release_dfa/"
#: Базовый адрес сайта.
EFBANK_BASE_URL: Final = "https://efbank.ru"
#: `Content-Type` снимка страницы в контуре Raw.
HTML_CONTENT_TYPE: Final = "text/html"
#: Каталог документов решений: остальные ссылки (СОУТ, ППД) выпусками не являются.
RELEASE_PATH_MARKER: Final = "/files/rus/dfa/release/"

#: Тип документа → MIME для `raw_documents.content_type`.
CONTENT_TYPES: Final[dict[str, str]] = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "doc": "application/msword",
}
#: Приоритет формата для одного и того же кода выпуска.
FORMAT_PRIORITY: Final[dict[str, int]] = {"pdf": 0, "docx": 1, "doc": 2}
#: Сигнатуры форматов: файл под видом документа не должен попасть в Raw.
DOCX_SIGNATURE: Final[bytes] = b"PK\x03\x04"
DOC_SIGNATURES: Final[tuple[bytes, ...]] = (b"\xd0\xcf\x11\xe0", b"{\\rtf")

#: Код выпуска — хвост подписи после слов «цифровых финансовых активов».
_CODE_TAIL_RE: Final = re.compile(r"цифровых\s+финансовых\s+активов\s+(.+)$", re.IGNORECASE)
#: Дата в суффиксе имени файла: `_НОВИКОМ_191224.doc` → 19.12.2024.
_SHORT_DATE_RE: Final = re.compile(r"[_\-](\d{2})(\d{2})(\d{2})(?:\.|$)")
#: Префикс имени файла, который не является кодом.
_FILE_PREFIX_RE: Final = re.compile(
    r"^(?:решение\s+о\s+выпуске|release_dfa)(?:[_\s-]+цфа)?[_\s-]*", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class EfbankDocument:
    """Документ «Решение о выпуске ЦФА» из архива Еврофинанс Моснарбанка."""

    code: str
    url: str
    file_name: str
    kind: str
    title: str
    decision_date: date | None

    @property
    def display_title(self) -> str:
        """Название выпуска для ``dfa_issues.title``."""
        text = self.title or f"Решение о выпуске ЦФА {self.code}"
        if self.code.upper() not in text.upper():
            text = f"{text} ({self.code})"
        return text[:512]


def _extension(url: str) -> str:
    """Расширение документа из пути URL без точки (нижний регистр)."""
    path = unquote(urlsplit(url).path)
    name = path.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _date_from_text(text: str) -> date | None:
    """Дата решения из подписи/имени файла (``от 18.03.2024``, ``_191224``)."""
    parsed = parse_ru_date(text)
    if parsed is not None:
        return parsed
    match = _SHORT_DATE_RE.search(text)
    if match is None:
        return None
    day, month, year = (int(part) for part in match.groups())
    try:
        return date(2000 + year, month, day)
    except ValueError:
        return None


def issue_code(text: str, file_name: str) -> str:
    """Стабильный код выпуска из подписи ссылки или имени файла.

    Приоритет — код после слов «цифровых финансовых активов»
    (``ЕФМНБ-01-032024``, ``САТ-04-03-2024-ЕФМНБ``, ``UOMZ1-12.23``). Если
    площадка его не указала, код строится из имени файла без служебного
    префикса (``Решение о выпуске ЦФА_НОВИКОМ_191224.doc`` → ``EF-NOVIKOM-191224``).
    """
    match = _CODE_TAIL_RE.search(normalize_whitespace(text))
    if match is not None:
        code = ascii_code(match.group(1).strip(" .;:—-"))
        if code:
            return code[:128]
    stem = unquote(file_name).rsplit("/", 1)[-1].rsplit(".", 1)[0]
    stem = _FILE_PREFIX_RE.sub("", normalize_whitespace(stem))
    code = ascii_code(stem)
    if code:
        return f"EF-{code}"[:128]
    digest = hashlib.sha256(file_name.encode("utf-8")).hexdigest()[:8].upper()
    return f"EF-{digest}"


def parse_documents(
    html: str,
    *,
    base_url: str = EFBANK_BASE_URL,
) -> tuple[EfbankDocument, ...]:
    """Разобрать HTML архива в документы решений (сначала свежие).

    Учитываются только файлы ``/files/rus/dfa/release/`` с расширением
    ``pdf``/``docx``/``doc``; подписи ``.sig`` и прочие документы отбрасываются.
    """
    chosen: dict[str, EfbankDocument] = {}
    for link in extract_document_links(html, base_url):
        url = link.url
        path = unquote(urlsplit(url).path)
        if RELEASE_PATH_MARKER not in path:
            continue
        kind = _extension(url)
        if kind not in CONTENT_TYPES:
            continue
        file_name = path.rsplit("/", 1)[-1]
        caption = normalize_whitespace(link.text) or f"Решение о выпуске ЦФА {file_name}"
        code = issue_code(caption, file_name)
        decision_date = _date_from_text(f"{caption} {file_name}")
        candidate = EfbankDocument(
            code=code,
            url=url,
            file_name=file_name,
            kind=kind,
            title=caption,
            decision_date=decision_date,
        )
        current = chosen.get(code)
        if current is None or FORMAT_PRIORITY[kind] < FORMAT_PRIORITY[current.kind]:
            chosen[code] = candidate
    return tuple(
        sorted(
            chosen.values(),
            key=lambda document: (document.decision_date or date.min, document.code),
            reverse=True,
        )
    )


def validate_document_bytes(kind: str, data: bytes, *, max_bytes: int = 25 * 1024 * 1024) -> str:
    """Проверить документ по сигнатуре формата и вернуть SHA-256.

    :raises RawDocumentError: пустой файл, превышен лимит или сигнатура не та.
    """
    if not data:
        msg = f"Пустой ответ источника: {kind} не получен"
        raise RawDocumentError(msg)
    if len(data) > max_bytes:
        msg = f"Документ {kind} больше лимита {max_bytes} байт: получено {len(data)}"
        raise RawDocumentError(msg)
    if kind == "pdf":
        if not data.startswith(b"%PDF-"):
            msg = f"Ответ не является PDF (первые байты: {data[:16]!r})"
            raise RawDocumentError(msg)
    elif kind == "docx":
        if not data.startswith(DOCX_SIGNATURE):
            msg = f"Ответ не является DOCX (первые байты: {data[:16]!r})"
            raise RawDocumentError(msg)
        try:
            with zipfile.ZipFile(BytesIO(data)) as archive:
                if "word/document.xml" not in archive.namelist():
                    msg = "DOCX не содержит word/document.xml"
                    raise RawDocumentError(msg)
        except zipfile.BadZipFile as exc:
            msg = f"DOCX не открывается как zip-архив: {exc}"
            raise RawDocumentError(msg) from exc
    elif kind == "doc":
        if not data.startswith(DOC_SIGNATURES):
            msg = f"Ответ не является DOC/RTF (первые байты: {data[:16]!r})"
            raise RawDocumentError(msg)
    else:  # pragma: no cover - защита от рассинхронизации словаря форматов
        msg = f"Неизвестный формат документа: {kind}"
        raise RawDocumentError(msg)
    return hashlib.sha256(data).hexdigest()


class EfbankConnector(BaseOisConnector):
    """Каталог решений о выпуске ЦФА ОИС «Еврофинанс Моснарбанк» (`efbank.ru`)."""

    ois_name: ClassVar[str] = "Еврофинанс Моснарбанк"
    source: ClassVar[str] = "ois_efbank"
    slug: ClassVar[str] = "efbank"
    request_pause_seconds: ClassVar[float] = 0.3

    def parse_catalog(
        self,
        html: str,
        *,
        base_url: str = EFBANK_BASE_URL,
    ) -> tuple[RawOisIssue, ...]:
        """Разобрать HTML архива в сырые выпуски (сначала свежие)."""
        return tuple(
            self._to_raw_issue(document) for document in parse_documents(html, base_url=base_url)
        )

    def catalog_payload(self, html: str, *, issues: tuple[RawOisIssue, ...]) -> dict[str, object]:
        """Компактный снимок каталога для ``raw_documents.raw_payload``."""
        raw = html.encode("utf-8")
        return {
            "source_url": EFBANK_RELEASE_URL,
            "content_kind": "html",
            "html_sha256": hashlib.sha256(raw).hexdigest(),
            "html_size_bytes": len(raw),
            "issues_total": len(issues),
            "issues": [
                {
                    "external_id": issue.external_id,
                    "title": issue.title,
                    "document_url": issue.pdf_url,
                    "document_kind": issue.payload.get("document_kind"),
                    "decision_date": (
                        issue.placement_date.isoformat() if issue.placement_date else None
                    ),
                }
                for issue in issues
            ],
        }

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать страницу архива одним запросом и отобрать свежие выпуски."""
        html = await self._client.get_text(EFBANK_RELEASE_URL)
        issues = self.parse_catalog(html)
        selected = issues[:limit] if limit > 0 else issues
        return OisCatalog(
            source_url=EFBANK_RELEASE_URL,
            payload=self.catalog_payload(html, issues=issues),
            issues=selected,
            raw_bytes=html.encode("utf-8"),
            raw_content_type=HTML_CONTENT_TYPE,
        )

    def _to_raw_issue(self, document: EfbankDocument) -> RawOisIssue:
        """Документ решения → DTO сырого выпуска (без выдуманных параметров)."""
        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=document.code,
            title=document.display_title,
            source_url=EFBANK_RELEASE_URL,
            pdf_url=document.url,
            # Дата решения — единственная опорная дата каталога.
            placement_date=document.decision_date,
            payload={
                "code": document.code,
                "document_kind": document.kind,
                "file_name": document.file_name,
                "link_text": document.title,
            },
        )

    async def fetch_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
    ) -> DocumentRef | None:
        """Скачать документ (PDF/DOCX/DOC) и сохранить в Raw идемпотентно."""
        if not issue.pdf_url:
            return None
        kind = str(issue.payload.get("document_kind") or _extension(issue.pdf_url))
        content_type = CONTENT_TYPES.get(kind)
        if content_type is None:
            logger.warning(
                "ois_efbank_unknown_document_kind",
                external_id=issue.external_id,
                url=issue.pdf_url,
                kind=kind,
            )
            return None
        existing = await find_raw_document(
            session,
            source=self.source,
            external_id=issue.external_id,
            content_type=content_type,
        )
        if existing is not None and await storage.exists(existing.storage_path):
            return DocumentRef(existing.id, existing.sha256, reused=True)

        await self._sleep_between_requests()
        data = await self._client.get_bytes(issue.pdf_url)
        digest = validate_document_bytes(kind, data)
        payload: dict[str, Any] = {
            "source_url": self.document_source_url(issue),
            "content_kind": kind,
            "file_format": kind,
            "file_name": issue.payload.get("file_name") or f"{issue.external_id}.{kind}",
            "sha256": digest,
            "size_bytes": len(data),
        }
        document = await store_raw_binary_document(
            session,
            storage,
            source=self.source,
            external_id=issue.external_id,
            content_type=content_type,
            data=data,
            payload=payload,
            fetched_at=now_utc(),
            suffix=kind,
        )
        logger.info(
            "ois_efbank_document_stored",
            external_id=issue.external_id,
            kind=kind,
            bytes=len(data),
        )
        return DocumentRef(document.id, document.sha256, reused=False)


__all__ = [
    "CONTENT_TYPES",
    "EFBANK_BASE_URL",
    "EFBANK_RELEASE_URL",
    "FORMAT_PRIORITY",
    "HTML_CONTENT_TYPE",
    "RELEASE_PATH_MARKER",
    "EfbankConnector",
    "EfbankDocument",
    "issue_code",
    "parse_documents",
    "validate_document_bytes",
]
