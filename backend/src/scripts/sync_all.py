"""Единый оркестратор полного обновления базы DFA Analyzer (этап 7.3).

Запуск::

    cd backend; uv run python -m scripts.sync_all
    cd backend; uv run python -m scripts.sync_all --ois-limit 15 --gpb-limit 10
    cd backend; uv run python -m scripts.sync_all --full-gpb

Порядок этапов:

1. **ОИС (17 площадок)** — `scripts.sync_ois.run_sync_ois`: каталоги, PDF,
   связывание ИНН по индексу MOEX. Для Газпромбанка действует отдельный
   лимит ``--gpb-limit`` (``--full-gpb`` снимает защитный предел и тянет все
   `.7z` — это ~4.5 ГБ, запускать осознанно);
2. **агрегатор `цфа.рф`** — `scripts.sync_cfarf.run_sync_cfarf`: сверка
   полноты, добор недостающих ``CFARF-*`` и документов решений (лимит
   ``--cfarf-pdf-limit``, ``0`` — без ограничения);
3. **радар `/upcoming`** — Telegram + RSS + Cbonds (`sync_upcoming`);
4. **разбор неразобранных PDF/DOCX** — `scripts.extract_pdfs` (детерминированно);
5. **ГИР БО ФНС** — `scripts.sync_issuers` (ИНН по ОГРН + годовая БФО);
6. **кредитные рейтинги** — `scripts.sync_ratings` (АКРА, Эксперт РА);
7. **рынок** — `scripts.sync_market` (ЦБ РФ, MOEX, ОФЗ, G-spread);
8. **пересчёт** — `scripts.recompute` (метрики выпусков XIRR/спреды + скоринг
   рисков).

Ошибка на одном источнике (например 503 у СТО «СТАТУС») не роняет остальные
шаги: каждый этап изолирован, в конце печатается сводная таблица по этапам и
приросту записей в БД.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

import structlog
from sqlalchemy import func, select

from core.config import Settings, get_settings
from core.logging import configure_logging
from db.models.announcement import PlacementAnnouncement
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.raw import RawDocument
from db.session import create_engine, create_session_factory, session_scope
from domain.types import ExtractionStatus
from ingestion.announcements import SyncUpcomingReport, sync_upcoming
from ingestion.ois.gazprombank import FULL_CATALOG_LIMIT
from ingestion.raw import DOCX_CONTENT_TYPE, PDF_CONTENT_TYPE
from scripts.extract_pdfs import run_extract_pdfs
from scripts.recompute import run_recompute
from scripts.sync_arbitration import run_sync_arbitration
from scripts.sync_bank_financials import run_sync_bank_financials
from scripts.sync_cfarf import DEFAULT_PDF_LIMIT as DEFAULT_CFARF_PDF_LIMIT
from scripts.sync_cfarf import run_sync_cfarf
from scripts.sync_issuers import run_sync_issuers
from scripts.sync_market import run_sync_market
from scripts.sync_ois import DEFAULT_LIMIT as DEFAULT_OIS_LIMIT
from scripts.sync_ois import run_sync_ois
from scripts.sync_ratings import run_sync_ratings

logger = structlog.get_logger(__name__)

#: Лимит PDF Газпромбанка по умолчанию (как у коннектора: 10 свежих `.7z`).
DEFAULT_GPB_LIMIT = 10


@dataclass(frozen=True, slots=True)
class StageOutcome:
    """Итог одного этапа оркестратора."""

    name: str
    ok: bool
    detail: str
    seconds: float
    records: int = 0


@dataclass(frozen=True, slots=True)
class DbStats:
    """Срез счётчиков БД до/после прогона."""

    issues: int = 0
    issues_complete: int = 0
    documents_pdf: int = 0
    issuers: int = 0
    announcements: int = 0

    def delta_line(self, before: DbStats) -> str:
        """Строка прироста относительно среза ``before``."""
        return (
            f"выпусков +{self.issues - before.issues} (всего {self.issues}), "
            f"complete +{self.issues_complete - before.issues_complete}, "
            f"PDF +{self.documents_pdf - before.documents_pdf} (всего {self.documents_pdf}), "
            f"эмитентов +{self.issuers - before.issuers} (всего {self.issuers}), "
            f"анонсов +{self.announcements - before.announcements}"
        )


@dataclass(frozen=True, slots=True)
class SyncAllReport:
    """Итог единого прогона синхронизации."""

    stages: tuple[StageOutcome, ...]
    before: DbStats
    after: DbStats

    @property
    def ok(self) -> bool:
        """Все этапы завершились успешно."""
        return all(stage.ok for stage in self.stages)

    def as_lines(self) -> list[str]:
        """Сводная таблица по этапам и прирост записей."""
        lines = [
            f"{'этап':<18} | {'статус':<6} | {'сек':>6} | {'записей':>8} | детали",
            "-" * 110,
        ]
        for stage in self.stages:
            status = "ok" if stage.ok else "FAILED"
            lines.append(
                f"{stage.name:<18} | {status:<6} | {stage.seconds:>6.1f} | "
                f"{stage.records:>8} | {stage.detail}"
            )
        lines.append("-" * 110)
        lines.append(f"прирост БД: {self.after.delta_line(self.before)}")
        return lines


async def collect_db_stats(settings: Settings) -> DbStats:
    """Снять счётчики БД для отчёта о приросте записей."""
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with session_scope(factory) as session:
            issues = int(await session.scalar(select(func.count()).select_from(DfaIssue)) or 0)
            complete = int(
                await session.scalar(
                    select(func.count())
                    .select_from(DfaIssue)
                    .where(DfaIssue.extraction_status == ExtractionStatus.COMPLETE)
                )
                or 0
            )
            documents = int(
                await session.scalar(
                    select(func.count())
                    .select_from(RawDocument)
                    .where(RawDocument.content_type.in_((PDF_CONTENT_TYPE, DOCX_CONTENT_TYPE)))
                )
                or 0
            )
            issuers = int(
                await session.scalar(
                    select(func.count()).select_from(Issuer).where(Issuer.is_demo.is_(False))
                )
                or 0
            )
            announcements = int(
                await session.scalar(select(func.count()).select_from(PlacementAnnouncement)) or 0
            )
    finally:
        await engine.dispose()
    return DbStats(
        issues=issues,
        issues_complete=complete,
        documents_pdf=documents,
        issuers=issuers,
        announcements=announcements,
    )


async def _run_upcoming_stage(settings: Settings) -> SyncUpcomingReport:
    """Прогон радара `/upcoming` (Telegram + RSS + Cbonds) в своей транзакции."""
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with session_scope(factory) as session:
            return await sync_upcoming(session, settings)
    finally:
        await engine.dispose()


StageExtractor = Callable[[object], tuple[bool, int, str]]


async def _run_stage(
    name: str,
    action: Callable[[], Awaitable[object]],
    extract: StageExtractor,
    *,
    skip: frozenset[str],
) -> StageOutcome:
    """Выполнить этап с изоляцией ошибок и замером времени."""
    if name in skip:
        return StageOutcome(name=name, ok=True, detail="пропущен флагом --skip", seconds=0.0)
    started = time.monotonic()
    try:
        result = await action()
    except Exception as exc:
        elapsed = time.monotonic() - started
        logger.exception("sync_all_stage_failed", stage=name, error=type(exc).__name__)
        return StageOutcome(
            name=name,
            ok=False,
            detail=f"{type(exc).__name__}: {exc}"[:300],
            seconds=elapsed,
        )
    elapsed = time.monotonic() - started
    ok, records, detail = extract(result)
    return StageOutcome(name=name, ok=ok, detail=detail, seconds=elapsed, records=records)


def _extract_ois(result: object) -> tuple[bool, int, str]:
    from scripts.sync_ois import SyncOisReport

    assert isinstance(result, SyncOisReport)
    written = sum(item.issues_written for item in result.ois_results)
    failed = [step.source for step in result.steps if not step.ok]
    detail = f"площадок {len(result.ois_results)}"
    if failed:
        detail += f", ошибки шагов: {', '.join(failed[:5])}"
    return result.ok, written, detail


def _extract_cfarf(result: object) -> tuple[bool, int, str]:
    from scripts.sync_cfarf import CfarfSyncReport

    assert isinstance(result, CfarfSyncReport)
    if not result.ok:
        errors = [step.error_message for step in result.steps if not step.ok and step.error_message]
        detail = errors[0][:300] if errors else "сверка цфа.рф завершилась с ошибкой"
        return False, 0, detail
    total = len(result.snapshot.records) if result.snapshot is not None else 0
    detail = (
        f"записей {total}, новых {result.backfilled}, док. +{result.pdfs_downloaded} "
        f"(переисп. {result.docs_reused}), пропущено {result.skipped_total}, "
        f"ошибок {result.pdfs_errors}"
    )
    return True, result.backfilled + result.pdfs_downloaded, detail


def _extract_upcoming(result: object) -> tuple[bool, int, str]:
    assert isinstance(result, SyncUpcomingReport)
    detail = (
        f"постов {result.posts_checked}, анонсов {result.announcements}, "
        f"новых {result.new_saved}, сматчено с выпусками {result.matched_issues}"
    )
    return result.ok, result.new_saved, detail


def _extract_extract_pdfs(result: object) -> tuple[bool, int, str]:
    from scripts.extract_pdfs import ExtractPdfsReport

    assert isinstance(result, ExtractPdfsReport)
    extraction = result.extraction
    detail = (
        f"разобрано {extraction.processed} (complete {extraction.complete}, "
        f"needs_review {extraction.needs_review}, needs_extraction {extraction.needs_extraction}), "
        f"метрик {result.metrics_written}"
    )
    return result.ok, extraction.processed, detail


def _extract_issuers(result: object) -> tuple[bool, int, str]:
    from scripts.sync_issuers import SyncIssuersReport

    assert isinstance(result, SyncIssuersReport)
    records = sum(step.records_processed for step in result.steps)
    detail = (
        f"ГИР БО записей {records}, эмитентов обновлено "
        f"{result.risks.issuers_updated if result.risks is not None else 0}"
    )
    return result.ok, records, detail


def _extract_ratings(result: object) -> tuple[bool, int, str]:
    from scripts.sync_ratings import SyncRatingsReport

    assert isinstance(result, SyncRatingsReport)
    detail = f"рейтингов записано {result.records_processed}"
    return result.ok, result.records_processed, detail


def _extract_market(result: object) -> tuple[bool, int, str]:
    from scripts.sync_market import SyncMarketReport

    assert isinstance(result, SyncMarketReport)
    records = sum(step.records_processed for step in result.steps)
    detail = (
        f"облигаций MOEX {result.bonds_saved}, G-spread эмитентов "
        f"{result.gspread_issuers}, метрик {result.metrics_written}"
    )
    return result.ok, records, detail


def _extract_cbr_banks(result: object) -> tuple[bool, int, str]:
    from ingestion.cbr_banks import BankSyncReport
    from ingestion.runs import SyncStepResult

    assert isinstance(result, tuple)
    report, step = result
    assert isinstance(report, BankSyncReport)
    assert isinstance(step, SyncStepResult)
    detail = (
        f"банков {report.banks_checked}, срезов {report.snapshots_stored}, "
        f"пропущено (НФО) {report.banks_skipped_no_regn}"
    )
    return step.ok, report.snapshots_stored, detail


def _extract_arbitration(result: object) -> tuple[bool, int, str]:
    from ingestion.runs import SyncStepResult
    from scripts.sync_arbitration import ArbitrationSyncReport

    assert isinstance(result, tuple)
    report, step = result
    assert isinstance(report, ArbitrationSyncReport)
    assert isinstance(step, SyncStepResult)
    detail = (
        f"эмитентов {report.issuers_checked}, снимков {report.snapshots_stored}, "
        f"банкротств {report.bankrupt_found}"
    )
    return step.ok, report.snapshots_stored, detail


def _extract_recompute(result: object) -> tuple[bool, int, str]:
    from scripts.recompute import RecomputeReport

    assert isinstance(result, RecomputeReport)
    detail = (
        f"метрик {result.metrics.metrics_written}, рисков обновлено {result.risks.issuers_updated}"
    )
    return True, result.metrics.metrics_written, detail


async def run_sync_all(
    settings: Settings | None = None,
    *,
    ois_limit: int = DEFAULT_OIS_LIMIT,
    gpb_limit: int = DEFAULT_GPB_LIMIT,
    full_gpb: bool = False,
    cfarf_pdf_limit: int | None = DEFAULT_CFARF_PDF_LIMIT,
    skip: Sequence[str] = (),
) -> SyncAllReport:
    """Полное обновление базы: 17 ОИС, цфа.рф, радар, PDF, ГИР БО, рейтинги, рынок, риски.

    :param ois_limit: лимит свежих выпусков для площадок ОИС (``0`` — без лимита).
    :param gpb_limit: лимит `.7z`-документов Газпромбанка за прогон.
    :param full_gpb: снять защитный предел Газпромбанка (все ~1007 архивов).
    :param cfarf_pdf_limit: лимит сетевых попыток загрузки документов `цфа.рф`
        (``0`` или ``None`` — без лимита).
    :param skip: имена этапов, которые нужно пропустить (например ``("cfarf", "market")``).
    """
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    skip_set = frozenset(part.strip() for part in skip if part.strip())
    effective_gpb_limit = FULL_CATALOG_LIMIT if full_gpb else max(0, gpb_limit)
    effective_cfarf_limit = (
        None if (cfarf_pdf_limit is None or cfarf_pdf_limit <= 0) else int(cfarf_pdf_limit)
    )
    before = await collect_db_stats(app_settings)
    ois_limits = {"gazprombank": effective_gpb_limit}

    stages: list[StageOutcome] = []
    stages.append(
        await _run_stage(
            "ois",
            lambda: run_sync_ois(
                settings=app_settings,
                limit=max(0, ois_limit),
                limits=ois_limits,
            ),
            _extract_ois,
            skip=skip_set,
        )
    )
    stages.append(
        await _run_stage(
            "cfarf",
            lambda: run_sync_cfarf(
                settings=app_settings,
                dry_run=False,
                backfill=True,
                limit_pdfs=effective_cfarf_limit,
            ),
            _extract_cfarf,
            skip=skip_set,
        )
    )
    stages.append(
        await _run_stage(
            "upcoming",
            lambda: _run_upcoming_stage(app_settings),
            _extract_upcoming,
            skip=skip_set,
        )
    )
    stages.append(
        await _run_stage(
            "pdf_extraction",
            lambda: run_extract_pdfs(settings=app_settings, limit=0, force=False),
            _extract_extract_pdfs,
            skip=skip_set,
        )
    )
    stages.append(
        await _run_stage(
            "girbo",
            lambda: run_sync_issuers(settings=app_settings, limit=0),
            _extract_issuers,
            skip=skip_set,
        )
    )
    stages.append(
        await _run_stage(
            "cbr_banks",
            lambda: run_sync_bank_financials(settings=app_settings, limit=0),
            _extract_cbr_banks,
            skip=skip_set,
        )
    )
    stages.append(
        await _run_stage(
            "arbitration",
            lambda: run_sync_arbitration(settings=app_settings, limit=0),
            _extract_arbitration,
            skip=skip_set,
        )
    )
    stages.append(
        await _run_stage(
            "ratings",
            lambda: run_sync_ratings(settings=app_settings, limit=0),
            _extract_ratings,
            skip=skip_set,
        )
    )
    stages.append(
        await _run_stage(
            "market",
            lambda: run_sync_market(settings=app_settings),
            _extract_market,
            skip=skip_set,
        )
    )
    stages.append(
        await _run_stage(
            "recompute",
            lambda: run_recompute(settings=app_settings),
            _extract_recompute,
            skip=skip_set,
        )
    )
    after = await collect_db_stats(app_settings)
    report = SyncAllReport(stages=tuple(stages), before=before, after=after)
    logger.info(
        "sync_all_finished",
        ok=report.ok,
        ois_limit=ois_limit,
        gpb_limit=effective_gpb_limit,
        full_gpb=full_gpb,
        failed=[stage.name for stage in stages if not stage.ok],
    )
    return report


def main() -> None:
    """CLI: единое обновление всей базы с печатью сводной таблицы."""
    parser = argparse.ArgumentParser(
        description=(
            "Полное обновление базы DFA Analyzer (все ОИС, радар, PDF, БФО, рейтинги, рынок)"
        )
    )
    parser.add_argument(
        "--ois-limit",
        type=int,
        default=DEFAULT_OIS_LIMIT,
        help=f"Лимит свежих выпусков на площадку ОИС (0 — все, по умолчанию {DEFAULT_OIS_LIMIT})",
    )
    parser.add_argument(
        "--gpb-limit",
        type=int,
        default=DEFAULT_GPB_LIMIT,
        help=f"Лимит `.7z` Газпромбанка за прогон (по умолчанию {DEFAULT_GPB_LIMIT})",
    )
    parser.add_argument(
        "--full-gpb",
        action="store_true",
        help="Скачать все `.7z` Газпромбанка (~4.5 ГБ) — только осознанно",
    )
    parser.add_argument(
        "--cfarf-pdf-limit",
        type=int,
        default=DEFAULT_CFARF_PDF_LIMIT,
        help=(
            "Лимит сетевых попыток загрузки документов цфа.рф за прогон "
            f"(0 — без лимита, по умолчанию {DEFAULT_CFARF_PDF_LIMIT})"
        ),
    )
    parser.add_argument(
        "--skip",
        default="",
        help=(
            "Этапы через запятую для пропуска: ois, cfarf, upcoming, pdf_extraction, girbo, "
            "ratings, market, recompute"
        ),
    )
    args = parser.parse_args()
    skip = tuple(part.strip() for part in str(args.skip).split(",") if part.strip())
    cfarf_limit = None if args.cfarf_pdf_limit <= 0 else int(args.cfarf_pdf_limit)
    report = asyncio.run(
        run_sync_all(
            ois_limit=max(0, args.ois_limit),
            gpb_limit=max(0, args.gpb_limit),
            full_gpb=bool(args.full_gpb),
            cfarf_pdf_limit=cfarf_limit,
            skip=skip,
        )
    )
    print("Единая синхронизация DFA Analyzer:")
    for line in report.as_lines():
        print(f"  - {line}")
    if not report.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
