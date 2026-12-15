"""CLI сверки и добора выпусков по агрегатору `цфа.рф` (`/api/baza.php`, 7.3).

Запуск::

    cd backend; uv run python -m scripts.sync_cfarf --dry-run
    cd backend; uv run python -m scripts.sync_cfarf --backfill --limit-pdfs 30

Что делает прогон:

1. скачивает все страницы «Базы выпусков ЦФА» (2411 записей по 15 площадкам)
   через проектный `MarketHttpClient` (дефолтный User-Agent получает 403);
2. сверяет записи с нашей `dfa_issues` по ссылке на решение, дате и эмитенту
   (``--dry-run`` — только таблица полноты по каждой площадке);
3. ``--backfill`` аккуратно добавляет отсутствующие в БД выпуски как
   ``CFARF-<порядковый номер>`` и (до ``--limit-pdfs``) скачивает их PDF
   решений. Уже существующие записи официальных коннекторов не перезаписываются.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import unquote, urlsplit

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.storage import FileStorage, get_file_storage
from core.time import now_utc
from db.models.issue import DfaIssue
from db.models.raw import RawDocument
from db.session import create_engine, create_session_factory, session_scope
from domain.types import MarketSource
from ingestion.aggregators.cfarf import (
    DEFAULT_PAUSE_SECONDS,
    DEFAULT_PER_PAGE,
    CfarfClient,
    CfarfRecord,
    CfarfSnapshot,
    ExistingDocumentLink,
    ExistingIssue,
    ReconcileReport,
    platform_ois_name,
    raw_issue_from_record,
    reconcile_records,
)
from ingestion.archive import ArchiveError, extract_pdf_from_zip
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.ois.normalizer import normalize_and_upsert, normalize_raw_issue
from ingestion.ois.registry import OIS_OPERATORS
from ingestion.raw import (
    SOURCE_CFARF,
    RawDocumentError,
    pdf_payload,
    store_raw_binary_document,
    validate_pdf_document,
)
from ingestion.runs import SyncStepResult, run_sync_step

logger = structlog.get_logger(__name__)

#: Сколько PDF решений максимум скачать за прогон (``0`` — не скачивать).
DEFAULT_PDF_LIMIT = 30


@dataclass(frozen=True, slots=True)
class CfarfSyncReport:
    """Итог прогона сверки/добора по `цфа.рф`."""

    snapshot: CfarfSnapshot | None
    reconcile: ReconcileReport | None
    backfilled: int = 0
    pdfs_downloaded: int = 0
    pdfs_errors: int = 0
    steps: tuple[SyncStepResult, ...] = ()
    dry_run: bool = False
    backfill: bool = False

    @property
    def ok(self) -> bool:
        """Запрос к агрегатору выполнен и журнальный шаг успешен."""
        if self.reconcile is None:
            return False
        return all(step.ok for step in self.steps)

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines: list[str] = []
        if self.snapshot is not None:
            lines.extend(self.snapshot.as_lines())
        if self.reconcile is not None:
            lines.extend(self.reconcile.as_lines())
        if self.backfill:
            lines.append(
                f"добор: добавлено выпусков {self.backfilled}, PDF скачано {self.pdfs_downloaded}, "
                f"ошибок PDF {self.pdfs_errors}"
            )
        elif not self.dry_run:
            lines.append("режим отчёта: в БД ничего не записано (для записи добавьте --backfill)")
        for step in self.steps:
            status = "ok" if step.ok else "FAILED"
            detail = f" - {step.error_message}" if step.error_message else ""
            lines.append(f"  [{status}] {step.source}: записей {step.records_processed}{detail}")
        return lines


@dataclass
class _BackfillCounters:
    """Счётчики добора (мутабельные, для замыкания шага)."""

    backfilled: int = 0
    pdfs_downloaded: int = 0
    pdfs_errors: int = 0
    pdf_budget: int = 0
    errors: list[str] = field(default_factory=list)


_SOURCE_TO_OIS: dict[str, str] = {operator.source: operator.ois_name for operator in OIS_OPERATORS}


async def load_existing_state(
    session: AsyncSession,
) -> tuple[list[ExistingIssue], list[ExistingDocumentLink]]:
    """Загрузить живые выпуски и ссылки на их PDF для сверки с `цфа.рф`."""
    issue_rows = await session.execute(
        select(
            DfaIssue.id,
            DfaIssue.ois_name,
            DfaIssue.external_id,
            DfaIssue.issuer_name,
            DfaIssue.placement_date,
            DfaIssue.maturity_date,
        ).where(DfaIssue.is_demo.is_(False))
    )
    issues = [
        ExistingIssue(
            issue_id=int(row.id),
            ois_name=str(row.ois_name),
            external_id=str(row.external_id),
            issuer_name=row.issuer_name,
            placement_date=row.placement_date,
            maturity_date=row.maturity_date,
        )
        for row in issue_rows
    ]
    document_rows = await session.execute(
        select(RawDocument.source, RawDocument.external_id, RawDocument.raw_payload).where(
            RawDocument.content_type == "application/pdf"
        )
    )
    links: list[ExistingDocumentLink] = []
    for source, external_id, payload in document_rows:
        ois_name = _SOURCE_TO_OIS.get(str(source))
        if ois_name is None and str(source) == SOURCE_CFARF and isinstance(payload, dict):
            platform = payload.get("cfarf_platform")
            if isinstance(platform, str) and platform.strip():
                ois_name = platform_ois_name(platform)
        if ois_name is None or not isinstance(payload, dict):
            continue
        for key in ("source_url", "archive_url", "document_url"):
            url = payload.get(key)
            if isinstance(url, str) and url.strip():
                links.append(
                    ExistingDocumentLink(
                        ois_name=ois_name,
                        external_id=str(external_id),
                        url=url,
                    )
                )
    return issues, links


def _decision_file_name(url: str) -> str:
    """Имя PDF из адреса решения (для ``raw_documents``)."""
    path = unquote(urlsplit(url).path)
    name = path.rsplit("/", 1)[-1].strip()
    return name or "decision.pdf"


async def _download_decision_pdf(
    session: AsyncSession,
    storage: FileStorage,
    client: MarketHttpClient,
    *,
    record: CfarfRecord,
    raw_issue_external_id: str,
    ois_name: str,
    counters: _BackfillCounters,
    pause_seconds: float,
) -> None:
    """Скачать PDF решения для добавленной записи (ошибка не роняет прогон)."""
    url = record.decision_url
    if counters.pdf_budget <= 0 or not url:
        return
    path = unquote(urlsplit(url).path).lower()
    if "/dfa/view/" in path:
        # Страница-просмотрщик Sber — HTML, а не PDF.
        return
    suffix = path.rsplit(".", 1)[-1] if "." in path.rsplit("/", 1)[-1] else ""
    if f".{suffix}" in {".7z", ".rar", ".doc", ".docx", ".sig", ".p7s"}:
        return
    counters.pdf_budget -= 1
    await asyncio.sleep(max(0.0, pause_seconds))
    try:
        data = await client.get_bytes(url)
        if data.startswith(b"PK\x03\x04"):
            _, data = extract_pdf_from_zip(data)
        digest = validate_pdf_document(data)
    except (ArchiveError, MarketHttpError, RawDocumentError) as exc:
        counters.pdfs_errors += 1
        counters.errors.append(f"{raw_issue_external_id}: {type(exc).__name__}: {exc}"[:300])
        logger.warning(
            "cfarf_pdf_download_failed",
            external_id=raw_issue_external_id,
            url=url,
            error=type(exc).__name__,
            detail=str(exc)[:200],
        )
        return
    payload = pdf_payload(
        source_url=url,
        file_name=_decision_file_name(url),
        sha256=digest,
        size_bytes=len(data),
    )
    payload["cfarf_platform"] = record.platform
    payload["cfarf_ordinal"] = record.ordinal
    document = await store_raw_binary_document(
        session,
        storage,
        source=SOURCE_CFARF,
        external_id=raw_issue_external_id,
        content_type="application/pdf",
        data=data,
        payload=payload,
        fetched_at=now_utc(),
    )
    issue = await session.scalar(
        select(DfaIssue).where(
            DfaIssue.ois_name == ois_name,
            DfaIssue.external_id == raw_issue_external_id,
        )
    )
    if issue is not None and issue.document_raw_id is None:
        issue.document_raw_id = document.id
    counters.pdfs_downloaded += 1


async def backfill_missing(
    session: AsyncSession,
    storage: FileStorage,
    client: MarketHttpClient,
    records: list[CfarfRecord] | tuple[CfarfRecord, ...],
    *,
    settings: Settings,
    limit_pdfs: int,
    pause_seconds: float,
) -> _BackfillCounters:
    """Добавить отсутствующие выпуски и скачать до ``limit_pdfs`` их PDF."""
    counters = _BackfillCounters(pdf_budget=max(0, limit_pdfs))
    ordered = sorted(records, key=lambda item: item.record_date or date.min, reverse=True)
    for record in ordered:
        raw_issue = raw_issue_from_record(record)
        normalized = normalize_raw_issue(
            raw_issue,
            assumed_key_rate_percent=settings.assumed_key_rate_percent,
        )
        report = await normalize_and_upsert(
            session,
            ois_name=raw_issue.ois_name,
            normalized=[normalized],
            document_ids={},
        )
        counters.backfilled += report.issues_created
        await session.flush()
        await _download_decision_pdf(
            session,
            storage,
            client,
            record=record,
            raw_issue_external_id=raw_issue.external_id,
            ois_name=raw_issue.ois_name,
            counters=counters,
            pause_seconds=pause_seconds,
        )
        # Добор возобновляемый: прогресс фиксируется после каждого выпуска.
        await session.commit()
    return counters


async def run_sync_cfarf(
    settings: Settings | None = None,
    *,
    dry_run: bool = False,
    backfill: bool = False,
    limit_pdfs: int = DEFAULT_PDF_LIMIT,
    per_page: int = DEFAULT_PER_PAGE,
    pause_seconds: float = DEFAULT_PAUSE_SECONDS,
) -> CfarfSyncReport:
    """Скачать базу `цфа.рф`, сверить с БД и (опционально) добрать пробелы."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    storage: FileStorage = get_file_storage(app_settings)
    client = MarketHttpClient.from_settings(app_settings)
    state: dict[str, Any] = {
        "snapshot": None,
        "reconcile": None,
        "counters": _BackfillCounters(pdf_budget=max(0, limit_pdfs)),
    }

    async def action(session: AsyncSession) -> int:
        snapshot = await CfarfClient(
            client,
            per_page=per_page,
            pause_seconds=pause_seconds,
        ).fetch_all()
        state["snapshot"] = snapshot
        issues, links = await load_existing_state(session)
        reconcile = reconcile_records(snapshot.records, issues, links)
        state["reconcile"] = reconcile
        if backfill and not dry_run:
            counters = await backfill_missing(
                session,
                storage,
                client,
                reconcile.missing_records,
                settings=app_settings,
                limit_pdfs=limit_pdfs,
                pause_seconds=pause_seconds,
            )
            state["counters"] = counters
        return len(snapshot.records)

    steps: list[SyncStepResult] = []
    try:
        async with client:
            if dry_run:
                async with session_scope(factory) as session:
                    await action(session)
            else:
                steps.append(await run_sync_step(factory, source=MarketSource.CFARF, action=action))
    finally:
        await engine.dispose()

    counters = state["counters"]
    report = CfarfSyncReport(
        snapshot=state["snapshot"],
        reconcile=state["reconcile"],
        backfilled=counters.backfilled,
        pdfs_downloaded=counters.pdfs_downloaded,
        pdfs_errors=counters.pdfs_errors,
        steps=tuple(steps),
        dry_run=dry_run,
        backfill=backfill and not dry_run,
    )
    logger.info(
        "sync_cfarf_finished",
        dry_run=dry_run,
        backfill=backfill,
        records=len(report.snapshot.records) if report.snapshot else 0,
        missing=report.reconcile.missing_total if report.reconcile else 0,
        backfilled=report.backfilled,
    )
    return report


def main() -> None:
    """CLI: сверка/добор выпусков по `цфа.рф` с печатью таблицы полноты."""
    parser = argparse.ArgumentParser(
        description="Сверка полноты нашей БД с агрегатором цфа.рф (и добор пробелов)"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Только отчёт: скачать базу и показать таблицу полноты, ничего не записывать",
    )
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="Добавить отсутствующие в БД выпуски (существующие не перезаписываются)",
    )
    parser.add_argument(
        "--limit-pdfs",
        type=int,
        default=DEFAULT_PDF_LIMIT,
        help=(
            "Сколько PDF решений максимум скачать при --backfill "
            f"(0 — не скачивать, по умолчанию {DEFAULT_PDF_LIMIT})"
        ),
    )
    args = parser.parse_args()
    report = asyncio.run(
        run_sync_cfarf(
            dry_run=bool(args.dry_run),
            backfill=bool(args.backfill),
            limit_pdfs=max(0, args.limit_pdfs),
        )
    )
    print("Сверка с агрегатором цфа.рф:")
    for line in report.as_lines():
        print(f"  - {line}")
    if not report.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
