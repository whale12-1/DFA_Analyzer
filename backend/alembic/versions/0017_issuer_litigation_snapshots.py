"""Снимки арбитражных исков и банкротных сигналов (`issuer_litigation_snapshots`).

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-18 23:55:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "issuer_litigation_snapshots",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("issuer_inn", sa.String(length=12), nullable=False),
        sa.Column("as_of_date", sa.Date(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_refresh_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=True),
        sa.Column("def_count_90d", sa.Integer(), nullable=True),
        sa.Column("def_sum_90d", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("def_count_180d", sa.Integer(), nullable=True),
        sa.Column("def_sum_180d", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("def_count_prev_365d", sa.Integer(), nullable=True),
        sa.Column("def_sum_prev_365d", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("def_active_count", sa.Integer(), nullable=True),
        sa.Column("def_active_sum", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("material_threshold_used", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("bankruptcy_cases_active", sa.Integer(), nullable=True),
        sa.Column("fedresurs_status_code", sa.String(length=16), nullable=True),
        sa.Column(
            "fedresurs_is_bankrupt",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
        sa.Column(
            "fedresurs_debtor_intentions_90d",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("fedresurs_last_debtor_intention_date", sa.Date(), nullable=True),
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
            name="fk_issuer_litigation_snapshots_issuer_inn",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_issuer_litigation_snapshots"),
        sa.UniqueConstraint(
            "issuer_inn",
            "source",
            "as_of_date",
            name="uq_issuer_litigation_inn_source_date",
        ),
        comment="Снимки арбитражных исков (ответчик) и банкротных сигналов по ИНН",
    )
    op.create_index(
        "ix_issuer_litigation_issuer_inn",
        "issuer_litigation_snapshots",
        ["issuer_inn"],
    )
    op.create_index(
        "ix_issuer_litigation_next_refresh_at",
        "issuer_litigation_snapshots",
        ["next_refresh_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_issuer_litigation_next_refresh_at", table_name="issuer_litigation_snapshots")
    op.drop_index("ix_issuer_litigation_issuer_inn", table_name="issuer_litigation_snapshots")
    op.drop_table("issuer_litigation_snapshots")
