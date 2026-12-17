"""Сервис ИИ-аудита финансовых отчётов эмитента (этап 5.2).

Конвейер:

1. **источник отчёта** — локальный PDF/текст, выписка ГИР БО или документ,
   скачанный коннектором: :func:`ingest_issuer_report` сохраняет файл в
   `FileStorage` и снимок метаданных в `raw_documents` (source
   ``issuer_report``). Один и тот же документ (SHA-256) повторно не пишется;
2. **вырезка разделов** — :func:`extract_report_fragments` читает PDF через
   `extraction.reader` (PyMuPDF изолирован там) и передаёт текст в домен
   `domain.audit.extract_risk_fragments` (аудиторское заключение, going
   concern, кредиты/ковенанты, связанные стороны, поручительства, события
   после отчётной даты);
3. **Ollama + строгая схема** — сообщения :func:`domain.audit.build_audit_messages`
   уходят в `POST /api/chat` (`format=json`), ответ валидируется
   :func:`domain.audit.parse_llm_audit` (цитаты сверяются с текстом);
4. **кэш по `(issuer_id, source_doc_hash, prompt_version)`** — успешный ответ
   сохраняется upsert-ом в `issuer_audits`; повторный запуск по тому же файлу
   читает результат из БД без вызова модели. Детерминированный fallback
   (`source="fallback"`) отдаётся клиенту с причиной и **не кэшируется**.

HTTP-специфика (404/422) живёт в роутере: сервис возвращает ``None`` для
несуществующего эмитента и бросает :class:`IssuerAuditUnavailableError` с
машинным кодом для 422.
"""

from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.config import Settings
from core.storage import FileStorage, StorageError, make_binary_storage_key
from core.time import moscow_today, now_utc
from db.models.audit import IssuerAudit
from db.models.issuer import Issuer
from db.models.raw import RawDocument
from domain.audit import (
    AI_AUDIT_PROMPT_VERSION,
    AuditFragmentSummary,
    AuditReportError,
    ExtractedFragment,
    IssuerAuditContent,
    audit_content_from_payload,
    build_audit_messages,
    build_fallback_audit,
    extract_risk_fragments,
    fragment_summaries,
    fragments_from_payload,
    parse_llm_audit,
)
from extraction.reader import PdfReader, PdfReaderError
from services.analyst import (
    FALLBACK_SOURCE,
    OLLAMA_SOURCE,
    OllamaClient,
    OllamaUnavailableError,
)

logger = structlog.get_logger(__name__)

__all__ = [
    "FALLBACK_AUDIT_MODEL_NAME",
    "GIRBO_EXCERPT_KIND",
    "ISSUER_REPORT_SOURCE",
    "LOCAL_PDF_KIND",
    "MAX_REPORT_BYTES",
    "PDF_MEDIA_TYPE",
    "IssuerAuditError",
    "IssuerAuditResult",
    "IssuerAuditUnavailableError",
    "IssuerAuditView",
    "IssuerDisclosureStatus",
    "IssuerReportDocument",
    "build_girbo_excerpt",
    "extract_report_fragments",
    "generate_issuer_audit",
    "ingest_issuer_report",
    "issuer_audit_is_current",
    "list_issuer_report_documents",
    "load_latest_report_document",
    "read_issuer_audit",
    "upload_issuer_report",
]

#: Источник снимка отчёта эмитента в `raw_documents.source`.
ISSUER_REPORT_SOURCE: Final = "issuer_report"
#: Тип источника «выписка из БФО ГИР БО» в `raw_documents.raw_payload.report_kind`.
GIRBO_EXCERPT_KIND: Final = "girbo_excerpt"
#: Тип источника «PDF отчёта, загруженный пользователем через UI/API».
LOCAL_PDF_KIND: Final = "local_pdf"
#: Источник проверки e-disclosure (совпадает с `ingestion.disclosure.SOURCE_EDISCLOSURE_SEARCH`).
EDISCLOSURE_SOURCE: Final = "edisclosure_search"
#: Имя детерминированного генератора аудита.
FALLBACK_AUDIT_MODEL_NAME: Final = "deterministic-audit-rules-v1"
#: Причина fallback-аудита, когда LLM отключена вызывающей стороной.
LLM_DISABLED_REASON: Final = "Генерация через Ollama отключена (use_llm=false)"
#: MIME-тип PDF-отчёта (остальные документы трактуются как UTF-8 текст).
PDF_MEDIA_TYPE: Final = "application/pdf"
#: Разумный предел размера отчёта (PDF/текст) — защита от гигантских файлов.
MAX_REPORT_BYTES: Final = 25 * 1024 * 1024


