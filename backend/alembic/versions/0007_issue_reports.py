"""Кэш аналитических отчётов по выпускам ЦФА: таблица `issue_reports` (этап 3В-3).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-12 10:00:00+00:00

Что добавляется:

* ``issue_reports`` — сгенерированный отчёт по выпуску ЦФА (локальная LLM
  Ollama или детерминированный fallback). Отчёт материализуется, потому что
  генерация локальной моделью занимает секунды, а карточка выпуска читается
  чаще, чем меняются исходные данные;
* ``input_hash`` — SHA-256 канонического JSON фактов выпуска: ключ кэша,
  не зависящий от порядка ключей;
* ``UNIQUE (issue_id, input_hash, prompt_version)`` — идемпотентность:
  повторная генерация по тем же фактам не создаёт дубль, а возвращает
  сохранённый отчёт (upsert через ``ON CONFLICT DO NOTHING``);
* ``ix_issue_reports_issue_id_created_at`` — быстрый «последний отчёт
  выпуска»: PostgreSQL читает B-tree в обратном направлении (``DESC``);
* ``issue_id`` — FK на ``dfa_issues.id`` с ``ON DELETE CASCADE``: отчёт без
  выпуска не имеет смысла;
* ``source`` — ``ollama`` или ``fallback``; ``model_name`` — имя модели или
  детерминированного генератора; ``generation_ms`` — время генерации;
* ``report_json`` (JSONB) — структура AnalystReportContent;
  ``prompt_version`` (сейчас ``v1``) отделяет отчёты, сделанные по разным
  промптам/схемам.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "issue_reports",
        sa.Column("issue_id", sa.BigInteger(), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("prompt_version", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("model_name", sa.String(length=128), nullable=False),
        sa.Column("report_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("generation_ms", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.ForeignKeyConstraint(
            ["issue_id"],
            ["dfa_issues.id"],
            name="fk_issue_reports_issue_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_issue_reports")),
        sa.UniqueConstraint(
            "issue_id",
            "input_hash",
            "prompt_version",
            name="uq_issue_reports_issue_id_input_hash_prompt_version",
        ),
        comment="Кэш аналитических отчётов по выпускам ЦФА (Ollama / fallback)",
    )
    op.create_index(op.f("ix_issue_reports_issue_id"), "issue_reports", ["issue_id"], unique=False)
    op.create_index(
        op.f("ix_issue_reports_issue_id_created_at"),
        "issue_reports",
        ["issue_id", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_issue_reports_issue_id_created_at"), table_name="issue_reports")
    op.drop_index(op.f("ix_issue_reports_issue_id"), table_name="issue_reports")
    op.drop_table("issue_reports")
