"""Тесты возобновляемой докачки PDF (`scripts.backfill_pdfs`, этап 7.3)."""

from __future__ import annotations

from datetime import UTC, date, datetime

from domain.types import DocumentUnavailableReason, ExtractionStatus
from ingestion.ois.base import RawOisIssue
from scripts.backfill_pdfs import (
    IssueState,
    format_progress,
    outcome_for_status,
    run_backfill,
    select_targets,
)


def _issue(external_id: str, day: date) -> RawOisIssue:
    return RawOisIssue(
        ois_name="Газпромбанк",
        external_id=external_id,
        title=f"Решение {external_id}",
        pdf_url=f"https://example.org/{external_id}.7z",
        placement_date=day,
    )


def test_parsed_state_skips_complete_and_review_but_not_needs_extraction() -> None:
    moment = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    complete = IssueState(True, ExtractionStatus.COMPLETE, moment)
    review = IssueState(True, ExtractionStatus.NEEDS_REVIEW, moment)
    needs_extraction = IssueState(True, ExtractionStatus.NEEDS_EXTRACTION, moment)
    no_extracted_at = IssueState(True, ExtractionStatus.COMPLETE, None)
    no_document = IssueState(False, None, None)

    assert complete.parsed is True
    assert review.parsed is True
    assert needs_extraction.parsed is False
    assert no_extracted_at.parsed is False
    assert no_document.parsed is False


def test_select_targets_skips_parsed_limits_and_filters_dates() -> None:
    moment = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
    catalog = [
        _issue("A", date(2026, 12, 10)),
        _issue("B", date(2026, 11, 20)),
        _issue("C", date(2026, 10, 5)),
    ]
    states = {
        "A": IssueState(True, ExtractionStatus.COMPLETE, moment),
        "B": IssueState(True, ExtractionStatus.NEEDS_EXTRACTION, moment),
    }

    selected = select_targets(catalog, states, all_pdfs=False, limit=0)
    assert [issue.external_id for issue in selected] == ["B", "C"]

    all_selected = select_targets(catalog, states, all_pdfs=True, limit=2)
    assert [issue.external_id for issue in all_selected] == ["A", "B"]

    bounded = select_targets(
        catalog,
        states,
        all_pdfs=False,
        limit=0,
        since=date(2026, 11, 1),
        until=date(2026, 11, 30),
    )
    assert [issue.external_id for issue in bounded] == ["B"]


def test_outcome_mapping_and_progress_format() -> None:
    assert outcome_for_status(ExtractionStatus.COMPLETE) == "complete"
    assert outcome_for_status(ExtractionStatus.NEEDS_REVIEW) == "partial"
    assert outcome_for_status(ExtractionStatus.NEEDS_EXTRACTION) == "partial"
    assert outcome_for_status(ExtractionStatus.FAILED) == "failed"
    assert outcome_for_status(None) == "failed"
    assert format_progress(1, 2, "GPBF-1", "complete", 1.5) == ("[1/2] GPBF-1 -> complete (1.5s)")


async def test_run_backfill_continues_after_one_broken_archive() -> None:
    targets = [
        _issue("OK-1", date(2026, 12, 15)),
        _issue("BROKEN", date(2026, 12, 14)),
        _issue("PARTIAL", date(2026, 12, 13)),
    ]
    processed: list[str] = []
    lines: list[str] = []

    async def process_one(issue: RawOisIssue) -> ExtractionStatus:
        processed.append(issue.external_id)
        if issue.external_id == "BROKEN":
            raise RuntimeError("битый 7z")
        if issue.external_id == "PARTIAL":
            return ExtractionStatus.NEEDS_EXTRACTION
        return ExtractionStatus.COMPLETE

    ticks = iter([0.0, 1.0, 1.0, 2.0, 2.0, 3.0])
    summary = await run_backfill(
        targets,
        process_one,
        progress=lines.append,
        clock=lambda: next(ticks),
        batch_size=2,
    )

    assert processed == ["OK-1", "BROKEN", "PARTIAL"]
    assert summary.total == 3
    assert summary.complete == 1
    assert summary.partial == 1
    assert summary.failed == 1
    assert any("BROKEN" in error for error in summary.errors)
    assert lines[0].startswith("[1/3] OK-1 -> complete")
    assert lines[1].startswith("[2/3] BROKEN -> failed")
    assert any(line.startswith("[3/3] PARTIAL -> partial") for line in lines)
    assert any("пачка 1–2" in line for line in lines)


def test_select_targets_skips_unavailable_unless_retry_flag_set() -> None:
    catalog = [
        _issue("AVAIL", date(2026, 12, 10)),
        _issue("EMPTY-7Z", date(2026, 12, 9)),
    ]
    states = {
        "EMPTY-7Z": IssueState(
            has_document=False,
            status=ExtractionStatus.NEEDS_EXTRACTION,
            extracted_at=None,
            unavailable_reason=DocumentUnavailableReason.EMPTY_ARCHIVE,
        ),
    }

    default = select_targets(catalog, states, all_pdfs=False, limit=0)
    assert [item.external_id for item in default] == ["AVAIL"]

    retried = select_targets(
        catalog,
        states,
        all_pdfs=False,
        limit=0,
        retry_unavailable=True,
    )
    assert [item.external_id for item in retried] == ["AVAIL", "EMPTY-7Z"]
