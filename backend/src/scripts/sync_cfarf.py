"""CLI сверки и добора выпусков и документов по агрегатору `цфа.рф` (`/api/baza.php`).

Запуск::

    cd backend; uv run python -m scripts.sync_cfarf --dry-run
    cd backend; uv run python -m scripts.sync_cfarf --backfill --limit-pdfs 30
    cd backend; uv run python -m scripts.sync_cfarf --backfill --limit-pdfs 0

Что делает прогон:

1. скачивает все страницы «Базы выпусков ЦФА» через проектный
   :class:`ingestion.http.MarketHttpClient` (дефолтный UA получает 403);
2. сверяет записи с нашей ``dfa_issues`` по ссылке на решение, дате и эмитенту
   (``--dry-run`` — только таблица полноты по каждой площадке);
3. ``--backfill`` добавляет отсутствующие в БД выпуски как ``CFARF-<номер>``
   (существующие записи официальных коннекторов не перезаписываются) **и**
   добирает отсутствующие документы (PDF/DOCX/ZIP) для новых и уже существующих
   ``CFARF-*`` без ``document_raw_id`` через резолверы Сбера и Токеона с ранней
   отсечкой заведомо недоступных ссылок; ``--limit-pdfs 0`` снимает лимит.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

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
from domain.types import DocumentUnavailableReason, MarketSource
from ingestion.aggregators.cfarf import (
    DEFAULT_PAUSE_SECONDS,
    DEFAULT_PER_PAGE,
    CfarfClient,
    CfarfRecord,
    CfarfSnapshot,
    ExistingDocumentLink,
    ExistingIssue,
    ReconcileReport,
    cfarf_external_id,
    platform_ois_name,
    raw_issue_from_record,
    reconcile_records,
)
from ingestion.aggregators.cfarf_dedup import DedupReport, deduplicate_cfarf_issues
from ingestion.aggregators.cfarf_documents import TEXT_CONTENT_TYPE, CfarfDocumentFetcher
from ingestion.aggregators.cfarf_links import (
    SkipReason,
    classify_decision_url,
    skip_reason_for,
)
from ingestion.http import MarketHttpClient
from ingestion.ois.normalizer import normalize_and_upsert, normalize_raw_issue
from ingestion.ois.registry import OIS_OPERATORS
from ingestion.raw import (
    DOCX_CONTENT_TYPE,
    PDF_CONTENT_TYPE,
    SOURCE_CFARF,
    store_raw_binary_document,
)
from ingestion.runs import SyncStepResult, run_sync_step

logger = structlog.get_logger(__name__)

#: Сколько сетевых попыток загрузки документов максимум за прогон (``0`` — без лимита).
DEFAULT_PDF_LIMIT = 30
#: Поддерживаемые MIME-типы документов решений в ``raw_documents``.
_DOCUMENT_CONTENT_TYPES = (PDF_CONTENT_TYPE, DOCX_CONTENT_TYPE, TEXT_CONTENT_TYPE)


@dataclass(frozen=True, slots=True)
class CfarfSyncReport:
    """Итог прогона сверки/добора по `цфа.рф`."""

    snapshot: CfarfSnapshot | None
    reconcile: ReconcileReport | None
    backfilled: int = 0
    docs_candidates: int = 0
    docs_reused: int = 0
    pdfs_downloaded: int = 0
    docx_downloaded: int = 0
    txt_downloaded: int = 0
    dedup_deleted: int = 0
    pdfs_errors: int = 0
    skipped_by_reason: tuple[tuple[str, int], ...] = ()
    steps: tuple[SyncStepResult, ...] = ()
    dry_run: bool = False
    backfill: bool = False

    @property
    def ok(self) -> bool:
        """Запрос к агрегатору выполнен и журнальный шаг успешен."""
        if self.reconcile is None:
            return False
        return all(step.ok for step in self.steps)

    @property
    def skipped_total(self) -> int:
        """Суммарное число пропущенных ссылок по всем причинам."""
        return sum(count for _, count in self.skipped_by_reason)

    @property
    def skipped_dict(self) -> dict[str, int]:
        """Причины пропусков в виде словаря ``reason -> count``."""
        return dict(self.skipped_by_reason)

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines: list[str] = []
        if self.snapshot is not None:
            lines.extend(self.snapshot.as_lines())
        if self.reconcile is not None:
            lines.extend(self.reconcile.as_lines())
        if self.backfill:
            pdf_only = max(0, self.pdfs_downloaded - self.docx_downloaded - self.txt_downloaded)
            lines.append(
                f"добор: новых выпусков {self.backfilled}, кандидатов на документ "
                f"{self.docs_candidates}, скачано {self.pdfs_downloaded} "
                f"(PDF {pdf_only}, DOCX {self.docx_downloaded}, TXT {self.txt_downloaded}), "
                f"переиспользовано {self.docs_reused}, дедуп удалил {self.dedup_deleted}, "
                f"пропущено {self.skipped_total}, ошибок {self.pdfs_errors}"
            )
            if self.skipped_by_reason:
                reasons = ", ".join(f"{name}={count}" for name, count in self.skipped_by_reason)
                lines.append(f"пропуски по причинам: {reasons}")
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
    docs_candidates: int = 0
    docs_reused: int = 0
    pdfs_downloaded: int = 0
    docx_downloaded: int = 0
    txt_downloaded: int = 0
    dedup_deleted: int = 0
    pdfs_errors: int = 0
    http_attempts: int = 0
    skipped: Counter[str] = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)

    def record_skip(self, reason: SkipReason) -> None:
        """Увеличить счётчик детерминированного пропуска."""
        self.skipped[reason.value] += 1

    def skipped_items(self) -> tuple[tuple[str, int], ...]:
        """Упорядоченный список причин пропусков (сначала самые частые)."""
        return tuple(sorted(self.skipped.items(), key=lambda pair: (-pair[1], pair[0])))


_SOURCE_TO_OIS: dict[str, str] = {operator.source: operator.ois_name for operator in OIS_OPERATORS}


async def load_existing_state(
    session: AsyncSession,
) -> tuple[list[ExistingIssue], list[ExistingDocumentLink]]:
    """Загрузить живые выпуски и ссылки на их PDF/DOCX для сверки с `цфа.рф`."""
    issue_rows = await session.execute(
        select(
            DfaIssue.id,
            DfaIssue.ois_name,
            DfaIssue.external_id,
            DfaIssue.issuer_name,
            DfaIssue.placement_date,
            DfaIssue.maturity_date,
            DfaIssue.coupon_rate,
            DfaIssue.floater_spread,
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
            coupon_rate=row.coupon_rate,
            floater_spread=row.floater_spread,
        )
        for row in issue_rows
    ]
    document_rows = await session.execute(
        select(RawDocument.source, RawDocument.external_id, RawDocument.raw_payload).where(
            RawDocument.content_type.in_(_DOCUMENT_CONTENT_TYPES)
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
        for key in ("source_url", "resolved_url", "archive_url", "document_url"):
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


async def load_existing_cfarf_without_doc(
    session: AsyncSession,
    *,
    retry_unavailable: bool = False,
) -> dict[tuple[str, str], int]:
    """Существующие живые выпуски ``CFARF-*`` без привязанного документа в БД.

    По умолчанию выпуски с уже зафиксированной терминальной причиной
    недоступности документа (``document_unavailable_reason IS NOT NULL``)
    пропускаются, чтобы повторные прогоны не тратили HTTP-бюджет ``--limit-pdfs``.
    """
    statement = select(DfaIssue.id, DfaIssue.ois_name, DfaIssue.external_id).where(
        DfaIssue.is_demo.is_(False),
        DfaIssue.external_id.like("CFARF-%"),
        DfaIssue.document_raw_id.is_(None),
    )
    if not retry_unavailable:
        statement = statement.where(DfaIssue.document_unavailable_reason.is_(None))
    rows = await session.execute(statement)
    return {(str(row.ois_name), str(row.external_id)): int(row.id) for row in rows}


def select_document_targets(
    snapshot_records: Sequence[CfarfRecord],
    *,
    created_keys: set[tuple[str, str]],
    existing_without_doc: Mapping[tuple[str, str], int],
) -> list[tuple[CfarfRecord, str]]:
    """Отобрать записи ``цфа.рф`` для добора документов (новые + существующие ``CFARF-*``).

    Сопоставление идёт строго по естественному ключу ``(ois_name, CFARF-<номер>)``,
    поэтому дубли не создаются и чужие выпуски официальных ОИС не затрагиваются.
    """
    wanted = created_keys | set(existing_without_doc)
    targets: list[tuple[CfarfRecord, str]] = []
    seen: set[tuple[str, str]] = set()
    ordered = sorted(snapshot_records, key=lambda item: item.record_date or date.min, reverse=True)
    for record in ordered:
        external_id = cfarf_external_id(record)
        key = (record.ois_name, external_id)
        if key not in wanted or key in seen:
            continue
        seen.add(key)
        targets.append((record, external_id))
    return targets


async def _find_reusable_cfarf_document(
    session: AsyncSession,
    storage: FileStorage,
    *,
    external_id: str,
) -> RawDocument | None:
    """Найти уже сохранённый PDF/DOCX ``cfarf`` в Raw + ``FileStorage``."""
    statement = (
        select(RawDocument)
        .where(
            RawDocument.source == SOURCE_CFARF,
            RawDocument.external_id == external_id,
            RawDocument.content_type.in_(_DOCUMENT_CONTENT_TYPES),
        )
        .order_by(RawDocument.id.desc())
        .limit(1)
    )
    existing = await session.scalar(statement)
    if existing is not None and await storage.exists(existing.storage_path):
        return existing
    return None


async def _attach_document_if_empty(
    session: AsyncSession,
    *,
    ois_name: str,
    external_id: str,
    document_id: int,
) -> None:
    """Привязать ``raw_documents.id`` к выпуску, не перезаписывая существующий."""
    issue = await session.scalar(
        select(DfaIssue).where(
            DfaIssue.ois_name == ois_name,
            DfaIssue.external_id == external_id,
        )
    )
    if issue is not None and issue.document_raw_id is None:
        issue.document_raw_id = document_id
        issue.document_unavailable_reason = None


async def _mark_document_unavailable(
    session: AsyncSession,
    *,
    ois_name: str,
    external_id: str,
    reason: SkipReason,
) -> None:
    """Зафиксировать терминальную причину недоступности документа (если его нет)."""
    issue = await session.scalar(
        select(DfaIssue).where(
            DfaIssue.ois_name == ois_name,
            DfaIssue.external_id == external_id,
        )
    )
    if issue is not None and issue.document_raw_id is None:
        issue.document_unavailable_reason = DocumentUnavailableReason(reason.value)


async def backfill_missing(
    session: AsyncSession,
    storage: FileStorage,
    client: MarketHttpClient,
    records: Sequence[CfarfRecord],
    *,
    settings: Settings,
    limit_pdfs: int | None,
    pause_seconds: float,
    all_records: Sequence[CfarfRecord] | None = None,
    existing_without_doc: Mapping[tuple[str, str], int] | None = None,
    download_pdfs: bool = True,
    fetcher: CfarfDocumentFetcher | None = None,
) -> _BackfillCounters:
    """Добавить отсутствующие выпуски и добрать документы для новых и существующих ``CFARF-*``.

    :param limit_pdfs: максимум сетевых попыток загрузки документов;
        ``0`` или ``None`` снимают ограничение (полный добор).
    :param download_pdfs: ``False`` отключает загрузку документов (``--no-pdfs``).
    """
    counters = _BackfillCounters()
    created_keys: set[tuple[str, str]] = set()
    ordered_missing = sorted(records, key=lambda item: item.record_date or date.min, reverse=True)
    for record in ordered_missing:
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
        created_keys.add((raw_issue.ois_name, raw_issue.external_id))
        await session.commit()

    snapshot_pool = all_records if all_records is not None else records
    targets = select_document_targets(
        snapshot_pool,
        created_keys=created_keys,
        existing_without_doc=existing_without_doc or {},
    )
    counters.docs_candidates = len(targets)
    if not download_pdfs or not targets:
        return counters

    bounded_limit = limit_pdfs if (limit_pdfs is not None and limit_pdfs > 0) else None
    doc_fetcher = fetcher or CfarfDocumentFetcher(client, pause_seconds=pause_seconds)

    for record, external_id in targets:
        reusable = await _find_reusable_cfarf_document(
            session,
            storage,
            external_id=external_id,
        )
        if reusable is not None:
            await _attach_document_if_empty(
                session,
                ois_name=record.ois_name,
                external_id=external_id,
                document_id=reusable.id,
            )
            counters.docs_reused += 1
            await session.commit()
            continue

        early_skip = skip_reason_for(classify_decision_url(record.decision_url))
        if early_skip is not None:
            await _mark_document_unavailable(
                session,
                ois_name=record.ois_name,
                external_id=external_id,
                reason=early_skip,
            )
            counters.record_skip(early_skip)
            await session.commit()
            continue

        if bounded_limit is not None and counters.http_attempts >= bounded_limit:
            break

        outcome = await doc_fetcher.fetch(record.decision_url)
        if outcome.http_attempted:
            counters.http_attempts += 1

        if outcome.skip_reason is not None:
            await _mark_document_unavailable(
                session,
                ois_name=record.ois_name,
                external_id=external_id,
                reason=outcome.skip_reason,
            )
            counters.record_skip(outcome.skip_reason)
            await session.commit()
            continue

        if outcome.document is None:
            counters.pdfs_errors += 1
            detail = outcome.error or "Не удалось получить документ"
            counters.errors.append(f"{external_id}: {detail}"[:300])
            logger.warning(
                "cfarf_pdf_download_failed",
                external_id=external_id,
                url=record.decision_url,
                detail=detail[:200],
            )
            continue

        doc = outcome.document
        payload = doc.build_raw_payload(
            source_url=record.decision_url or doc.resolved_url,
            platform=record.platform,
            ordinal=record.ordinal,
        )
        stored = await store_raw_binary_document(
            session,
            storage,
            source=SOURCE_CFARF,
            external_id=external_id,
            content_type=doc.content_type,
            data=doc.data,
            payload=payload,
            fetched_at=now_utc(),
            suffix=doc.suffix,
        )
        await _attach_document_if_empty(
            session,
            ois_name=record.ois_name,
            external_id=external_id,
            document_id=stored.id,
        )
        counters.pdfs_downloaded += 1
        if doc.suffix == "docx":
            counters.docx_downloaded += 1
        elif doc.suffix == "txt":
            counters.txt_downloaded += 1
        # Добор возобновляемый: прогресс фиксируется после каждого документа.
        await session.commit()

    return counters


async def run_sync_cfarf(
    settings: Settings | None = None,
    *,
    dry_run: bool = False,
    backfill: bool = False,
    limit_pdfs: int | None = DEFAULT_PDF_LIMIT,
    download_pdfs: bool = True,
    retry_unavailable: bool = False,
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
        "counters": _BackfillCounters(),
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
            dedup: DedupReport = await deduplicate_cfarf_issues(session)
            await session.commit()
            if dedup.deleted:
                issues, links = await load_existing_state(session)
                reconcile = reconcile_records(snapshot.records, issues, links)
                state["reconcile"] = reconcile
            existing_without_doc = await load_existing_cfarf_without_doc(
                session,
                retry_unavailable=retry_unavailable,
            )
            counters = await backfill_missing(
                session,
                storage,
                client,
                reconcile.missing_records,
                settings=app_settings,
                limit_pdfs=limit_pdfs,
                pause_seconds=pause_seconds,
                all_records=snapshot.records,
                existing_without_doc=existing_without_doc,
                download_pdfs=download_pdfs,
            )
            counters.dedup_deleted = dedup.deleted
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
        docs_candidates=counters.docs_candidates,
        docs_reused=counters.docs_reused,
        pdfs_downloaded=counters.pdfs_downloaded,
        docx_downloaded=counters.docx_downloaded,
        txt_downloaded=counters.txt_downloaded,
        dedup_deleted=counters.dedup_deleted,
        pdfs_errors=counters.pdfs_errors,
        skipped_by_reason=counters.skipped_items(),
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
        docs_candidates=report.docs_candidates,
        docs_reused=report.docs_reused,
        pdfs_downloaded=report.pdfs_downloaded,
        docx_downloaded=report.docx_downloaded,
        pdfs_errors=report.pdfs_errors,
        skipped_by_reason=report.skipped_dict,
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
        help="Добавить отсутствующие выпуски и добрать документы для новых/существующих CFARF-*",
    )
    parser.add_argument(
        "--limit-pdfs",
        type=int,
        default=DEFAULT_PDF_LIMIT,
        help=(
            "Сколько сетевых попыток загрузки документов максимум при --backfill "
            f"(0 — без ограничения, по умолчанию {DEFAULT_PDF_LIMIT})"
        ),
    )
    parser.add_argument(
        "--no-pdfs",
        action="store_true",
        help="При --backfill не скачивать документы решений (добавить только выпуски)",
    )
    parser.add_argument(
        "--retry-unavailable",
        action="store_true",
        help="Повторно проверить выпуски с уже зафиксированной причиной недоступности документа",
    )
    args = parser.parse_args()
    limit_value: int | None = None if args.limit_pdfs <= 0 else int(args.limit_pdfs)
    report = asyncio.run(
        run_sync_cfarf(
            dry_run=bool(args.dry_run),
            backfill=bool(args.backfill),
            limit_pdfs=limit_value,
            download_pdfs=not bool(args.no_pdfs),
            retry_unavailable=bool(args.retry_unavailable),
        )
    )
    print("Сверка с агрегатором цфа.рф:")
    for line in report.as_lines():
        print(f"  - {line}")
    if not report.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
