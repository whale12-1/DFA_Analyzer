"""CLI возобновляемой докачки и разбора PDF выпусков (этап 7.3).

Запуск::

    cd backend; uv run python -m scripts.backfill_pdfs --ois gazprombank --limit 30
    cd backend; uv run python -m scripts.backfill_pdfs --ois gazprombank --limit 0 --all-pdfs

Зачем: у Газпромбанка 1007 решений, а `.7z`-архивы весят 4–5 МБ (≈4.5 ГБ).
Синк каталога создаёт все 1007 записей `dfa_issues` сразу, а PDF скачиваются
порциями. Эта команда:

* каталог берёт одним запросом (:meth:`BaseOisConnector.fetch_document_index`),
  архив `.7z` распаковывает **в памяти** (`ingestion.archive`) и на диск `.7z`
  не сохраняет;
* по умолчанию пропускает выпуски, у которых PDF уже скачан и разобран
  (``complete``/``needs_review`` с ``extracted_at``); ``--all-pdfs`` включает
  все выпуски каталога;
* фиксирует прогресс в БД после каждого выпуска (отдельная транзакция), поэтому
  ``Ctrl+C`` не теряет уже обработанные записи;
* ошибку сети/битого архива на одном выпуске логирует и продолжает прогон;
* печатает живой прогресс: ``[i/N] <external_id> -> complete/partial/failed (Xs)``.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.storage import FileStorage, get_file_storage
from db.models.issue import DfaIssue
from db.session import create_engine, create_session_factory, session_scope
from domain.types import DocumentUnavailableReason, ExtractionStatus, MarketSource
from extraction.service import extract_issue_document
from ingestion.archive import ArchiveError
from ingestion.http import MarketHttpClient
from ingestion.ois import BaseOisConnector, connector_types_for
from ingestion.ois.base import DocumentRef, RawOisIssue
from ingestion.ois.normalizer import normalize_and_upsert, normalize_raw_issue
from ingestion.raw import PDF_CONTENT_TYPE, find_raw_document
from ingestion.runs import SyncStepResult, run_sync_step

logger = structlog.get_logger(__name__)

#: Площадка по умолчанию (самый тяжёлый каталог — Газпромбанк).
DEFAULT_OIS = "gazprombank"
#: Сколько выпусков обрабатывать за прогон по умолчанию (``0`` — без лимита).
DEFAULT_LIMIT = 20
#: Размер пачки для промежуточной сводки (прогресс коммитится после каждого выпуска).
DEFAULT_BATCH_SIZE = 5

BackfillOutcome = Literal["complete", "partial", "failed"]
ProgressPrinter = Callable[[str], None]


@dataclass(frozen=True, slots=True)
class IssueState:
    """Текущее состояние выпуска в БД для решения «качать/пропустить»."""

    has_document: bool
    status: ExtractionStatus | None = None
    extracted_at: datetime | None = None
    unavailable_reason: DocumentUnavailableReason | None = None

    @property
    def parsed(self) -> bool:
        """PDF уже скачан и разобран (шаблон применён)."""
        return (
            self.has_document
            and self.extracted_at is not None
            and self.status
            in (
                ExtractionStatus.COMPLETE,
                ExtractionStatus.NEEDS_REVIEW,
            )
        )


@dataclass(frozen=True, slots=True)
class BackfillSummary:
    """Итог обработки выбранных выпусков."""

    total: int = 0
    complete: int = 0
    partial: int = 0
    failed: int = 0
    errors: tuple[str, ...] = ()

    def as_lines(self) -> list[str]:
        """Строки отчёта для консоли."""
        return [
            (
                f"обработано {self.total}: complete {self.complete}, "
                f"partial {self.partial}, failed {self.failed}"
            )
        ]


@dataclass(frozen=True, slots=True)
class BackfillReport:
    """Итог прогона `scripts.backfill_pdfs`."""

    summaries: tuple[BackfillSummary, ...]
    steps: tuple[SyncStepResult, ...]

    @property
    def ok(self) -> bool:
        """Все журнальные шаги завершились без фатальной ошибки."""
        return all(step.ok for step in self.steps)

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines: list[str] = []
        for summary in self.summaries:
            lines.extend(summary.as_lines())
        for step in self.steps:
            status = "ok" if step.ok else "FAILED"
            detail = f" - {step.error_message}" if step.error_message else ""
            lines.append(f"  [{status}] {step.source}: записей {step.records_processed}{detail}")
        return lines


def should_process(
    state: IssueState | None,
    *,
    all_pdfs: bool,
    retry_unavailable: bool = False,
) -> bool:
    """Нужно ли обрабатывать выпуск: пропуск разобранных и недоступных."""
    if all_pdfs:
        return True
    if state is None:
        return True
    if state.parsed:
        return False
    return retry_unavailable or state.unavailable_reason is None


def select_targets(
    catalog: Sequence[RawOisIssue],
    states: Mapping[str, IssueState],
    *,
    all_pdfs: bool,
    limit: int,
    since: date | None = None,
    until: date | None = None,
    retry_unavailable: bool = False,
) -> list[RawOisIssue]:
    """Отобрать выпуски для докачки (порядок каталога сохраняется)."""
    selected: list[RawOisIssue] = []
    for issue in catalog:
        day = issue.placement_date
        if since is not None and (day is None or day < since):
            continue
        if until is not None and (day is None or day > until):
            continue
        if not should_process(
            states.get(issue.external_id),
            all_pdfs=all_pdfs,
            retry_unavailable=retry_unavailable,
        ):
            continue
        selected.append(issue)
        if limit > 0 and len(selected) >= limit:
            break
    return selected


def outcome_for_status(status: ExtractionStatus | str | None) -> BackfillOutcome:
    """Статус разбора → прогресс-слово (`complete`/`partial`/`failed`)."""
    value = status.value if isinstance(status, ExtractionStatus) else status
    if value == ExtractionStatus.COMPLETE.value:
        return "complete"
    if value in (None, ExtractionStatus.FAILED.value):
        return "failed"
    return "partial"


def format_progress(
    index: int,
    total: int,
    external_id: str,
    outcome: BackfillOutcome,
    seconds: float,
) -> str:
    """Строка живого прогресса ``[i/N] <id> -> outcome (Xs)``."""
    return f"[{index}/{total}] {external_id} -> {outcome} ({seconds:.1f}s)"


async def run_backfill(
    targets: Sequence[RawOisIssue],
    process_one: Callable[[RawOisIssue], Awaitable[ExtractionStatus | str | None]],
    *,
    progress: ProgressPrinter = print,
    clock: Callable[[], float] = time.monotonic,
    batch_size: int = 0,
) -> BackfillSummary:
    """Обработать выборку: ошибка одного выпуска не останавливает остальные."""
    total = len(targets)
    complete = partial = failed = 0
    errors: list[str] = []
    for index, target in enumerate(targets, start=1):
        started = clock()
        try:
            status = await process_one(target)
            outcome = outcome_for_status(status)
            if outcome == "failed":
                errors.append(f"{target.external_id}: разбор не дал результата")
        except Exception as exc:  # один битый архив не должен ронять прогон
            outcome = "failed"
            errors.append(f"{target.external_id}: {type(exc).__name__}: {exc}"[:300])
            logger.warning(
                "backfill_issue_failed",
                external_id=target.external_id,
                error=type(exc).__name__,
                detail=str(exc)[:200],
            )
        elapsed = max(0.0, clock() - started)
        progress(format_progress(index, total, target.external_id, outcome, elapsed))
        if outcome == "complete":
            complete += 1
        elif outcome == "partial":
            partial += 1
        else:
            failed += 1
        if batch_size > 0 and (index % batch_size == 0 or index == total):
            progress(
                f"  пачка {max(1, index - batch_size + 1)}–{index}: "
                f"complete {complete}, partial {partial}, failed {failed}"
            )
    return BackfillSummary(
        total=total,
        complete=complete,
        partial=partial,
        failed=failed,
        errors=tuple(errors),
    )


async def _load_states(session: AsyncSession, ois_name: str) -> dict[str, IssueState]:
    """Состояние выпусков ОИС в БД (``external_id`` → :class:`IssueState`)."""
    rows = await session.execute(
        select(
            DfaIssue.external_id,
            DfaIssue.document_raw_id,
            DfaIssue.extraction_status,
            DfaIssue.extracted_at,
            DfaIssue.document_unavailable_reason,
        ).where(DfaIssue.ois_name == ois_name)
    )
    return {
        str(row.external_id): IssueState(
            has_document=row.document_raw_id is not None,
            status=row.extraction_status,
            extracted_at=row.extracted_at,
            unavailable_reason=row.document_unavailable_reason,
        )
        for row in rows
    }


def _archive_unavailable_reason(exc: ArchiveError) -> DocumentUnavailableReason:
    """Сопоставить ошибку распаковки архива с терминальной причиной недоступности."""
    detail = str(exc).lower()
    if "не pdf и не архив" in detail:
        return DocumentUnavailableReason.NOT_A_DOCUMENT
    if "нет адреса документа" in detail:
        return DocumentUnavailableReason.EMPTY_URL
    return DocumentUnavailableReason.EMPTY_ARCHIVE


async def _ensure_document(
    session: AsyncSession,
    storage: FileStorage,
    connector: BaseOisConnector,
    target: RawOisIssue,
) -> tuple[DocumentRef | None, DocumentUnavailableReason | None]:
    """Переиспользовать сохранённый PDF или скачать его через коннектор.

    Уже сохранённый в ``FileStorage`` PDF повторно не скачивается (в т.ч.
    ``.7z`` Газпромбанка); архив распаковывается в памяти коннектором.
    """
    existing = await find_raw_document(
        session,
        source=connector.source,
        external_id=target.external_id,
        content_type=PDF_CONTENT_TYPE,
    )
    if existing is not None and await storage.exists(existing.storage_path):
        return DocumentRef(existing.id, existing.sha256, reused=True), None
    if not target.pdf_url:
        return None, DocumentUnavailableReason.EMPTY_URL
    try:
        doc = await connector.fetch_document(session, storage, issue=target)
    except ArchiveError as exc:
        logger.warning(
            "backfill_document_archive_unavailable",
            ois=connector.slug,
            external_id=target.external_id,
            detail=str(exc)[:200],
        )
        return None, _archive_unavailable_reason(exc)
    if doc is not None:
        return doc, None
    return None, connector.last_unavailable_reason


async def _process_target(
    session: AsyncSession,
    storage: FileStorage,
    connector: BaseOisConnector,
    target: RawOisIssue,
    *,
    settings: Settings,
) -> ExtractionStatus:
    """Один выпуск: документ → нормализация (если новый) → разбор PDF."""
    issue = await session.scalar(
        select(DfaIssue).where(
            DfaIssue.ois_name == connector.ois_name,
            DfaIssue.external_id == target.external_id,
        )
    )
    document, unavailable_reason = await _ensure_document(session, storage, connector, target)
    if issue is None:
        normalized = normalize_raw_issue(
            target,
            assumed_key_rate_percent=settings.assumed_key_rate_percent,
        )
        document_ids = (
            {target.external_id: document.raw_document_id} if document is not None else {}
        )
        await normalize_and_upsert(
            session,
            ois_name=connector.ois_name,
            normalized=[normalized],
            document_ids=document_ids,
        )
        issue = await session.scalar(
            select(DfaIssue).where(
                DfaIssue.ois_name == connector.ois_name,
                DfaIssue.external_id == target.external_id,
            )
        )
        if issue is None:  # pragma: no cover - защита от рассинхронизации нормализатора
            return ExtractionStatus.FAILED
    elif document is not None and issue.document_raw_id is None:
        issue.document_raw_id = document.raw_document_id
        issue.document_unavailable_reason = None
    if issue.document_raw_id is None:
        if unavailable_reason is not None:
            issue.document_unavailable_reason = unavailable_reason
            await session.flush()
            return ExtractionStatus.NEEDS_EXTRACTION
        return ExtractionStatus.FAILED
    await session.flush()
    outcome = await extract_issue_document(
        session,
        storage,
        issue=issue,
        assumed_key_rate_percent=settings.assumed_key_rate_percent,
    )
    return outcome.status


async def run_backfill_pdfs(
    settings: Settings | None = None,
    *,
    ois: str = DEFAULT_OIS,
    limit: int = DEFAULT_LIMIT,
    batch_size: int = DEFAULT_BATCH_SIZE,
    all_pdfs: bool = False,
    retry_unavailable: bool = False,
    since: date | None = None,
    until: date | None = None,
    progress: ProgressPrinter = print,
) -> BackfillReport:
    """Возобновляемая докачка и разбор PDF выбранных площадок."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    slugs = tuple(part.strip() for part in ois.split(",") if part.strip())
    connector_types = connector_types_for(slugs)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    storage: FileStorage = get_file_storage(app_settings)
    client = MarketHttpClient.from_settings(app_settings)
    summaries: list[BackfillSummary] = []
    steps: list[SyncStepResult] = []

    try:
        async with client:
            for connector_type in connector_types:
                connector = connector_type(
                    client=client,
                    request_pause_seconds=app_settings.ois_request_pause_seconds,
                )

                async def backfill_step(
                    _session: AsyncSession,
                    connector: BaseOisConnector = connector,
                ) -> int:
                    catalog = await connector.fetch_document_index()
                    async with session_scope(factory) as session:
                        states = await _load_states(session, connector.ois_name)
                    targets = select_targets(
                        catalog,
                        states,
                        all_pdfs=all_pdfs,
                        limit=limit,
                        since=since,
                        until=until,
                        retry_unavailable=retry_unavailable,
                    )

                    async def process_one(target: RawOisIssue) -> ExtractionStatus:
                        # Отдельная транзакция на выпуск: Ctrl+C не теряет прогресс.
                        async with session_scope(factory) as session:
                            return await _process_target(
                                session,
                                storage,
                                connector,
                                target,
                                settings=app_settings,
                            )

                    summary = await run_backfill(
                        targets,
                        process_one,
                        progress=progress,
                        batch_size=batch_size,
                    )
                    summaries.append(summary)
                    return summary.total

                steps.append(
                    await run_sync_step(
                        factory,
                        source=MarketSource(connector.source),
                        action=backfill_step,
                    )
                )
    finally:
        await engine.dispose()

    report = BackfillReport(summaries=tuple(summaries), steps=tuple(steps))
    logger.info(
        "backfill_pdfs_finished",
        ois=ois,
        limit=limit,
        all_pdfs=all_pdfs,
        processed=sum(summary.total for summary in summaries),
        ok=report.ok,
    )
    return report


