"""Кэш ИИ-аудита финансовых отчётов эмитентов: таблица `issuer_audits` (этап 5.2).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-13 16:00:00+00:00

Что добавляется:

* ``issuer_audits`` — результат ИИ-аудита свежего отчёта эмитента (локальная
  LLM Ollama или детерминированный fallback). Аудит строится по вырезке
  целевых разделов (аудиторское заключение, going concern, кредиты и
  ковенанты, связанные стороны, поручительства, события после отчётной даты);
* ``source_doc_hash`` — SHA-256 исходного документа (PDF/текст): вместе с
  ``issuer_id`` и ``prompt_version`` образует ключ кэша, поэтому повторный
  прогон по тому же файлу не вызывает модель;
* ``UNIQUE (issuer_id, source_doc_hash, prompt_version)`` — upsert и
  идемпотентность;
* ``risk_level`` вынесен в отдельную колонку для быстрых выборок, сам аудит
  (риски с цитатами, заметки, метаданные фрагментов) — в ``audit_json``;
* ``source``/``model_name``/``generation_ms``/``created_at`` — прозрачность
  генерации; ``source_kind``/``source_name``/``period_key`` — происхождение
  отчёта (локальный PDF, текст ГИР БО, скачанный документ).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "issuer_audits",
        sa.Column("issuer_id", sa.BigInteger(), nullable=False),
        sa.Column("source_kind", sa.String(length=32), nullable=False),
        sa.Column("source_name", sa.String(length=512), nullable=False),
        sa.Column("period_key", sa.String(length=32), nullable=False),
        sa.Column("source_doc_hash", sa.String(length=64), nullable=False),
        sa.Column("prompt_version", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("risk_level", sa.String(length=16), nullable=False),
        sa.Column("audit_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("fragments_count", sa.Integer(), nullable=False),
        sa.Column("generation_ms", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.ForeignKeyConstraint(
            ["issuer_id"],
            ["issuers.id"],
            name="fk_issuer_audits_issuer_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_issuer_audits")),
        sa.UniqueConstraint(
            "issuer_id",
            "source_doc_hash",
            "prompt_version",
            name="uq_issuer_audits_issuer_id_source_doc_hash_prompt_version",
        ),
        comment="Кэш ИИ-аудита финансовых отчётов эмитентов (Ollama / fallback)",
    )
    op.create_index(op.f("ix_issuer_audits_issuer_id"), "issuer_audits", ["issuer_id"])
    op.create_index(
        op.f("ix_issuer_audits_issuer_id_created_at"),
        "issuer_audits",
        ["issuer_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_issuer_audits_issuer_id_created_at"), table_name="issuer_audits")
    op.drop_index(op.f("ix_issuer_audits_issuer_id"), table_name="issuer_audits")
    op.drop_table("issuer_audits")
