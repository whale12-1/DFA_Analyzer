"""Кэш краткой справки/истории компании: таблица `issuer_profiles` (досье эмитента).

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-13 18:00:00+00:00

Что добавляется:

* ``issuer_profiles`` — сохранённая краткая справка о компании (публичная
  энциклопедия или загруженный отчёт). Досье эмитента читает её из БД, а не из
  сети при каждом запросе;
* ``UNIQUE (issuer_inn, source)`` — upsert и идемпотентность: у эмитента одна
  актуальная справка на источник;
* ``status``/``reason`` — честная фиксация неудачи: ``missing`` (данных нет) и
  ``unavailable`` (источник недоступен) тоже кэшируются, чтобы не «долбить»
  внешний сервис;
* ``content_hash`` — SHA-256 сохранённого текста, ``facts`` — история/тезисы.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "issuer_profiles",
        sa.Column("issuer_inn", sa.String(length=12), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column(
            "facts",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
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
            ["issuer_inn"],
            ["issuers.inn"],
            name="fk_issuer_profiles_issuer_inn",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_issuer_profiles")),
        sa.UniqueConstraint(
            "issuer_inn",
            "source",
            name="uq_issuer_profiles_issuer_inn_source",
        ),
        comment="Кэш краткой справки/истории компании (досье эмитента)",
    )
    op.create_index(
        op.f("ix_issuer_profiles_issuer_inn"),
        "issuer_profiles",
        ["issuer_inn"],
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_issuer_profiles_issuer_inn"), table_name="issuer_profiles")
    op.drop_table("issuer_profiles")
