"""Разбор PDF: статус needs_review, юридические оговорки и заметки валидатора.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10 12:00:00+00:00

Что добавляется:

* ``dfa_issues.extraction_status`` — новое значение ``needs_review``: параметры
  извлечены из PDF, но валидатор нашёл противоречия (невалидный ИНН/ОГРН,
  несходящаяся арифметика объёма, порядок дат, PDF-скан без текстового слоя);
* ``dfa_issues.has_put_option`` — put-опцион (право владельца требовать
  досрочного погашения), ``NULL`` — в документе не упомянут;
* ``dfa_issues.has_collateral`` — обеспечение выпуска (залог/поручительство),
  ``NULL`` — в документе не указано;
* ``dfa_issues.legal_terms`` — массив оговорок с короткой точной цитатой и
  номером страницы PDF;
* ``dfa_issues.extraction_notes`` — причины вердикта валидатора;
* ``dfa_issues.extracted_at`` — момент последнего разбора документа (UTC).

Миграция идемпотентна по данным: существующие выпуски получают ``NULL`` в
новых полях и сохраняют текущий ``extraction_status``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_VALUES = "extraction_status in ('complete', 'needs_extraction', 'failed')"
NEW_VALUES = (
    "extraction_status in ('complete', 'needs_extraction', 'needs_review', 'failed')"
)


def upgrade() -> None:
    op.add_column("dfa_issues", sa.Column("has_put_option", sa.Boolean(), nullable=True))
    op.add_column("dfa_issues", sa.Column("has_collateral", sa.Boolean(), nullable=True))
    op.add_column(
        "dfa_issues",
        sa.Column("legal_terms", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "dfa_issues",
        sa.Column("extraction_notes", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "dfa_issues",
        sa.Column("extracted_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.drop_constraint("ck_dfa_issues_extraction_status", "dfa_issues", type_="check")
    op.create_check_constraint("ck_dfa_issues_extraction_status", "dfa_issues", NEW_VALUES)


def downgrade() -> None:
    # Откат статуса: выпуски, требующие ручной проверки, снова «ждут разбора».
    op.execute(
        "update dfa_issues set extraction_status = 'needs_extraction' "
        "where extraction_status = 'needs_review'"
    )
    op.drop_constraint("ck_dfa_issues_extraction_status", "dfa_issues", type_="check")
    op.create_check_constraint("ck_dfa_issues_extraction_status", "dfa_issues", OLD_VALUES)

    op.drop_column("dfa_issues", "extracted_at")
    op.drop_column("dfa_issues", "extraction_notes")
    op.drop_column("dfa_issues", "legal_terms")
    op.drop_column("dfa_issues", "has_collateral")
    op.drop_column("dfa_issues", "has_put_option")
