"""Качество метрик: клэмпинг кривой ОФЗ, причина пропуска, источник ключевой ставки.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-17 09:00:00+00:00

Что добавляется:

* ``issue_metrics.metrics_skip_reason`` (``VARCHAR(32)``, NULL) — причина, по
  которой метрики выпуска не рассчитаны или неполны (``needs_extraction``,
  ``needs_review``, ``failed``, ``incomplete_data``, ``calculation_error``,
  ``matured``, ``missing_ofz_curve``, ``missing_benchmark``): отсутствие метрики
  больше не выглядит как «ноль»;
* ``issue_metrics.key_rate_source`` (``VARCHAR(16)``, NULL) — источник ключевой
  ставки флоатера: ``cbr`` (живая ставка ЦБ), ``assumed`` (допущение выпуска),
  ``missing`` (ставки нет, купоны не пересчитаны);
* ``issue_metrics.ofz_curve_clamped`` (``BOOLEAN``, NULL) — G-spread к ОФЗ
  «зажат» краем кривой (срок вне диапазона теноров), это приблизительный
  ориентир, а не точный спред;
* ``issue_metrics.ofz_curve_date`` (``DATE``, NULL) — дата кривой ОФЗ, по которой
  посчитан G-spread;
* ``issue_metrics.rates_as_of`` (``DATE``, NULL) — дата, на которую сопоставлены
  рыночные ориентиры (``as_of`` расчёта или дата размещения для будущих
  выпусков): разграничивает доходность/спред на момент размещения и на текущую
  дату;
* ``issuers.moex_bond_gspread_clamped`` (``BOOLEAN``, NULL) — рыночный G-spread
  эмитента упирается в край кривой ОФЗ.

Колонки nullable и без ``server_default`` — миграция безопасна для существующих
строк, значения заполняются следующим ``recompute`` / ``sync-market``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "issue_metrics",
        sa.Column(
            "metrics_skip_reason",
            sa.Enum(
                "needs_extraction",
                "needs_review",
                "failed",
                "incomplete_data",
                "calculation_error",
                "matured",
                "missing_ofz_curve",
                "missing_benchmark",
                name="metrics_skip_reason",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "issue_metrics",
        sa.Column(
            "key_rate_source",
            sa.Enum(
                "cbr",
                "assumed",
                "missing",
                name="key_rate_source",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "issue_metrics",
        sa.Column("ofz_curve_clamped", sa.Boolean(), nullable=True),
    )
    op.add_column(
        "issue_metrics",
        sa.Column("ofz_curve_date", sa.Date(), nullable=True),
    )
    op.add_column(
        "issue_metrics",
        sa.Column("rates_as_of", sa.Date(), nullable=True),
    )
    op.add_column(
        "issuers",
        sa.Column("moex_bond_gspread_clamped", sa.Boolean(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("issuers", "moex_bond_gspread_clamped")
    op.drop_column("issue_metrics", "rates_as_of")
    op.drop_column("issue_metrics", "ofz_curve_date")
    op.drop_column("issue_metrics", "ofz_curve_clamped")
    op.drop_column("issue_metrics", "key_rate_source")
    op.drop_column("issue_metrics", "metrics_skip_reason")
