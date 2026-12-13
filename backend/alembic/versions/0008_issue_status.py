"""Нормализованный статус выпуска ЦФА: колонка `dfa_issues.status` (этап 4В).

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-13 10:00:00+00:00

Что добавляется:

* ``dfa_issues.status`` (``VARCHAR(32)``, NULL) — нормализованный статус
  выпуска из каталога ОИС (``open``/``created``/``released``/``finished``/
  ``burned``/``stopped``/``failed``). Раньше статус терялся при нормализации,
  из-за чего скринер не мог отделить будущие/открытые размещения от погашенных
  по источнику. NULL допустим: не все коннекторы публикуют статус, тогда
  жизненный цикл определяется только по датам (`placement_date`/`maturity_date`).
* Колонка nullable и не имеет ``server_default`` — миграция безопасна для
  существующих строк (текущее поведение API не меняется, пока клиент не передал
  ``lifecycle``).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dfa_issues",
        sa.Column("status", sa.String(length=32), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("dfa_issues", "status")
