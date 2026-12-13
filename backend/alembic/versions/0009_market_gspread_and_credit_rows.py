"""Рыночный G-spread эмитента и кредитные строки ГИР БО (этап 5.1).

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-13 12:00:00+00:00

Что добавляется:

* ``issuers.moex_bond_gspread_bps`` (``NUMERIC(10, 2)``, NULL) — медианный
  G-spread торгуемых облигаций эмитента к кривой ОФЗ, б.п. (рыночный барометр
  кредитного риска);
* ``issuers.moex_bond_count`` (``INTEGER``, NULL) — сколько бумаг участвовало
  в расчёте медианы;
* ``issuers.moex_bond_updated_at`` (``TIMESTAMPTZ``, NULL) — момент расчёта;
* ``issuer_financials.interest_expense`` (строка ОФР 2330), ``profit_before_tax``
  (строка 2300) и ``receivables`` (баланс, строка 1230) — nullable-расширение
  выжимки ГИР БО для покрытия процентов и нагрузки дебиторкой. Старые строки
  остаются валидными: отсутствие значения — ``NULL``, а не фиктивный ноль.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "issuers",
        sa.Column("moex_bond_gspread_bps", sa.Numeric(precision=10, scale=2), nullable=True),
    )
    op.add_column("issuers", sa.Column("moex_bond_count", sa.Integer(), nullable=True))
    op.add_column(
        "issuers",
        sa.Column("moex_bond_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "issuer_financials",
        sa.Column("interest_expense", sa.Numeric(precision=20, scale=2), nullable=True),
    )
    op.add_column(
        "issuer_financials",
        sa.Column("profit_before_tax", sa.Numeric(precision=20, scale=2), nullable=True),
    )
    op.add_column(
        "issuer_financials",
        sa.Column("receivables", sa.Numeric(precision=20, scale=2), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("issuer_financials", "receivables")
    op.drop_column("issuer_financials", "profit_before_tax")
    op.drop_column("issuer_financials", "interest_expense")
    op.drop_column("issuers", "moex_bond_updated_at")
    op.drop_column("issuers", "moex_bond_count")
    op.drop_column("issuers", "moex_bond_gspread_bps")
