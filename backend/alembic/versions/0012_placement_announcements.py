"""Радар скорых размещений: `placement_announcements` + срок сбора в `dfa_issues`.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-14 09:00:00+00:00

Что добавляется:

* ``placement_announcements`` — ранние анонсы размещений ЦФА из публичных
  источников (Telegram-ленты, RSS). Уникальность ``(source_name, external_id)``
  защищает от дублей повторного прогона; ``content_hash`` фиксирует версию
  текста, ``raw_text`` — сам источник;
* извлечённые факты: ставка (``rate_text`` + ``expected_rate_pct``), тип купона,
  объём, сроки сбора заявок, погашение/срок, признак «только квалы»;
* ``matched_issuer_id`` / ``matched_issue_id`` + ``match_confidence`` — связь с
  нашей БД; ``stage`` — стадия радара (open_book/scheduled/early_announcement/
  confirmed_by_ois/expired);
* ``dfa_issues.subscription_end_date`` — момент окончания сбора заявок из
  каталога ОИС (у Сбера и Токеона он публикуется, но раньше терялся).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "placement_announcements",
        sa.Column(
            "source_kind",
            sa.Enum(
                "telegram",
                "rss",
                "web",
                name="announcement_source_kind",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("source_name", sa.String(length=64), nullable=False),
        sa.Column("external_id", sa.String(length=200), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("issuer_name_raw", sa.String(length=512), nullable=True),
        sa.Column("ois_slug", sa.String(length=32), nullable=True),
        sa.Column("rate_text", sa.String(length=64), nullable=True),
        sa.Column(
            "coupon_kind",
            sa.Enum(
                "fixed",
                "floater",
                "discount",
                "unknown",
                name="announcement_coupon_kind",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="unknown",
            nullable=False,
        ),
        sa.Column("expected_rate_pct", sa.Numeric(precision=10, scale=6), nullable=True),
        sa.Column("volume_rub", sa.Numeric(precision=20, scale=2), nullable=True),
        sa.Column("book_start_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("book_end_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("maturity_date", sa.Date(), nullable=True),
        sa.Column("term_days", sa.Integer(), nullable=True),
        sa.Column("qualified_only", sa.Boolean(), nullable=True),
        sa.Column("matched_issuer_id", sa.BigInteger(), nullable=True),
        sa.Column("matched_issue_id", sa.BigInteger(), nullable=True),
        sa.Column("match_confidence", sa.Numeric(precision=4, scale=3), nullable=True),
        sa.Column(
            "stage",
            sa.Enum(
                "open_book",
                "scheduled",
                "early_announcement",
                "confirmed_by_ois",
                "expired",
                name="announcement_stage",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="early_announcement",
            nullable=False,
        ),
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
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.ForeignKeyConstraint(
            ["matched_issuer_id"],
            ["issuers.id"],
            name="fk_placement_announcements_issuer",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["matched_issue_id"],
            ["dfa_issues.id"],
            name="fk_placement_announcements_issue",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_placement_announcements")),
        sa.UniqueConstraint(
            "source_name",
            "external_id",
            name="uq_placement_announcements_source_name_external_id",
        ),
        comment="Ранние анонсы размещений ЦФА (радар скорых выпусков)",
    )
    op.create_index(
        op.f("ix_placement_announcements_stage"), "placement_announcements", ["stage"]
    )
    op.create_index(
        op.f("ix_placement_announcements_published_at"),
        "placement_announcements",
        ["published_at"],
    )
    op.create_index(
        op.f("ix_placement_announcements_matched_issuer_id"),
        "placement_announcements",
        ["matched_issuer_id"],
    )
    op.create_index(
        op.f("ix_placement_announcements_matched_issue_id"),
        "placement_announcements",
        ["matched_issue_id"],
    )
    op.add_column(
        "dfa_issues",
        sa.Column("subscription_end_date", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("dfa_issues", "subscription_end_date")
    op.drop_index(
        op.f("ix_placement_announcements_matched_issue_id"),
        table_name="placement_announcements",
    )
    op.drop_index(
        op.f("ix_placement_announcements_matched_issuer_id"),
        table_name="placement_announcements",
    )
    op.drop_index(
        op.f("ix_placement_announcements_published_at"),
        table_name="placement_announcements",
    )
    op.drop_index(op.f("ix_placement_announcements_stage"), table_name="placement_announcements")
    op.drop_table("placement_announcements")
