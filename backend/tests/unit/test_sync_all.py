"""Тесты единого оркестратора `scripts.sync_all` (этап 7.3 + Фаза 1)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from core.config import Settings
from domain.types import AnnouncementSourceKind, SyncStatus
from extraction.service import ExtractionReport
from ingestion.aggregators.cfarf import CfarfSnapshot, ReconcileReport
from ingestion.announcements import SourceReport, SyncUpcomingReport
from ingestion.cbr_banks import BankSyncReport
from ingestion.girbo import GirboSyncReport
from ingestion.runs import SyncStepResult
from scripts import sync_all
from scripts.extract_pdfs import ExtractPdfsReport
from scripts.recompute import RecomputeReport
from scripts.sync_all import DbStats, _extract_cfarf, _run_stage, run_sync_all
from scripts.sync_arbitration import ArbitrationSyncReport
from scripts.sync_cfarf import CfarfSyncReport
from scripts.sync_issuers import SyncIssuersReport
from scripts.sync_market import SyncMarketReport
from scripts.sync_ois import SyncOisReport
from scripts.sync_ratings import SyncRatingsReport
from services.market_risk import IssuerGSpreadReport
from services.metrics import MetricsRecomputeReport
from services.risks import RiskRecomputeReport


async def test_stage_failure_is_isolated_and_reported() -> None:
    async def failing() -> object:
        raise RuntimeError("503 Платформа временно недоступна")

    outcome = await _run_stage(
        "upcoming",
        failing,
        lambda result: (True, 0, "unused"),
        skip=frozenset(),
    )

    assert outcome.name == "upcoming"
    assert outcome.ok is False
    assert "503" in outcome.detail
    assert outcome.records == 0


async def test_stage_can_be_skipped_and_reports_counts() -> None:
    async def successful() -> object:
        return object()

    skipped = await _run_stage(
        "market",
        successful,
        lambda result: (True, 0, ""),
        skip=frozenset({"market"}),
    )
    assert skipped.ok is True
    assert "пропущен" in skipped.detail

    done = await _run_stage(
        "ratings",
        successful,
        lambda result: (True, 7, "рейтингов записано 7"),
        skip=frozenset(),
    )
    assert done.ok is True
    assert done.records == 7
    assert done.detail == "рейтингов записано 7"


def test_db_stats_delta_line() -> None:
    before = DbStats(issues=10, issues_complete=5, documents_pdf=8, issuers=3, announcements=2)
    after = DbStats(issues=12, issues_complete=7, documents_pdf=9, issuers=4, announcements=2)

    line = after.delta_line(before)
    assert "выпусков +2 (всего 12)" in line
    assert "complete +2" in line
    assert "PDF +1 (всего 9)" in line
    assert "эмитентов +1 (всего 4)" in line
    assert "анонсов +0" in line


def test_extract_cfarf_formats_success_and_failure() -> None:
    ok_report = CfarfSyncReport(
        snapshot=CfarfSnapshot(records=(), total=10, pages=1, platforms=()),
        reconcile=ReconcileReport(
            platforms=(), records_total=10, matched_total=8, missing_total=2, missing_records=()
        ),
        backfilled=2,
        docs_candidates=15,
        docs_reused=1,
        pdfs_downloaded=5,
        docx_downloaded=1,
        pdfs_errors=0,
        skipped_by_reason=(("empty_url", 4),),
        steps=(SyncStepResult(source="cfarf", status=SyncStatus.SUCCESS, records_processed=10),),
        backfill=True,
    )
    ok, records, detail = _extract_cfarf(ok_report)
    assert ok is True
    assert records == 7
    assert "новых 2" in detail
    assert "док. +5" in detail
    assert "пропущено 4" in detail

    failed_report = CfarfSyncReport(
        snapshot=None,
        reconcile=None,
        steps=(
            SyncStepResult(
                source="cfarf",
                status=SyncStatus.FAILED,
                records_processed=0,
                error_message="CfarfError: 503 Service Unavailable",
            ),
        ),
        backfill=True,
    )
    ok_fail, rec_fail, detail_fail = _extract_cfarf(failed_report)
    assert ok_fail is False
    assert rec_fail == 0
    assert "503" in detail_fail


def _patch_all_stages(
    monkeypatch: pytest.MonkeyPatch,
    order: list[str],
    *,
    cfarf_result: CfarfSyncReport | Exception | None = None,
) -> None:
    async def fake_stats(_settings: Settings) -> DbStats:
        return DbStats()

    async def fake_ois(**_kwargs: Any) -> SyncOisReport:
        order.append("ois")
        return SyncOisReport(steps=(), ois_results=(), issuers_linked=0, metrics_written=0)

    async def fake_cfarf(**_kwargs: Any) -> CfarfSyncReport:
        order.append("cfarf")
        if isinstance(cfarf_result, Exception):
            raise cfarf_result
        if cfarf_result is not None:
            return cfarf_result
        return CfarfSyncReport(
            snapshot=CfarfSnapshot(records=(), total=0, pages=1, platforms=()),
            reconcile=ReconcileReport(
                platforms=(), records_total=0, matched_total=0, missing_total=0, missing_records=()
            ),
            steps=(SyncStepResult(source="cfarf", status=SyncStatus.SUCCESS, records_processed=0),),
            backfill=True,
        )

    async def fake_upcoming(_settings: Settings) -> SyncUpcomingReport:
        order.append("upcoming")
        return SyncUpcomingReport(
            sources=(
                SourceReport(
                    source_kind=AnnouncementSourceKind.TELEGRAM,
                    source_name="tg:cfa_rf",
                    locator="cfa_rf",
                    available=True,
                    status="ok",
                    error=None,
                    posts_checked=1,
                    announcements=0,
                    new_saved=0,
                    updated=0,
                    matched_issuers=0,
                    matched_issues=0,
                ),
            ),
            dry_run=False,
        )

    async def fake_extract(**_kwargs: Any) -> ExtractPdfsReport:
        order.append("pdf_extraction")
        return ExtractPdfsReport(steps=(), extraction=ExtractionReport(), metrics_written=0)

    async def fake_issuers(**_kwargs: Any) -> SyncIssuersReport:
        order.append("girbo")
        return SyncIssuersReport(steps=(), girbo=GirboSyncReport(), risks=None)

    async def fake_cbr_banks(**_kwargs: Any) -> tuple[BankSyncReport, SyncStepResult]:
        order.append("cbr_banks")
        return (
            BankSyncReport(),
            SyncStepResult(source="cbr_banks", status=SyncStatus.SUCCESS, records_processed=0),
        )

    async def fake_arbitration(**_kwargs: Any) -> tuple[ArbitrationSyncReport, SyncStepResult]:
        order.append("arbitration")
        return (
            ArbitrationSyncReport(),
            SyncStepResult(source="arbitration", status=SyncStatus.SUCCESS, records_processed=0),
        )

    async def fake_ratings(**_kwargs: Any) -> SyncRatingsReport:
        order.append("ratings")
        return SyncRatingsReport(steps=(), ratings=(), risks=None)

    async def fake_market(**_kwargs: Any) -> SyncMarketReport:
        order.append("market")
        return SyncMarketReport(
            steps=(),
            key_rate_percent=None,
            key_rate_date=None,
            curve_date=None,
            curve_points=0,
            bonds_saved=0,
            bonds_skipped=0,
            bonds_stale_marked=0,
            metrics_written=0,
            gspread_issuers=0,
        )

    async def fake_recompute(**_kwargs: Any) -> RecomputeReport:
        order.append("recompute")
        today = date(2026, 12, 18)
        return RecomputeReport(
            gspreads=IssuerGSpreadReport(
                as_of=today,
                issuers_total=0,
                issuers_with_bonds=0,
                issuers_with_gspread=0,
                issuers_updated=0,
                bonds_used=0,
                curve_date=None,
            ),
            metrics=MetricsRecomputeReport(
                as_of=today,
                issues_total=0,
                metrics_written=0,
                issues_skipped=0,
                key_rate_percent=None,
                curve_date=None,
                curve_points=0,
            ),
            risks=RiskRecomputeReport(
                as_of=today,
                issuers_total=0,
                issuers_scored=0,
                issuers_updated=0,
                issuers_skipped=0,
                with_financials=0,
                with_spiral_signals=0,
            ),
        )

    monkeypatch.setattr(sync_all, "collect_db_stats", fake_stats)
    monkeypatch.setattr(sync_all, "run_sync_ois", fake_ois)
    monkeypatch.setattr(sync_all, "run_sync_cfarf", fake_cfarf)
    monkeypatch.setattr(sync_all, "_run_upcoming_stage", fake_upcoming)
    monkeypatch.setattr(sync_all, "run_extract_pdfs", fake_extract)
    monkeypatch.setattr(sync_all, "run_sync_issuers", fake_issuers)
    monkeypatch.setattr(sync_all, "run_sync_bank_financials", fake_cbr_banks)
    monkeypatch.setattr(sync_all, "run_sync_arbitration", fake_arbitration)
    monkeypatch.setattr(sync_all, "run_sync_ratings", fake_ratings)
    monkeypatch.setattr(sync_all, "run_sync_market", fake_market)
    monkeypatch.setattr(sync_all, "run_recompute", fake_recompute)


async def test_run_sync_all_places_cfarf_after_ois_and_before_extraction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    _patch_all_stages(monkeypatch, order)

    report = await run_sync_all(Settings(environment="ci"))

    assert report.ok is True
    assert order == [
        "ois",
        "cfarf",
        "upcoming",
        "pdf_extraction",
        "girbo",
        "cbr_banks",
        "arbitration",
        "ratings",
        "market",
        "recompute",
    ]


async def test_run_sync_all_supports_skip_cfarf_and_isolates_cfarf_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    skipped_order: list[str] = []
    _patch_all_stages(monkeypatch, skipped_order)
    skipped_report = await run_sync_all(Settings(environment="ci"), skip=("cfarf",))
    assert skipped_report.ok is True
    assert "cfarf" not in skipped_order
    assert skipped_order == [
        "ois",
        "upcoming",
        "pdf_extraction",
        "girbo",
        "cbr_banks",
        "arbitration",
        "ratings",
        "market",
        "recompute",
    ]

    # Сбой сети в cfarf фиксируется в этапе, но остальные этапы продолжают работу.
    failed_order: list[str] = []
    failed_cfarf = CfarfSyncReport(
        snapshot=None,
        reconcile=None,
        steps=(
            SyncStepResult(
                source="cfarf",
                status=SyncStatus.FAILED,
                records_processed=0,
                error_message="CfarfError: network timeout",
            ),
        ),
        backfill=True,
    )
    _patch_all_stages(monkeypatch, failed_order, cfarf_result=failed_cfarf)
    failed_report = await run_sync_all(Settings(environment="ci"))

    assert failed_report.ok is False
    assert failed_order == [
        "ois",
        "cfarf",
        "upcoming",
        "pdf_extraction",
        "girbo",
        "cbr_banks",
        "arbitration",
        "ratings",
        "market",
        "recompute",
    ]
    by_name = {stage.name: stage for stage in failed_report.stages}
    assert by_name["cfarf"].ok is False
    assert "timeout" in by_name["cfarf"].detail
    assert all(stage.ok for name, stage in by_name.items() if name != "cfarf")