def _parse_date_arg(value: str) -> date:
    """Разобрать ``--since/--until YYYY-MM-DD`` (ошибка формата — понятный текст)."""
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        msg = f"ожидалась дата YYYY-MM-DD, получено {value!r}"
        raise argparse.ArgumentTypeError(msg) from exc


def main() -> None:
    """CLI: возобновляемая докачка/разбор PDF с живым прогрессом."""
    parser = argparse.ArgumentParser(
        description="Возобновляемая докачка и разбор PDF «Решений о выпуске» (DFA Analyzer)"
    )
    parser.add_argument(
        "--ois",
        default=DEFAULT_OIS,
        help=f"Слаги площадок через запятую (по умолчанию {DEFAULT_OIS})",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=(
            f"Сколько выпусков обработать за прогон (0 — без лимита, по умолчанию {DEFAULT_LIMIT})"
        ),
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=DEFAULT_BATCH_SIZE,
        help=(
            "Размер пачки для промежуточной сводки "
            f"(коммит прогресса — после каждого выпуска, по умолчанию {DEFAULT_BATCH_SIZE})"
        ),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--only-missing-pdf",
        action="store_true",
        help="Только выпуски без скачанного/разобранного PDF (поведение по умолчанию)",
    )
    mode.add_argument(
        "--all-pdfs",
        action="store_true",
        help="Обработать все выпуски каталога, включая уже разобранные",
    )
    parser.add_argument(
        "--retry-unavailable",
        action="store_true",
        help="Повторно проверить выпуски с уже зафиксированной причиной недоступности документа",
    )
    parser.add_argument("--since", type=_parse_date_arg, default=None, help="Дата с (YYYY-MM-DD)")
    parser.add_argument("--until", type=_parse_date_arg, default=None, help="Дата по (YYYY-MM-DD)")
    args = parser.parse_args()
    try:
        report = asyncio.run(
            run_backfill_pdfs(
                ois=str(args.ois),
                limit=max(0, args.limit),
                batch_size=max(1, args.batch_size),
                all_pdfs=bool(args.all_pdfs),
                retry_unavailable=bool(args.retry_unavailable),
                since=args.since,
                until=args.until,
            )
        )
    except ValueError as exc:
        raise SystemExit(f"Ошибка аргументов: {exc}") from exc
    print("Докачка PDF «Решений о выпуске» DFA Analyzer:")
    for line in report.as_lines():
        print(f"  - {line}")
    if not report.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
