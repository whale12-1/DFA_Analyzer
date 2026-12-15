"""Тесты единого оркестратора `scripts.sync_all` (этап 7.3)."""

from __future__ import annotations

from scripts.sync_all import DbStats, _run_stage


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