class IssuerAuditError(RuntimeError):
    """Базовая ошибка сервиса ИИ-аудита."""


class IssuerAuditUnavailableError(IssuerAuditError):
    """Аудит невозможен по данным: машинный код и пояснение для API (422)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class IssuerReportDocument:
    """Сохранённый исходный отчёт эмитента (метаданные без байтов)."""

    raw_document_id: int
    kind: str
    name: str
    period_key: str
    doc_hash: str
    media_type: str
    fetched_at: datetime
    storage_path: str


@dataclass(frozen=True, slots=True)
class IssuerDisclosureStatus:
    """Последняя проверка доступности раскрытия на e-disclosure (снимок Raw)."""

    checked: bool
    available: bool | None
    reason: str | None
    companies_found: int
    checked_at: datetime | None
    source_url: str | None


@dataclass(frozen=True, slots=True)
class IssuerAuditResult:
    """Аудит вместе с метаданными источника, модели и кэша."""

    issuer_id: int
    issuer_inn: str
    issuer_name: str
    content: IssuerAuditContent
    source: str
    model_name: str
    prompt_version: str
    source_kind: str
    source_name: str
    period_key: str
    source_doc_hash: str
    fragments: tuple[AuditFragmentSummary, ...]
    generation_ms: int
    created_at: datetime
    cached: bool
    fallback_reason: str | None = None
    #: Сохранённый аудит построен по другому документу/версии промпта.
    is_stale: bool = False


@dataclass(frozen=True, slots=True)
class IssuerAuditView:
    """Ответ «аудит эмитента»: состояние кэша, источники и проверка раскрытия."""

    issuer_id: int
    issuer_inn: str
    issuer_name: str
    source_doc_hash: str | None
    prompt_version: str
    report: IssuerAuditResult | None
    is_stale: bool
    sources: tuple[IssuerReportDocument, ...]
    disclosure: IssuerDisclosureStatus | None


def _elapsed_ms(started: float) -> int:
    """Прошедшие миллисекунды (не меньше нуля)."""
    return max(0, int((time.perf_counter() - started) * 1000))


def _issuer_name(issuer: Issuer) -> str:
    """Отображаемое имя эмитента."""
    return issuer.short_name or issuer.name


def _external_id(inn: str, kind: str) -> str:
    """Внешний идентификатор снимка отчёта в `raw_documents` для эмитента."""
    return f"inn:{inn}:{kind}"


def _document_from_row(row: RawDocument) -> IssuerReportDocument:
    """ORM-строка Raw → метаданные отчёта эмитента (мусор в JSONB игнорируется)."""
    payload: dict[str, Any] = row.raw_payload if isinstance(row.raw_payload, dict) else {}
    kind = payload.get("report_kind")
    name = payload.get("file_name")
    period = payload.get("period_key")
    return IssuerReportDocument(
        raw_document_id=row.id,
        kind=kind if isinstance(kind, str) and kind else "unknown",
        name=name if isinstance(name, str) and name else row.external_id,
        period_key=period if isinstance(period, str) and period else "unknown",
        doc_hash=row.sha256,
        media_type=row.content_type,
        fetched_at=row.fetched_at,
        storage_path=row.storage_path,
    )


async def list_issuer_report_documents(
    session: AsyncSession, issuer_inn: str, *, limit: int = 20
) -> tuple[IssuerReportDocument, ...]:
    """Сохранённые отчёты эмитента (новые первыми) — без чтения самих файлов."""
    statement = (
        select(RawDocument)
        .where(
            RawDocument.source == ISSUER_REPORT_SOURCE,
            RawDocument.external_id.like(f"inn:{issuer_inn}:%"),
        )
        .order_by(RawDocument.id.desc())
        .limit(limit)
    )
    rows = list((await session.scalars(statement)).all())
    return tuple(_document_from_row(row) for row in rows)


async def load_latest_report_document(
    session: AsyncSession, issuer: Issuer, *, raw_document_id: int | None = None
) -> IssuerReportDocument | None:
    """Последний (или указанный) отчёт эмитента из контура Raw."""
    if raw_document_id is not None:
        row = await session.get(RawDocument, raw_document_id)
        if row is None or row.source != ISSUER_REPORT_SOURCE:
            return None
        if not row.external_id.startswith(f"inn:{issuer.inn}:"):
            return None
        return _document_from_row(row)
    documents = await list_issuer_report_documents(session, issuer.inn, limit=1)
    return documents[0] if documents else None


async def ingest_issuer_report(
    session: AsyncSession,
    storage: FileStorage,
    issuer: Issuer,
    *,
    content: bytes,
    file_name: str,
    kind: str,
    period_key: str,
    media_type: str = PDF_MEDIA_TYPE,
    source_url: str | None = None,
    max_bytes: int = MAX_REPORT_BYTES,
) -> IssuerReportDocument:
    """Сохранить отчёт эмитента в FileStorage и Raw (идемпотентно по SHA-256)."""
    if not content:
        raise IssuerAuditUnavailableError("empty_report", "Пустой файл отчёта")
    if len(content) > max_bytes:
        raise IssuerAuditUnavailableError(
            "report_too_large", f"Отчёт больше лимита {max_bytes} байт"
        )
    if media_type == PDF_MEDIA_TYPE and not content.startswith(b"%PDF-"):
        raise IssuerAuditUnavailableError(
            "invalid_pdf", "Файл не является PDF (нет сигнатуры %PDF-)"
        )
    suffix = "pdf" if media_type == PDF_MEDIA_TYPE else "txt"
    storage_key = make_binary_storage_key(
        source=ISSUER_REPORT_SOURCE, payload=content, suffix=suffix
    )
    if not await storage.exists(storage_key):
        await storage.save(storage_key, content)
    digest = hashlib.sha256(content).hexdigest()
    external_id = _external_id(issuer.inn, kind)
    existing = await session.scalar(
        select(RawDocument).where(
            RawDocument.source == ISSUER_REPORT_SOURCE,
            RawDocument.external_id == external_id,
            RawDocument.sha256 == digest,
        )
    )
    if existing is not None:
        logger.debug("issuer_report_unchanged", inn=issuer.inn, kind=kind, sha256=digest[:12])
        return _document_from_row(existing)

    payload: dict[str, Any] = {
        "source_url": source_url or "",
        "content_kind": "pdf" if media_type == PDF_MEDIA_TYPE else "text",
        "file_name": file_name,
        "sha256": digest,
        "size_bytes": len(content),
        "issuer_inn": issuer.inn,
        "report_kind": kind,
        "period_key": period_key,
    }
    row = RawDocument(
        source=ISSUER_REPORT_SOURCE,
        external_id=external_id,
        sha256=digest,
        storage_path=storage_key,
        content_type=media_type,
        raw_payload=payload,
        fetched_at=now_utc(),
    )
    session.add(row)
    await session.flush()
    logger.info(
        "issuer_report_ingested",
        inn=issuer.inn,
        kind=kind,
        period=period_key,
        bytes=len(content),
    )
    return _document_from_row(row)


def _format_money(value: Decimal | None) -> str:
    """Сумма в рублях для текстовой выписки ГИР БО."""
    if value is None:
        return "не раскрыто"
    return f"{value:,.2f}".replace(",", " ")


def build_girbo_excerpt(issuer: Issuer) -> tuple[bytes, str] | None:
    """Текстовая выписка из загруженной БФО ГИР БО — источник аудита без PDF.

    Это **не** пояснения и не аудиторское заключение: выписка честно построена
    из строк баланса/ОФР, которые уже сохранены в `issuer_financials`, и прямо
    сообщает, что расшифровки и заключение аудитора в ГИР БО не раскрываются.
    """
    financials = sorted(issuer.financials, key=lambda item: item.year, reverse=True)
    if not financials:
        return None
    latest = financials[0]
    lines = [
        "Выписка из бухгалтерской (финансовой) отчётности, ГИР БО ФНС.",
        f"Эмитент: {_issuer_name(issuer)}; ИНН {issuer.inn}; ОГРН {issuer.ogrn or 'не указан'}.",
        f"Отчётный период: {latest.year} год.",
        f"Выручка (строка 2110): {_format_money(latest.revenue)} руб.",
        f"Чистая прибыль (строка 2400): {_format_money(latest.net_profit)} руб.",
        f"Кредиты и займы (строки 1410 + 1510): {_format_money(latest.total_debt)} руб.; "
        f"краткосрочные {_format_money(latest.short_term_debt)}, "
        f"долгосрочные {_format_money(latest.long_term_debt)} руб.",
        f"Проценты к уплате (строка 2330): {_format_money(latest.interest_expense)} руб.",
        f"Прибыль до налогообложения (строка 2300): {_format_money(latest.profit_before_tax)} руб.",
        f"Собственный капитал (строка 1300): {_format_money(latest.equity)} руб.",
        f"Денежные средства (строка 1250): {_format_money(latest.cash)} руб.",
        f"Дебиторская задолженность (строка 1230, расчёты с покупателями): "
        f"{_format_money(latest.receivables)} руб.",
    ]
    for item in financials[1:4]:
        lines.append(
            f"Сравнение, {item.year} год: выручка {_format_money(item.revenue)} руб., "
            f"кредиты и займы {_format_money(item.total_debt)} руб., "
            f"собственный капитал {_format_money(item.equity)} руб."
        )
    lines.append(
        "Примечания: расшифровки кредитов, ковенантов, операций со связанными "
        "сторонами, выданных поручительств, условных обязательств и событий после "
        "отчётной даты в выписке ГИР БО не раскрываются; аудиторское заключение "
        "в выписке отсутствует."
    )
    return "\n".join(lines).encode("utf-8"), str(latest.year)


def _girbo_excerpt_hash(issuer: Issuer) -> str | None:
    """SHA-256 выписки ГИР БО — тот же ключ кэша, что даст `ingest_issuer_report`."""
    excerpt = build_girbo_excerpt(issuer)
    if excerpt is None:
        return None
    data, _ = excerpt
    return hashlib.sha256(data).hexdigest()


async def _ensure_girbo_excerpt_document(
    session: AsyncSession, storage: FileStorage, issuer: Issuer
) -> IssuerReportDocument | None:
    """Построить и сохранить выписку ГИР БО на лету, если есть строки БФО.

    Выписка идемпотентна (SHA-256): повторный вызов переиспользует уже сохранённый
    `raw_documents`. Используется API и CLI, чтобы аудит запускался без ручного
    прогона `scripts.audit_issuers --from-girbo-excerpt`.
    """
    excerpt = build_girbo_excerpt(issuer)
    if excerpt is None:
        return None
    data, excerpt_period = excerpt
    document = await ingest_issuer_report(
        session,
        storage,
        issuer,
        content=data,
        file_name=f"girbo-excerpt-{excerpt_period}.txt",
        kind=GIRBO_EXCERPT_KIND,
        period_key=excerpt_period,
        media_type="text/plain",
    )
    logger.info(
        "issuer_audit_excerpt_autobuilt",
        issuer_id=issuer.id,
        period=excerpt_period,
        bytes=len(data),
    )
    return document


def extract_report_fragments(
    content: bytes, *, media_type: str = PDF_MEDIA_TYPE
) -> tuple[ExtractedFragment, ...]:
    """Извлечь из отчёта фрагменты целевых разделов (PDF или UTF-8 текст)."""
    if media_type == PDF_MEDIA_TYPE:
        try:
            document = PdfReader().read(content)
        except PdfReaderError as exc:
            raise IssuerAuditUnavailableError("invalid_pdf", str(exc)) from exc
        if document.is_scanned:
            raise IssuerAuditUnavailableError(
                "scanned_pdf",
                "PDF без текстового слоя: нужен текстовый отчёт или OCR",
            )
        pages = tuple((page.page_number, page.text) for page in document.pages)
    else:
        text = content.decode("utf-8", errors="replace").replace("\r\n", "\n")
        # Абзацы текстового отчёта — отдельные «страницы» для вырезки: иначе
        # один большой блок смешал бы аудиторское заключение и ковенанты.
        chunks = [chunk.strip() for chunk in text.split("\n\n") if chunk.strip()]
        if len(chunks) <= 1:
            chunks = [text.strip()] if text.strip() else []
        pages = tuple((index + 1, chunk) for index, chunk in enumerate(chunks))
    return extract_risk_fragments(pages)


async def _load_disclosure(session: AsyncSession, issuer_inn: str) -> IssuerDisclosureStatus | None:
    """Последняя проверка e-disclosure из снимка Raw (``None`` — не проверяли)."""
    statement = (
        select(RawDocument)
        .where(
            RawDocument.source == EDISCLOSURE_SOURCE,
            RawDocument.external_id == f"search:{issuer_inn}",
        )
        .order_by(RawDocument.id.desc())
        .limit(1)
    )
    row = await session.scalar(statement)
    if row is None:
        return None
    payload: dict[str, Any] = row.raw_payload if isinstance(row.raw_payload, dict) else {}
    document = payload.get("document")
    if not isinstance(document, dict):
        return None
    available = document.get("available")
    reason = document.get("reason")
    companies = document.get("companies")
    companies_found = document.get("companies_found")
    checked_raw = document.get("checked_at")
    checked_at = row.fetched_at
    if isinstance(checked_raw, str):
        try:
            checked_at = datetime.fromisoformat(checked_raw)
        except ValueError:
            checked_at = row.fetched_at
    source_url = document.get("source_url")
    return IssuerDisclosureStatus(
        checked=True,
        available=available if isinstance(available, bool) else None,
        reason=reason if isinstance(reason, str) else None,
        companies_found=(
            companies_found
            if isinstance(companies_found, int)
            else (len(companies) if isinstance(companies, list) else 0)
        ),
        checked_at=checked_at,
        source_url=source_url if isinstance(source_url, str) else None,
    )


async def _load_cached(
    session: AsyncSession,
    issuer_id: int,
    source_doc_hash: str,
    *,
    populate_existing: bool = False,
) -> IssuerAudit | None:
    """Сохранённый **Ollama**-аудит по тому же документу и версии промпта."""
    statement = (
        select(IssuerAudit)
        .where(
            IssuerAudit.issuer_id == issuer_id,
            IssuerAudit.source_doc_hash == source_doc_hash,
            IssuerAudit.prompt_version == AI_AUDIT_PROMPT_VERSION,
            IssuerAudit.source == OLLAMA_SOURCE,
        )
        .order_by(IssuerAudit.created_at.desc(), IssuerAudit.id.desc())
        .limit(1)
    )
    if populate_existing:
        statement = statement.execution_options(populate_existing=True)
    return await session.scalar(statement)


async def _load_latest_audit(session: AsyncSession, issuer_id: int) -> IssuerAudit | None:
    """Последний Ollama-аудит эмитента — только чтение кэша, без вызова модели."""
    statement = (
        select(IssuerAudit)
        .where(IssuerAudit.issuer_id == issuer_id, IssuerAudit.source == OLLAMA_SOURCE)
        .order_by(IssuerAudit.created_at.desc(), IssuerAudit.id.desc())
        .limit(1)
    )
    return await session.scalar(statement)


def _result_from_row(
    row: IssuerAudit, issuer: Issuer, *, cached: bool, is_stale: bool = False
) -> IssuerAuditResult | None:
    """ORM-строка кэша → результат сервиса (битая строка логируется и игнорируется)."""
    payload: dict[str, Any] = row.audit_json if isinstance(row.audit_json, dict) else {}
    report_payload = payload.get("report")
    if not isinstance(report_payload, dict):
        logger.warning("issuer_audit_cache_invalid", issuer_id=issuer.id, audit_id=row.id)
        return None
    try:
        content = audit_content_from_payload(report_payload)
    except AuditReportError as exc:
        logger.warning(
            "issuer_audit_cache_invalid",
            issuer_id=issuer.id,
            audit_id=row.id,
            error=str(exc),
        )
        return None
    return IssuerAuditResult(
        issuer_id=issuer.id,
        issuer_inn=issuer.inn,
        issuer_name=_issuer_name(issuer),
        content=content,
        source=row.source,
        model_name=row.model_name,
        prompt_version=row.prompt_version,
        source_kind=row.source_kind,
        source_name=row.source_name,
        period_key=row.period_key,
        source_doc_hash=row.source_doc_hash,
        fragments=fragments_from_payload(payload.get("fragments")),
        generation_ms=row.generation_ms,
        created_at=row.created_at,
        cached=cached,
        fallback_reason=None,
        is_stale=is_stale,
    )


def _fallback_result(
    issuer: Issuer,
    document: IssuerReportDocument,
    *,
    content: IssuerAuditContent,
    fragments: tuple[AuditFragmentSummary, ...],
    generation_ms: int,
    reason: str,
) -> IssuerAuditResult:
    """Детерминированный аудит: возвращается клиенту, но **не** кэшируется."""
    return IssuerAuditResult(
        issuer_id=issuer.id,
        issuer_inn=issuer.inn,
        issuer_name=_issuer_name(issuer),
        content=content,
        source=FALLBACK_SOURCE,
        model_name=FALLBACK_AUDIT_MODEL_NAME,
        prompt_version=AI_AUDIT_PROMPT_VERSION,
        source_kind=document.kind,
        source_name=document.name,
        period_key=document.period_key,
        source_doc_hash=document.doc_hash,
        fragments=fragments,
        generation_ms=generation_ms,
        created_at=now_utc(),
        cached=False,
        fallback_reason=reason,
        is_stale=False,
    )


def _view(
    issuer: Issuer,
    *,
    report: IssuerAuditResult | None,
    sources: tuple[IssuerReportDocument, ...],
    disclosure: IssuerDisclosureStatus | None,
    is_stale: bool,
) -> IssuerAuditView:
    """Собрать ответ сервиса (``report=None`` — аудита в кэше нет)."""
    current_hash = sources[0].doc_hash if sources else None
    return IssuerAuditView(
        issuer_id=issuer.id,
        issuer_inn=issuer.inn,
        issuer_name=_issuer_name(issuer),
        source_doc_hash=current_hash,
        prompt_version=AI_AUDIT_PROMPT_VERSION,
        report=report,
        is_stale=is_stale,
        sources=sources,
        disclosure=disclosure,
    )


def _document_is_stale(
    sources: tuple[IssuerReportDocument, ...], document: IssuerReportDocument
) -> bool:
    """Аудит по указанному документу устарел, если у эмитента уже есть более новый."""
    return bool(sources) and sources[0].doc_hash != document.doc_hash


async def _store_audit(
    session: AsyncSession,
    issuer: Issuer,
    document: IssuerReportDocument,
    *,
    content: IssuerAuditContent,
    fragments: tuple[AuditFragmentSummary, ...],
    model_name: str,
    generation_ms: int,
) -> IssuerAudit:
    """Сохранить успешный Ollama-аудит upsert-ом по ключу кэша."""
    report_payload = content.to_payload()
    payload: dict[str, Any] = {
        "report": report_payload,
        "fragments": [
            {"kind": item.kind, "page": item.page, "chars": item.chars} for item in fragments
        ],
        "sections": sorted({item.kind for item in fragments}),
    }
    created_at = now_utc()
    statement = (
        pg_insert(IssuerAudit)
        .values(
            issuer_id=issuer.id,
            source_kind=document.kind,
            source_name=document.name,
            period_key=document.period_key,
            source_doc_hash=document.doc_hash,
            prompt_version=AI_AUDIT_PROMPT_VERSION,
            source=OLLAMA_SOURCE,
            model_name=model_name,
            risk_level=content.risk_level,
            audit_json=payload,
            fragments_count=len(fragments),
            generation_ms=generation_ms,
            created_at=created_at,
        )
        .on_conflict_do_update(
            index_elements=["issuer_id", "source_doc_hash", "prompt_version"],
            set_={
                "source_kind": document.kind,
                "source_name": document.name,
                "period_key": document.period_key,
                "source": OLLAMA_SOURCE,
                "model_name": model_name,
                "risk_level": content.risk_level,
                "audit_json": payload,
                "fragments_count": len(fragments),
                "generation_ms": generation_ms,
                "created_at": created_at,
            },
        )
    )
    await session.execute(statement)
    row = await _load_cached(session, issuer.id, document.doc_hash, populate_existing=True)
    if row is None:  # pragma: no cover - upsert всегда оставляет строку
        raise RuntimeError("Не удалось сохранить аудит эмитента: строка не найдена")
    return row


async def _load_issuer(session: AsyncSession, issuer_id: int) -> Issuer | None:
    """Загрузить эмитента вместе с отчётностью (для выписки ГИР БО)."""
    statement = (
        select(Issuer)
        .where(Issuer.id == issuer_id)
        .options(selectinload(Issuer.financials))
        .execution_options(populate_existing=True)
    )
    return await session.scalar(statement)


async def _view_for_issuer(session: AsyncSession, issuer: Issuer) -> IssuerAuditView:
    """Ответ по эмитенту из текущего состояния БД (источники + последний аудит)."""
    sources = await list_issuer_report_documents(session, issuer.inn)
    disclosure = await _load_disclosure(session, issuer.inn)
    row = await _load_latest_audit(session, issuer.id)
    if row is None:
        return _view(issuer, report=None, sources=sources, disclosure=disclosure, is_stale=False)
    current_hash = sources[0].doc_hash if sources else None
    is_stale = row.source_doc_hash != current_hash or row.prompt_version != AI_AUDIT_PROMPT_VERSION
    report = _result_from_row(row, issuer, cached=True, is_stale=is_stale)
    if report is None:
        return _view(issuer, report=None, sources=sources, disclosure=disclosure, is_stale=False)
    return _view(issuer, report=report, sources=sources, disclosure=disclosure, is_stale=is_stale)


async def read_issuer_audit(session: AsyncSession, issuer_id: int) -> IssuerAuditView | None:
    """Аудит эмитента **только из кэша** — модель не вызывается (``None`` — 404)."""
    issuer = await _load_issuer(session, issuer_id)
    if issuer is None:
        return None
    return await _view_for_issuer(session, issuer)


_UPLOAD_YEAR_RE: Final = re.compile(r"(?:19|20)\d{2}")


def _upload_period_key(file_name: str | None, period_key: str | None) -> str:
    """Отчётный период загруженного файла: явный, год из имени файла или текущий (МСК)."""
    if period_key:
        return period_key
    if file_name:
        match = _UPLOAD_YEAR_RE.search(file_name)
        if match is not None:
            return match.group(0)
    return str(moscow_today().year)


async def upload_issuer_report(
    session: AsyncSession,
    storage: FileStorage,
    issuer_id: int,
    *,
    content: bytes,
    file_name: str,
    period_key: str | None = None,
    max_bytes: int = MAX_REPORT_BYTES,
) -> IssuerAuditView | None:
    """Загрузить PDF отчёта эмитента для ИИ-аудита (``None`` — эмитент не найден).

    Документ сохраняется в `FileStorage` и контур Raw (`raw_documents`, source
    ``issuer_report``, kind ``local_pdf``) идемпотентно по SHA-256: повторная
    загрузка того же файла не создаёт дублей. Генерация аудита здесь **не**
    запускается (модель вызывается только явным действием
    `POST /api/v1/issuers/{issuer_id}/audit/generate`): возвращается свежее
    состояние кэша, где `is_stale=true` означает, что сохранённый аудит построен
    по другому документу и его нужно перегенерировать.

    Ошибки данных (пустой файл, превышение лимита, не PDF) поднимаются как
    :class:`IssuerAuditUnavailableError` с машинным кодом — HTTP-статус (400/415/422)
    выбирает роутер.
    """
    issuer = await _load_issuer(session, issuer_id)
    if issuer is None:
        return None
    period = _upload_period_key(file_name, period_key)
    document = await ingest_issuer_report(
        session,
        storage,
        issuer,
        content=content,
        file_name=file_name or f"report-{period}.pdf",
        kind=LOCAL_PDF_KIND,
        period_key=period,
        media_type=PDF_MEDIA_TYPE,
        max_bytes=max_bytes,
    )
    await session.commit()
    logger.info(
        "issuer_report_uploaded",
        issuer_id=issuer.id,
        inn=issuer.inn,
        period=document.period_key,
        bytes=len(content),
        sha256=document.doc_hash[:12],
    )
    return await _view_for_issuer(session, issuer)


async def issuer_audit_is_current(session: AsyncSession, issuer: Issuer) -> bool | None:
    """Есть ли актуальный Ollama-аудит текущего источника (``None`` — источника нет).

    Нужен пакетному CLI для ``--skip-cached``: проверяет кэш по ключу
    ``(issuer_id, source_doc_hash, prompt_version)`` без вызова модели и без записи
    в БД. Источник — последний сохранённый отчёт или (если отчёта нет) вычисляемая
    на лету выписка ГИР БО. Эмитент должен быть загружен вместе с `financials`.
    """
    document = await load_latest_report_document(session, issuer)
    doc_hash = document.doc_hash if document is not None else _girbo_excerpt_hash(issuer)
    if doc_hash is None:
        return None
    row = await _load_cached(session, issuer.id, doc_hash)
    return row is not None


async def generate_issuer_audit(
    session: AsyncSession,
    settings: Settings,
    storage: FileStorage,
    issuer_id: int,
    *,
    raw_document_id: int | None = None,
    use_llm: bool = True,
    force: bool = False,
    allow_girbo_excerpt: bool = True,
    client: OllamaClient | None = None,
) -> IssuerAuditView | None:
    """Сгенерировать ИИ-аудит отчёта эмитента (``None`` — эмитент не найден).

    Порядок выбора источника (работает и в API, и в CLI):

    1. указанный ``raw_document_id`` или последний загруженный отчёт эмитента;
    2. если отчёта нет, но в `issuer_financials` есть БФО ГИР БО и
       ``allow_girbo_excerpt=True`` — выписка строится и сохраняется **на лету**;
    3. если нет ни отчёта, ни строк ГИР БО — 422 с понятным сообщением.

    ``force=False`` возвращает актуальный Ollama-аудит по тому же документу из
    кэша без вызова модели, ``force=True`` перегенерирует и перезапишет строку.
    Fallback-аудит (модель недоступна/``use_llm=False``) клиенту отдаётся, но в
    `issuer_audits` не пишется.
    """
    issuer = await _load_issuer(session, issuer_id)
    if issuer is None:
        return None
    document = await load_latest_report_document(session, issuer, raw_document_id=raw_document_id)
    if document is None and raw_document_id is None and allow_girbo_excerpt:
        # Отчёта нет, но есть загруженная БФО ГИР БО: строим выписку на лету и
        # сохраняем её источником (идемпотентно), чтобы аудит запускался из API
        # без предварительного прогона CLI.
        document = await _ensure_girbo_excerpt_document(session, storage, issuer)
        if document is not None:
            await session.commit()
    if document is None:
        raise IssuerAuditUnavailableError(
            "report_not_found",
            (
                "Нет загруженного отчёта и данных ГИР БО — для банков и части "
                "эмитентов отчётность нужно загрузить отдельно."
            ),
        )
    try:
        raw_content = await storage.read(document.storage_path)
    except StorageError as exc:
        raise IssuerAuditUnavailableError(
            "report_content_missing",
            f"Файл отчёта не найден в FileStorage: {document.storage_path}",
        ) from exc
    fragments = extract_report_fragments(raw_content, media_type=document.media_type)
    if not fragments:
        raise IssuerAuditUnavailableError(
            "no_risk_sections",
            "В отчёте не найдено ни одного раздела, релевантного кредитному риску",
        )
    summaries = fragment_summaries(fragments)

    if use_llm and not force:
        cached_row = await _load_cached(session, issuer.id, document.doc_hash)
        if cached_row is not None:
            cached_report = _result_from_row(cached_row, issuer, cached=True)
            if cached_report is not None:
                sources = await list_issuer_report_documents(session, issuer.inn)
                disclosure = await _load_disclosure(session, issuer.inn)
                return _view(
                    issuer,
                    report=cached_report,
                    sources=sources,
                    disclosure=disclosure,
                    is_stale=_document_is_stale(sources, document),
                )

    started = time.perf_counter()
    if not use_llm:
        reason = LLM_DISABLED_REASON
        report = _fallback_result(
            issuer,
            document,
            content=build_fallback_audit(fragments, reason=reason),
            fragments=summaries,
            generation_ms=_elapsed_ms(started),
            reason=reason,
        )
        logger.info(
            "issuer_audit_fallback",
            issuer_id=issuer.id,
            reason=reason,
            generation_ms=report.generation_ms,
        )
        sources = await list_issuer_report_documents(session, issuer.inn)
        disclosure = await _load_disclosure(session, issuer.inn)
        return _view(
            issuer,
            report=report,
            sources=sources,
            disclosure=disclosure,
            is_stale=_document_is_stale(sources, document),
        )

    ollama = client or OllamaClient(settings)
    try:
        raw, resolved_model = await ollama.chat(
            build_audit_messages(
                issuer_name=_issuer_name(issuer),
                issuer_inn=issuer.inn,
                period_key=document.period_key,
                fragments=fragments,
            )
        )
        audit = parse_llm_audit(raw, fragments=fragments)
    except (OllamaUnavailableError, AuditReportError) as exc:
        logger.warning("issuer_audit_llm_fallback", issuer_id=issuer.id, error=str(exc))
        reason = str(exc) or exc.__class__.__name__
        report = _fallback_result(
            issuer,
            document,
            content=build_fallback_audit(fragments, reason=reason),
            fragments=summaries,
            generation_ms=_elapsed_ms(started),
            reason=reason,
        )
        sources = await list_issuer_report_documents(session, issuer.inn)
        disclosure = await _load_disclosure(session, issuer.inn)
        return _view(
            issuer,
            report=report,
            sources=sources,
            disclosure=disclosure,
            is_stale=_document_is_stale(sources, document),
        )

    generation_ms = _elapsed_ms(started)
    row = await _store_audit(
        session,
        issuer,
        document,
        content=audit,
        fragments=summaries,
        model_name=resolved_model,
        generation_ms=generation_ms,
    )
    await session.commit()
    logger.info(
        "issuer_audit_generated",
        issuer_id=issuer.id,
        source=row.source,
        model=row.model_name,
        risk_level=row.risk_level,
        fragments=row.fragments_count,
        generation_ms=row.generation_ms,
    )
    stored_report = _result_from_row(row, issuer, cached=False)
    if stored_report is None:  # pragma: no cover - только что сохранённая строка валидна
        raise RuntimeError("Сохранённый аудит не прошёл валидацию")
    sources = await list_issuer_report_documents(session, issuer.inn)
    disclosure = await _load_disclosure(session, issuer.inn)
    return _view(
        issuer,
        report=stored_report,
        sources=sources,
        disclosure=disclosure,
        is_stale=_document_is_stale(sources, document),
    )
