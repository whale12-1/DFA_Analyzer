"""Живой коннектор ОИС «Газпромбанк» (`gazprombank.ru/personal/page/cfa/`, 7.2).

Страница раскрытия — Next.js SSR: все решения о выпуске уже в HTML внутри
``<script id="__NEXT_DATA__">``. Документы лежат в
``props.initialProps.pageProps.blocks[5].block.tabs[2].blocks[0].block.items``
(наблюдение 15.12.2026: **1010** записей, свежие сверху); коннектор ищет их
рекурсивно по разделам страницы, чтобы пережить перестановку блоков, и берёт
только элементы-решения (``Расширение`` ``7z``/``pdf``/``zip`` и имя
«Решение о выпуске …», служебные правила/соглашения отбрасываются).

**Два слоя загрузки (важно: 1010 архивов × 4–5 МБ ≈ 4.5 ГБ):**

1. каталог получается **одним HTTP-запросом** — все метаданные выпусков
   (``external_id`` из кода решения, дата ``createdAt``, ссылка на ``.7z``)
   нормализуются сразу;
2. тяжёлые архивы скачиваются только для первых ``limit`` свежих выпусков
   (``--limit``; при ``limit <= 0`` действует защитный предел
   :data:`DEFAULT_DOCUMENT_LIMIT`), остальные выпуски сохраняются в
   ``dfa_issues`` без документа и остаются ``needs_extraction``. Архив
   распаковывается в память (`ingestion.archive.extract_pdf_from_7z`): на диск
   сохраняется только итоговый PDF, сырые ``.7z`` не хранятся; пути в архиве
   проверяются на ``..``/абсолютные, подписи ``.sig`` игнорируются.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, ClassVar, Final
from urllib.parse import unquote, urljoin

import structlog

from core.time import MOSCOW_TZ, ensure_utc
from ingestion.archive import (
    SEVENZ_SUFFIX,
    ArchiveError,
    extract_pdf_from_7z,
    extract_pdf_from_zip,
    is_7z_payload,
)
from ingestion.ois.base import (
    OisCatalog,
    OisParseError,
    RawOisIssue,
    as_dict,
    document_file_name,
)
from ingestion.ois.documents import ArchiveDocumentConnector, is_zip_payload

logger = structlog.get_logger(__name__)

GAZPROMBANK_CFA_URL: Final = "https://www.gazprombank.ru/personal/page/cfa/"
GAZPROMBANK_BASE_URL: Final = "https://www.gazprombank.ru"
HTML_CONTENT_TYPE: Final = "text/html"

#: Сколько `.7z`-архивов разрешено скачать за прогон по умолчанию (защитный
#: предел для `--limit 0`, чтобы случайно не выгрузить ~4.5 ГБ).
DEFAULT_DOCUMENT_LIMIT: Final[int] = 10
#: Явный лимит «весь каталог» (для `--full-gpb` и возобновляемого backfill):
#: снимает защитный `DEFAULT_DOCUMENT_LIMIT`, когда пользователь осознанно
#: просит выгрузить все архивы.
FULL_CATALOG_LIMIT: Final[int] = 10_000
#: Расширения документов решения, которые понимает коннектор.
DECISION_EXTENSIONS: Final[frozenset[str]] = frozenset({"7z", "pdf", "zip"})
#: Формат ``createdAt`` в SSR-данных: локальное время по Москве.
_CREATED_AT_FORMAT: Final = "%Y.%m.%d %H:%M:%S"

_NEXT_DATA_RE: Final[re.Pattern[str]] = re.compile(
    r'<script[^>]*\bid=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
    re.DOTALL | re.IGNORECASE,
)
_DECISION_NAME_RE: Final[re.Pattern[str]] = re.compile(
    r"решени\w*\s+(?:о|об)\s+выпуске", re.IGNORECASE
)
_CODE_FROM_NAME_RE: Final[re.Pattern[str]] = re.compile(
    r"решени\w*\s+(?:о|об)\s+выпуске(?:\s+цфа)?\s*[:\-–—]?\s*(.+)$", re.IGNORECASE
)
_CODE_FROM_FILE_RE: Final[re.Pattern[str]] = re.compile(
    r"reshenie[-_]o[-_]vypuske[-_](?:tsfa|cfa)?[-_]?(.+)$", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class GazprombankDocument:
    """Документ «Решение о выпуске ЦФА» из ``__NEXT_DATA__`` Газпромбанка."""

    document_id: str
    file_id: str | None
    code: str
    title: str
    file_name: str
    extension: str
    url: str
    created_at: datetime | None
    created_date: date | None
    size_text: str | None

    @property
    def display_title(self) -> str:
        """Название выпуска с кодом (код — часть ``external_id``)."""
        text = self.title or f"Решение о выпуске ЦФА {self.code}"
        if self.code.upper() not in text.upper():
            text = f"{text} ({self.code})"
        return text[:512]


def _text(value: Any) -> str | None:
    """Непустая строка источника без лишних пробелов (``None`` — пусто)."""
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def parse_next_data(html: str) -> dict[str, Any]:
    """Вытащить JSON ``__NEXT_DATA__`` из SSR-HTML страницы ЦФА Газпромбанка.

    :raises OisParseError: разметка изменилась или JSON не разбирается.
    """
    match = _NEXT_DATA_RE.search(html)
    if match is None:
        msg = f"Газпромбанк: в {GAZPROMBANK_CFA_URL} нет блока __NEXT_DATA__"
        raise OisParseError(msg)
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        msg = f"Газпромбанк: __NEXT_DATA__ не является JSON ({exc})"
        raise OisParseError(msg) from exc
    if not isinstance(payload, dict):
        msg = "Газпромбанк: __NEXT_DATA__ имеет неожиданный тип"
        raise OisParseError(msg)
    return payload


def _is_decision_item(item: Any) -> bool:
    """Элемент SSR-списка — документ «Решение о выпуске ЦФА» (не правила)."""
    if not isinstance(item, dict):
        return False
    extension = _text(item.get("extension"))
    if extension is None or extension.lower() not in DECISION_EXTENSIONS:
        return False
    name = _text(item.get("name")) or ""
    src = unquote(_text(item.get("src")) or "")
    haystack = f"{name} {src}".lower()
    return (
        bool(_DECISION_NAME_RE.search(name))
        or "reshenie-o-vypuske" in haystack
        or "решение о выпуске" in haystack
    )


def find_decision_items(page_props: Any) -> list[dict[str, Any]]:
    """Найти все элементы-решения в дереве ``pageProps`` (рекурсивно, без дублей)."""
    found: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            items = node.get("items")
            if isinstance(items, list):
                for item in items:
                    if not _is_decision_item(item):
                        continue
                    marker = (str(item.get("id") or ""), str(item.get("src") or ""))
                    if marker in seen:
                        continue
                    seen.add(marker)
                    found.append(item)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(page_props)
    return found


def issue_code(name: str | None, file_name: str | None, *, fallback: str) -> str:
    """Код выпуска из имени файла/названия: ``GPBF-365-16122026-00002``.

    Приоритет — имя файла: на витрине встречаются дубли подписи (разные
    решения с одинаковым ``name``), а в пути файла закодирован собственный
    код выпуска (`…GPBF_271_28102026_00002.7z`).
    """
    base = unquote(file_name or "").rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0]
    match = _CODE_FROM_FILE_RE.search(stem)
    if match is not None:
        code = re.sub(r"[_\s]+", "-", match.group(1)).strip("-")
        if code:
            return code[:128]
    if name:
        match = _CODE_FROM_NAME_RE.search(" ".join(name.split()))
        if match is not None:
            code = match.group(1).strip(" .;:")
            if code:
                return code[:128]
    cleanup = re.sub(r"[^A-Za-z0-9]+", "-", stem).strip("-")
    return (cleanup or fallback).upper()[:128]


def _parse_created_at(value: Any) -> tuple[datetime | None, date | None]:
    """``createdAt`` (``2026.12.15 13:42:02``, МСК) → ``(UTC-момент, дата МСК)``."""
    text = _text(value)
    if text is None:
        return None, None
    try:
        local = datetime.strptime(text, _CREATED_AT_FORMAT).replace(tzinfo=MOSCOW_TZ)
    except ValueError:
        return None, None
    return ensure_utc(local), local.date()


def _size_text(value: Any) -> str | None:
    """Размер файла из SSR (``4.2 Мб``) строкой — без float-арифметики."""
    size = as_dict(value)
    number = size.get("value")
    measurement = _text(size.get("measurement"))
    if number is None or measurement is None:
        return None
    return f"{number} {measurement}"


def document_from_item(item: dict[str, Any]) -> GazprombankDocument | None:
    """Элемент списка решений → :class:`GazprombankDocument` (``None`` — мусор)."""
    src = _text(item.get("src"))
    if src is None:
        return None
    file_name = unquote(src.rsplit("/", 1)[-1]) or "decision.7z"
    extension = (_text(item.get("extension")) or file_name.rsplit(".", 1)[-1]).lower()
    if extension not in DECISION_EXTENSIONS:
        return None
    document_id = _text(str(item.get("id") or "")) or _text(str(item.get("fileId") or ""))
    if document_id is None:
        document_id = hashlib.sha256(src.encode("utf-8")).hexdigest()[:12]
    name = _text(item.get("name"))
    code = issue_code(
        name,
        file_name,
        fallback=f"GPB-{document_id}",
    )
    created_at, created_date = _parse_created_at(item.get("createdAt"))
    file_id_raw = item.get("fileId")
    file_id = str(file_id_raw) if file_id_raw is not None else None
    url = urljoin(GAZPROMBANK_BASE_URL, src)
    return GazprombankDocument(
        document_id=document_id,
        file_id=file_id,
        code=code,
        title=name or f"Решение о выпуске ЦФА {code}",
        file_name=file_name,
        extension=extension,
        url=url,
        created_at=created_at,
        created_date=created_date,
        size_text=_size_text(item.get("size")),
    )


def parse_documents(html: str) -> tuple[GazprombankDocument, ...]:
    """Разобрать SSR-страницу Газпромбанка в документы решений (свежие первыми).

    :raises OisParseError: в HTML нет ``__NEXT_DATA__`` или он повреждён.
    """
    data = parse_next_data(html)
    props = as_dict(data.get("props"))
    initial = as_dict(props.get("initialProps"))
    page_props = initial.get("pageProps") if isinstance(initial.get("pageProps"), dict) else props
    chosen: dict[str, GazprombankDocument] = {}
    for item in find_decision_items(page_props):
        document = document_from_item(item)
        if document is None:
            continue
        current = chosen.get(document.code)
        if current is None or (document.created_at or datetime.min.replace(tzinfo=UTC)) >= (
            current.created_at or datetime.min.replace(tzinfo=UTC)
        ):
            chosen[document.code] = document
    return tuple(
        sorted(
            chosen.values(),
            key=lambda doc: (
                doc.created_at or datetime.min.replace(tzinfo=UTC),
                doc.document_id,
            ),
            reverse=True,
        )
    )


class GazprombankConnector(ArchiveDocumentConnector):
    """Каталог решений о выпуске ЦФА ОИС «Газпромбанк» (`gazprombank.ru`)."""

    ois_name: ClassVar[str] = "Газпромбанк"
    source: ClassVar[str] = "ois_gazprombank"
    slug: ClassVar[str] = "gazprombank"
    request_pause_seconds: ClassVar[float] = 0.5

    def parse_catalog(self, html: str) -> tuple[RawOisIssue, ...]:
        """Разобрать SSR-страницу в сырые выпуски (все документы доступны)."""
        return tuple(
            self._to_raw_issue(document, download=True) for document in parse_documents(html)
        )

    def catalog_payload(
        self,
        html: str,
        *,
        documents: tuple[GazprombankDocument, ...],
        document_limit: int,
    ) -> dict[str, object]:
        """Компактный снимок каталога для `raw_documents.raw_payload` (без HTML)."""
        raw = html.encode("utf-8")
        return {
            "source_url": GAZPROMBANK_CFA_URL,
            "content_kind": "html",
            "html_sha256": hashlib.sha256(raw).hexdigest(),
            "html_size_bytes": len(raw),
            "issues_total": len(documents),
            "document_limit": document_limit,
            "issues": [
                {
                    "external_id": document.code,
                    "title": document.display_title,
                    "document_url": document.url,
                    "document_kind": document.extension,
                    "created_at": (
                        document.created_at.isoformat() if document.created_at else None
                    ),
                    "created_date": (
                        document.created_date.isoformat() if document.created_date else None
                    ),
                }
                for document in documents
            ],
        }

    async def fetch_document_index(self) -> tuple[RawOisIssue, ...]:
        """Все выпуски каталога с адресами `.7z`, но без скачивания архивов.

        Нужно возобновляемой докачке PDF (`scripts.backfill_pdfs`): каталог —
        один HTTP-запрос, ``document_url`` есть у каждого выпуска, а архив
        скачивается только для выбранных записей.
        """
        html = await self._client.get_text(GAZPROMBANK_CFA_URL)
        return tuple(
            self._to_raw_issue(document, download=True) for document in parse_documents(html)
        )

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать весь каталог метаданных одним запросом; PDF — по лимиту.

        Каталог отдаётся целиком (все решения из ``__NEXT_DATA__``), а ссылки на
        тяжёлые ``.7z`` получают только первые ``limit`` свежих выпусков: для
        остальных ``pdf_url = None``, поэтому ``sync_ois_connector`` не качает
        архив и выпуск остаётся ``needs_extraction``. ``limit <= 0`` ограничен
        защитным пределом :data:`DEFAULT_DOCUMENT_LIMIT`.
        """
        html = await self._client.get_text(GAZPROMBANK_CFA_URL)
        documents = parse_documents(html)
        document_limit = limit if limit > 0 else DEFAULT_DOCUMENT_LIMIT
        issues = tuple(
            self._to_raw_issue(document, download=index < document_limit)
            for index, document in enumerate(documents)
        )
        raw = html.encode("utf-8")
        return OisCatalog(
            source_url=GAZPROMBANK_CFA_URL,
            payload=self.catalog_payload(
                html,
                documents=documents,
                document_limit=document_limit,
            ),
            issues=issues,
            raw_bytes=raw,
            raw_content_type=HTML_CONTENT_TYPE,
        )

    def _to_raw_issue(self, document: GazprombankDocument, *, download: bool) -> RawOisIssue:
        """Документ решения → DTO сырого выпуска (номинал/ставка — из PDF)."""
        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=document.code,
            title=document.display_title,
            source_url=GAZPROMBANK_CFA_URL,
            pdf_url=document.url if download else None,
            # Дата публикации решения из SSR — единственная опорная дата
            # каталога; фактическая дата размещения придёт из PDF.
            placement_date=document.created_date,
            payload={
                "code": document.code,
                "document_id": document.document_id,
                "file_id": document.file_id,
                "document_kind": document.extension,
                "file_name": document.file_name,
                "document_url": document.url,
                "created_at": document.created_at.isoformat() if document.created_at else None,
                "size": document.size_text,
                "downloaded": download,
            },
        )

    def document_source_url(self, issue: RawOisIssue) -> str:
        """Стабильный адрес документа из `raw_payload` (даже если PDF не качали)."""
        return str(issue.payload.get("document_url") or issue.pdf_url or "")

    async def _load_document_payload(self, issue: RawOisIssue) -> tuple[bytes, str, dict[str, Any]]:
        """Скачать архив и достать PDF решения в память (`.7z` не хранится)."""
        url = issue.pdf_url
        if not url:
            msg = f"{self.slug}: у выпуска {issue.external_id} нет адреса документа"
            raise ArchiveError(msg)
        await self._sleep_between_requests()
        data = await self._client.get_bytes(url)
        source_name = document_file_name(url, fallback=issue.external_id)
        lowered = url.split("?", 1)[0].lower()
        if is_7z_payload(data) or lowered.endswith(SEVENZ_SUFFIX):
            file_name, pdf_bytes = extract_pdf_from_7z(data)
            logger.info(
                "ois_7z_unpacked",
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
                    "archive_url": self.document_source_url(issue),
                    "archive_file_name": source_name,
                    "archive_size_bytes": len(data),
                    "unpacked_from_7z": True,
                },
            )
        if is_zip_payload(data) or lowered.endswith(".zip"):
            file_name, pdf_bytes = extract_pdf_from_zip(data)
            logger.info(
                "ois_gazprombank_zip_unpacked",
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
                    "archive_url": self.document_source_url(issue),
                    "archive_file_name": source_name,
                    "archive_size_bytes": len(data),
                    "unpacked_from_zip": True,
                },
            )
        if data.startswith(b"%PDF-"):
            return data, source_name, {}
        msg = f"{self.slug}: документ {url} не PDF и не архив"
        raise ArchiveError(msg)


__all__ = [
    "DECISION_EXTENSIONS",
    "DEFAULT_DOCUMENT_LIMIT",
    "FULL_CATALOG_LIMIT",
    "GAZPROMBANK_BASE_URL",
    "GAZPROMBANK_CFA_URL",
    "HTML_CONTENT_TYPE",
    "GazprombankConnector",
    "GazprombankDocument",
    "document_from_item",
    "find_decision_items",
    "issue_code",
    "parse_documents",
    "parse_next_data",
]
