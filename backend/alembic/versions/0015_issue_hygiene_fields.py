"""Гигиена остатка: причины недоступности документов и тип инструмента ЦФА.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-18 19:00:00+00:00

Что добавляется (строго DDL-only, без data-backfill):

* ``dfa_issues.document_unavailable_reason`` (``VARCHAR(32)``, NULL, индекс) —
  терминальная причина недоступности текста «Решения о выпуске»
  (``empty_url``, ``expired_atomyze_stream``, ``cfarf_flipbook``,
  ``unsupported_extension``, ``sber_unavailable``, ``tokeon_no_pdf``,
  ``empty_archive``, ``html_response``, ``not_a_document``,
  ``scanned_document``, ``legacy_doc_format``);
* ``dfa_issues.instrument_kind`` (``VARCHAR(32)``, NULL, индекс) —
  экономический тип инструмента (``debt``, ``structured``, ``commodity_hybrid``,
  ``equity_like``, ``amortizing``, ``charity_or_non_debt``);
* расширение CHECK-ограничения ``issue_metrics.metrics_skip_reason`` двумя
  новыми значениями: ``document_unavailable`` и ``non_debt_instrument``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_SKIP_REASONS = (
    "'needs_extraction', 'needs_review', 'failed', 'incomplete_data', "
    "'calculation_error', 'matured', 'missing_ofz_curve', 'missing_benchmark'"
)
_NEW_SKIP_REASONS = (
    "'needs_extraction', 'needs_review', 'failed', 'document_unavailable', "
    "'non_debt_instrument', 'incomplete_data', 'calculation_error', "
    "'matured', 'missing_ofz_curve', 'missing_benchmark'"
)


def upgrade() -> None:
    op.add_column(
        "dfa_issues",
        sa.Column(
            "document_unavailable_reason",
            sa.Enum(
                "empty_url",
                "expired_atomyze_stream",
                "cfarf_flipbook",
                "unsupported_extension",
                "sber_unavailable",
                "tokeon_no_pdf",
                "empty_archive",
                "html_response",
                "not_a_document",
                "scanned_document",
                "legacy_doc_format",
                name="document_unavailable_reason",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "dfa_issues",
        sa.Column(
            "instrument_kind",
            sa.Enum(
                "debt",
                "structured",
                "commodity_hybrid",
                "equity_like",
                "amortizing",
                "charity_or_non_debt",
                name="instrument_kind",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_dfa_issues_document_unavailable_reason",
        "dfa_issues",
        ["document_unavailable_reason"],
    )
    op.create_index(
        "ix_dfa_issues_instrument_kind",
        "dfa_issues",
        ["instrument_kind"],
    )
    op.drop_constraint(
        "ck_issue_metrics_metrics_skip_reason",
        "issue_metrics",
        type_="check",
    )
    op.create_check_constraint(
        "metrics_skip_reason",
        "issue_metrics",
        f"metrics_skip_reason IN ({_NEW_SKIP_REASONS})",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_issue_metrics_metrics_skip_reason",
        "issue_metrics",
        type_="check",
    )
    op.create_check_constraint(
        "metrics_skip_reason",
        "issue_metrics",
        f"metrics_skip_reason IN ({_OLD_SKIP_REASONS})",
    )
    op.drop_index("ix_dfa_issues_instrument_kind", table_name="dfa_issues")
    op.drop_index("ix_dfa_issues_document_unavailable_reason", table_name="dfa_issues")
    op.drop_column("dfa_issues", "instrument_kind")
    op.drop_column("dfa_issues", "document_unavailable_reason")
