"""Отслеживание sha256 документа и версии экстрактора в `dfa_issues`.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-18 18:15:00+00:00

Что добавляется:

* ``dfa_issues.extracted_document_sha256`` (``VARCHAR(64)``, NULL) — SHA-256
  бинарного документа из ``raw_documents``, по которому выполнен последний
  детерминированный разбор: позволяет включать ``needs_review`` и
  ``needs_extraction`` в конвейер без бесконечного повторного разбора сканов
  и неподдерживаемых ``.doc``;
* ``dfa_issues.extractor_version`` (``VARCHAR(32)``, NULL) — версия
  детерминированного экстрактора на момент разбора: при обновлении правил
  парсера в Фазе 2 достаточно увеличить версию экстрактора, чтобы старые
  документы с неизменным ``sha256`` переразобрались автоматически.

Колонки nullable и внутренние для backend-конвейера (API-контракт не меняется).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dfa_issues",
        sa.Column("extracted_document_sha256", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "dfa_issues",
        sa.Column("extractor_version", sa.String(length=32), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("dfa_issues", "extractor_version")
    op.drop_column("dfa_issues", "extracted_document_sha256")
