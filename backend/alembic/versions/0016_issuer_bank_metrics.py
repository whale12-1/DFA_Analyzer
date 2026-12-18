"""Банковские формы и нормативы ЦБ РФ (`issuer_bank_metrics`) и расширение CHECK.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-18 23:40:00+00:00

* Создаёт таблицу ``issuer_bank_metrics`` (PK ``(issuer_inn, report_date)``,
  FK → ``issuers.inn ON DELETE CASCADE``);
* Расширяет CHECK-ограничение ``dfa_issues.document_unavailable_reason``
  значением ``http_forbidden`` (WAF HTTP 403 при скачивании документов ОИС).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_DOC_REASONS = (
    "'empty_url', 'expired_atomyze_stream', 'cfarf_flipbook', "
    "'unsupported_extension', 'sber_unavailable', 'tokeon_no_pdf', "
    "'empty_archive', 'html_response', 'not_a_document', "
    "'scanned_document', 'legacy_doc_format'"
)
_NEW_DOC_REASONS = f"{_OLD_DOC_REASONS}, 'http_forbidden'"


def upgrade() -> None:
    op.create_table(
        "issuer_bank_metrics",
        sa.Column("issuer_inn", sa.String(length=12), nullable=False),
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("reg_number", sa.Integer(), nullable=False),
        sa.Column("capital_f123", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("total_assets_f806", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("total_liabilities_f806", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("equity_f806", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("net_profit_f807", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("n1_0", sa.Numeric(precision=10, scale=6), nullable=True),
        sa.Column("n1_1", sa.Numeric(precision=10, scale=6), nullable=True),
        sa.Column("n1_2", sa.Numeric(precision=10, scale=6), nullable=True),
        sa.Column(
            "source",
            sa.String(length=32),
            server_default="cbr_soap",
            nullable=False,
        ),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["issuer_inn"],
            ["issuers.inn"],
            name="fk_issuer_bank_metrics_issuer_inn",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("issuer_inn", "report_date", name="pk_issuer_bank_metrics"),
        comment="Банковские формы и нормативы ЦБ РФ (CreditOrgInfo.asmx)",
    )
    op.drop_constraint(
        "document_unavailable_reason",
        "dfa_issues",
        type_="check",
    )
    op.create_check_constraint(
        "document_unavailable_reason",
        "dfa_issues",
        f"document_unavailable_reason IN ({_NEW_DOC_REASONS})",
    )


def downgrade() -> None:
    op.drop_constraint(
        "document_unavailable_reason",
        "dfa_issues",
        type_="check",
    )
    op.create_check_constraint(
        "document_unavailable_reason",
        "dfa_issues",
        f"document_unavailable_reason IN ({_OLD_DOC_REASONS})",
    )
    op.drop_table("issuer_bank_metrics")
