"""Юнит-тесты компактного контекста программы выпусков для ИИ-отчёта.

Проверяется, что в промпт уходит сводка по всей программе выпусков и не более
:data:`domain.analyst.MAX_ISSUES_OVERVIEW` детализированных карточек, причём
целевой выпуск включается гарантированно. Тесты чистые: без БД и сети.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

from domain.analyst import (
    MAX_ISSUES_OVERVIEW,
    AnalystFacts,
    AnalystIssueBrief,
    AnalystIssuesAggregate,
    AnalystIssueShare,
    canonical_facts_json,
    compute_facts_hash,
    select_issue_briefs,
)
from domain.dossier import DossierIssue, IssuesSummary, summarize_issues
from domain.types import CouponType


def _dossier_issue(
    issue_id: int,
    *,
    placement: date | None,
    maturity: date | None,
    volume: Decimal | None,
    rate: Decimal | None,
    coupon: CouponType | None,
    ois: str = "Атомайз",
    qualified: bool = False,
) -> DossierIssue:
    """Минимальный выпуск досье для проверки сводки и отбора."""
    return DossierIssue(
        issue_id=issue_id,
        ois_name=ois,
        external_id=f"TEST-{issue_id:02d}",
        title=f"Выпуск {issue_id}",
        coupon_type=coupon,
        coupon_rate=rate,
        placement_date=placement,
        maturity_date=maturity,
        issue_volume=volume,
        is_qualified_only=qualified,
    )


def test_summarize_issues_counts_lifecycle_volume_and_rates() -> None:
    """Сводка считает статусы на дату, объём, диапазон ставок и распределения."""
    as_of = date(2026, 6, 1)
    issues = (
        _dossier_issue(
            1,
            placement=date(2026, 7, 1),
            maturity=date(2027, 1, 1),
            volume=Decimal("1000.00"),
            rate=Decimal("16.00"),
            coupon=CouponType.FIXED,
            ois="Атомайз",
        ),
        _dossier_issue(
            2,
            placement=date(2026, 1, 1),
            maturity=date(2027, 1, 1),
            volume=Decimal("2000.00"),
            rate=Decimal("18.00"),
            coupon=CouponType.FIXED,
            ois="Атомайз",
            qualified=True,
        ),
        _dossier_issue(
            3,
            placement=date(2024, 1, 1),
            maturity=date(2025, 1, 1),
            volume=None,
            rate=Decimal("12.00"),
            coupon=CouponType.FLOATER,
            ois="Сбер",
        ),
        _dossier_issue(
            4,
            placement=None,
            maturity=None,
            volume=Decimal("500.00"),
            rate=None,
            coupon=None,
            ois="Атомайз",
        ),
    )

    summary = summarize_issues(issues, as_of=as_of)

    assert summary.total == 4
    assert (summary.active, summary.upcoming, summary.matured) == (2, 1, 1)
    assert summary.qualified_only == 1
    assert summary.total_volume == Decimal("3500.00")
    assert summary.min_coupon_rate == Decimal("12.00")
    assert summary.max_coupon_rate == Decimal("18.00")
    assert [(item.label, item.count) for item in summary.by_coupon_type] == [
        ("fixed", 2),
        ("floater", 1),
        ("unknown", 1),
    ]
    assert [(item.label, item.count) for item in summary.by_ois] == [
        ("Атомайз", 3),
        ("Сбер", 1),
    ]


def test_summarize_issues_empty_is_zero_not_error() -> None:
    """Пустая программа выпусков — честная нулевая сводка."""
    summary = summarize_issues((), as_of=date(2026, 6, 1))

    assert summary == IssuesSummary()
    assert summary.total == 0
    assert summary.total_volume is None


def test_select_issue_briefs_limits_and_prioritises_target() -> None:
    """Детально передаются не более 12 выпусков; целевой — первым."""
    issues = tuple(
        _dossier_issue(
            index,
            placement=date(2026, 1, 1 + index),
            maturity=date(2027, 1, 1),
            volume=Decimal(index * 100),
            rate=Decimal("15.00"),
            coupon=CouponType.FIXED,
        )
        for index in range(1, 21)
    )

    briefs = select_issue_briefs(issues, current_issue_id=5)

    assert len(briefs) == MAX_ISSUES_OVERVIEW
    assert briefs[0].external_id == "TEST-05"
    assert len({brief.external_id for brief in briefs}) == len(briefs)
    # Самые свежие выпуски попадают в детали, старые — только в сводку.
    assert "TEST-20" in {brief.external_id for brief in briefs}
    assert "TEST-01" not in {brief.external_id for brief in briefs}


def test_select_issue_briefs_uses_fallback_for_target_outside_dossier() -> None:
    """Целевой выпуск вне обрезанного досье всё равно попадает в промпт."""
    issues = (
        _dossier_issue(
            2,
            placement=date(2026, 5, 1),
            maturity=date(2027, 5, 1),
            volume=Decimal("100"),
            rate=Decimal("16.00"),
            coupon=CouponType.FIXED,
        ),
    )
    fallback = AnalystIssueBrief(
        external_id="TARGET-99",
        ois_name="Атомайз",
        coupon_type=CouponType.FIXED,
        coupon_rate=Decimal("17.00"),
        placement_date=date(2026, 6, 1),
        maturity_date=date(2027, 6, 1),
        issue_volume=Decimal("500"),
    )

    briefs = select_issue_briefs(issues, current_issue_id=99, current_brief=fallback)

    assert briefs[0] == fallback
    assert {brief.external_id for brief in briefs} == {"TARGET-99", "TEST-02"}
    assert select_issue_briefs(issues, current_issue_id=99, limit=0) == ()


def test_issues_aggregate_changes_facts_hash_and_payload() -> None:
    """Сводка входит в JSON фактов, поэтому изменение структуры меняет кэш."""
    base = AnalystFacts(
        issue_id=1,
        ois_name="Атомайз",
        external_id="TEST-01",
        title="Выпуск",
        issuer_name="Эмитент",
    )
    enriched = replace(
        base,
        issues_aggregate=AnalystIssuesAggregate(
            total=3,
            active=3,
            total_volume=Decimal("3000"),
            by_coupon_type=(AnalystIssueShare(label="fixed", count=3),),
        ),
    )

    assert compute_facts_hash(base) != compute_facts_hash(enriched)
    payload = canonical_facts_json(enriched)
    assert '"issues_aggregate"' in payload
    assert '"label":"fixed"' in payload
