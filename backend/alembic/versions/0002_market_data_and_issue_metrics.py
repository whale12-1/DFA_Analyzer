"""Рыночные данные этапа 2А и материализованные метрики выпусков.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-09 09:09:40+00:00

Что добавляется:

* ``cbr_key_rates`` — история ключевой ставки ЦБ РФ (источник для флоатеров);
* ``ofz_yield_curve`` — точки кривой бескупонной доходности ОФЗ (G-curve);
* ``sync_runs`` — журнал запусков синхронизации источников;
* ``issue_metrics`` — материализованные метрики выпусков (XIRR, спреды, срок)
  с B-tree индексами по всем полям серверной сортировки скринера;
* ``moex_bonds.is_traded/turnover_rub/num_trades`` — прозрачность ликвидности
  бенчмарка: по обороту и числу сделок считается ``liquidity_tier``.

Все ставки — ``NUMERIC`` (в Python ``Decimal``), моменты времени — ``timestamptz``
в UTC, календарные даты кривой/ставки — ``DATE``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _rate() -> sa.Numeric:
    return sa.Numeric(precision=10, scale=6)


def _bps() -> sa.Numeric:
    return sa.Numeric(precision=10, scale=2)


def upgrade() -> None:
    # ------------------------------------------------------- ключевая ставка ЦБ
    op.create_table(
        "cbr_key_rates",
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("rate", _rate(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("effective_date", name=op.f("pk_cbr_key_rates")),
        comment="Ключевая ставка Банка России (веб-сервис DailyInfo)",
    )

    # ---------------------------------------------------- кривая доходности ОФЗ
    op.create_table(
        "ofz_yield_curve",
        sa.Column("curve_date", sa.Date(), nullable=False),
        sa.Column("tenor_years", sa.Numeric(precision=8, scale=4), nullable=False),
        sa.Column("ytm", _rate(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("curve_date", "tenor_years", name=op.f("pk_ofz_yield_curve")),
        comment="Кривая бескупонной доходности ОФЗ (G-curve) по датам торгов",
    )

    # ------------------------------------------------- журнал синхронизаций
    op.create_table(
        "sync_runs",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "running",
                "success",
                "failed",
                name="sync_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="running",
            nullable=False,
        ),
        sa.Column("records_processed", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sync_runs")),
        comment="Журнал запусков синхронизации (ЦБ РФ, MOEX, пересчёт метрик)",
    )
    op.create_index(
        "ix_sync_runs_source_started_at", "sync_runs", ["source", "started_at"], unique=False
    )

    # ---------------------------------------------- материализованные метрики
    op.create_table(
        "issue_metrics",
        sa.Column("issue_id", sa.BigInteger(), nullable=False),
        sa.Column("cbr_key_rate_used", _rate(), nullable=True),
        sa.Column("gross_xirr", _rate(), nullable=True),
        sa.Column("net_xirr_13", _rate(), nullable=True),
        sa.Column("net_xirr_15", _rate(), nullable=True),
        sa.Column("days_to_maturity", sa.Integer(), nullable=True),
        sa.Column("moex_benchmark_secid", sa.String(length=32), nullable=True),
        sa.Column("moex_benchmark_ytm", _rate(), nullable=True),
        sa.Column("spread_to_moex_bps", _bps(), nullable=True),
        sa.Column("ofz_benchmark_ytm", _rate(), nullable=True),
        sa.Column("spread_to_ofz_bps", _bps(), nullable=True),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["issue_id"],
            ["dfa_issues.id"],
            name="fk_issue_metrics_issue_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("issue_id", name=op.f("pk_issue_metrics")),
        comment="Материализованные метрики выпусков: XIRR, спреды, срок",
    )
    # Индексы ровно под поля серверной сортировки скринера (NULLS LAST работает
    # по обычному B-tree, отдельный индекс под NULL не нужен).
    op.create_index(
        "ix_issue_metrics_gross_xirr", "issue_metrics", ["gross_xirr"], unique=False
    )
    op.create_index(
        "ix_issue_metrics_net_xirr_13", "issue_metrics", ["net_xirr_13"], unique=False
    )
    op.create_index(
        "ix_issue_metrics_spread_to_ofz_bps", "issue_metrics", ["spread_to_ofz_bps"], unique=False
    )
    op.create_index(
        "ix_issue_metrics_spread_to_moex_bps",
        "issue_metrics",
        ["spread_to_moex_bps"],
        unique=False,
    )
    op.create_index(
        "ix_issue_metrics_days_to_maturity", "issue_metrics", ["days_to_maturity"], unique=False
    )

    # ------------------------------------- ликвидность облигаций Мосбиржи
    op.add_column(
        "moex_bonds",
        sa.Column("is_traded", sa.Boolean(), server_default="true", nullable=False),
    )
    op.add_column(
        "moex_bonds",
        sa.Column("turnover_rub", sa.Numeric(precision=20, scale=2), nullable=True),
    )
    op.add_column("moex_bonds", sa.Column("num_trades", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("moex_bonds", "num_trades")
    op.drop_column("moex_bonds", "turnover_rub")
    op.drop_column("moex_bonds", "is_traded")

    op.drop_index("ix_issue_metrics_days_to_maturity", table_name="issue_metrics")
    op.drop_index("ix_issue_metrics_spread_to_moex_bps", table_name="issue_metrics")
    op.drop_index("ix_issue_metrics_spread_to_ofz_bps", table_name="issue_metrics")
    op.drop_index("ix_issue_metrics_net_xirr_13", table_name="issue_metrics")
    op.drop_index("ix_issue_metrics_gross_xirr", table_name="issue_metrics")
    op.drop_table("issue_metrics")

    op.drop_index("ix_sync_runs_source_started_at", table_name="sync_runs")
    op.drop_table("sync_runs")
    op.drop_table("ofz_yield_curve")
    op.drop_table("cbr_key_rates")
