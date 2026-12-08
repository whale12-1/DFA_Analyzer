"""Начальная схема DFA Analyzer: сырые данные, эмитенты, выпуски, графики, бенчмарки.

Revision ID: 0001
Revises:
Create Date: 2026-12-08 20:52:57+00:00

Структура сознательно разделена на два контура:

* **Raw** — ``raw_documents``: неизменяемые снимки источников (JSONB + sha256),
  сырьё для будущего извлечения данных (Extraction);
* **Аналитический** — ``issuers``, ``issuer_financials``, ``dfa_issues``,
  ``cashflows``, ``moex_bonds``: нормализованные данные, по которым считаются
  доходность, спред и риск.

Все денежные величины — ``NUMERIC`` (в Python им соответствуют ``Decimal``);
все моменты времени — ``timestamptz`` (UTC).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _money() -> sa.Numeric:
    return sa.Numeric(precision=20, scale=2)


def _rate() -> sa.Numeric:
    return sa.Numeric(precision=10, scale=6)


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
    ]


def upgrade() -> None:
    # ---------------------------------------------------------------- issuers
    op.create_table(
        "issuers",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("inn", sa.String(length=12), nullable=False),
        sa.Column("name", sa.String(length=512), nullable=False),
        sa.Column("short_name", sa.String(length=256), nullable=True),
        sa.Column("ogrn", sa.String(length=15), nullable=True),
        sa.Column("credit_rating", sa.String(length=32), nullable=True),
        sa.Column(
            "risk_level",
            sa.Enum(
                "low",
                "medium",
                "high",
                name="risk_level",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="medium",
            nullable=False,
        ),
        sa.Column(
            "risk_reasons",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default="[]",
            nullable=False,
        ),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_issuers")),
        comment="Эмитенты ЦФА и облигаций (ИНН — естественный ключ)",
    )
    op.create_index(op.f("ix_issuers_inn"), "issuers", ["inn"], unique=True)

    # --------------------------------------------------------- raw_documents
    op.create_table(
        "raw_documents",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("external_id", sa.String(length=256), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("storage_path", sa.String(length=512), nullable=False),
        sa.Column(
            "content_type", sa.String(length=128), server_default="application/json", nullable=False
        ),
        sa.Column("raw_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_raw_documents")),
        sa.UniqueConstraint(
            "source", "external_id", "sha256", name="uq_raw_documents_source_external_sha"
        ),
        comment="Сырые документы источников (ОИС, ЕГРЮЛ, Мосбиржа, ГИР БО)",
    )
    op.create_index("ix_raw_documents_fetched_at", "raw_documents", ["fetched_at"], unique=False)
    op.create_index(
        "ix_raw_documents_source_external_id",
        "raw_documents",
        ["source", "external_id"],
        unique=False,
    )

    # ------------------------------------------------------------- dfa_issues
    op.create_table(
        "dfa_issues",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("ois_name", sa.String(length=128), nullable=False),
        sa.Column("external_id", sa.String(length=128), nullable=False),
        sa.Column("issuer_inn", sa.String(length=12), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column(
            "coupon_type",
            sa.Enum(
                "fixed",
                "floater",
                "discount",
                name="coupon_type",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("nominal", _money(), nullable=False),
        sa.Column("issue_volume", _money(), nullable=False),
        sa.Column("placement_price_percent", _rate(), server_default="100", nullable=False),
        sa.Column("coupon_rate", _rate(), nullable=True),
        sa.Column("floater_spread", _rate(), nullable=True),
        sa.Column("assumed_key_rate", _rate(), nullable=True),
        sa.Column("placement_date", sa.Date(), nullable=False),
        sa.Column("maturity_date", sa.Date(), nullable=False),
        sa.Column("is_qualified_only", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("has_call_option", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "validation_status",
            sa.Enum(
                "draft",
                "validated",
                "requires_review",
                "rejected",
                name="validation_status",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            server_default="draft",
            nullable=False,
        ),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["issuer_inn"], ["issuers.inn"], name="fk_dfa_issues_issuer_inn", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_dfa_issues")),
        sa.UniqueConstraint("ois_name", "external_id", name="uq_dfa_issues_ois_name_external_id"),
        comment="Нормализованные выпуски ЦФА",
    )
    op.create_index("ix_dfa_issues_coupon_type", "dfa_issues", ["coupon_type"], unique=False)
    op.create_index("ix_dfa_issues_issuer_inn", "dfa_issues", ["issuer_inn"], unique=False)
    op.create_index("ix_dfa_issues_maturity_date", "dfa_issues", ["maturity_date"], unique=False)

    # ------------------------------------------------------ issuer_financials
    op.create_table(
        "issuer_financials",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("issuer_inn", sa.String(length=12), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("revenue", _money(), nullable=False),
        sa.Column("net_profit", _money(), nullable=False),
        sa.Column("total_debt", _money(), nullable=False),
        sa.Column("equity", _money(), nullable=False),
        sa.Column("active_lawsuits_sum", _money(), server_default="0", nullable=False),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["issuer_inn"],
            ["issuers.inn"],
            name="fk_issuer_financials_issuer_inn",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_issuer_financials")),
        sa.UniqueConstraint("issuer_inn", "year", name="uq_issuer_financials_issuer_inn_year"),
        comment="Финансовые показатели эмитентов по годам (ГИР БО)",
    )
    op.create_index(
        op.f("ix_issuer_financials_issuer_inn"), "issuer_financials", ["issuer_inn"], unique=False
    )

    # ------------------------------------------------------------- moex_bonds
    op.create_table(
        "moex_bonds",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("secid", sa.String(length=32), nullable=False),
        sa.Column("issuer_inn", sa.String(length=12), nullable=False),
        sa.Column("short_name", sa.String(length=256), nullable=False),
        sa.Column("ytm", _rate(), nullable=False),
        sa.Column("maturity_date", sa.Date(), nullable=False),
        sa.Column(
            "liquidity_tier",
            sa.Enum(
                "high",
                "medium",
                "low",
                name="liquidity_tier",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            server_default="medium",
            nullable=False,
        ),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["issuer_inn"], ["issuers.inn"], name="fk_moex_bonds_issuer_inn", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_moex_bonds")),
        sa.UniqueConstraint("secid", name=op.f("uq_moex_bonds_secid")),
        comment="Облигации эмитентов на Мосбирже (бенчмарки доходности)",
    )
    op.create_index("ix_moex_bonds_issuer_inn", "moex_bonds", ["issuer_inn"], unique=False)
    op.create_index("ix_moex_bonds_maturity_date", "moex_bonds", ["maturity_date"], unique=False)

    # -------------------------------------------------------------- cashflows
    op.create_table(
        "cashflows",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("issue_id", sa.BigInteger(), nullable=False),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column("amount", _money(), nullable=False),
        sa.Column(
            "flow_type",
            sa.Enum(
                "coupon",
                "redemption",
                name="flow_type",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        *_timestamps(),
        sa.ForeignKeyConstraint(
            ["issue_id"], ["dfa_issues.id"], name="fk_cashflows_issue_id", ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cashflows")),
        sa.UniqueConstraint(
            "issue_id",
            "payment_date",
            "flow_type",
            name="uq_cashflows_issue_id_payment_date_flow_type",
        ),
        comment="Графики выплат по выпускам ЦФА (купон/погашение)",
    )
    op.create_index(op.f("ix_cashflows_issue_id"), "cashflows", ["issue_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_cashflows_issue_id"), table_name="cashflows")
    op.drop_table("cashflows")
    op.drop_index("ix_moex_bonds_maturity_date", table_name="moex_bonds")
    op.drop_index("ix_moex_bonds_issuer_inn", table_name="moex_bonds")
    op.drop_table("moex_bonds")
    op.drop_index(op.f("ix_issuer_financials_issuer_inn"), table_name="issuer_financials")
    op.drop_table("issuer_financials")
    op.drop_index("ix_dfa_issues_maturity_date", table_name="dfa_issues")
    op.drop_index("ix_dfa_issues_issuer_inn", table_name="dfa_issues")
    op.drop_index("ix_dfa_issues_coupon_type", table_name="dfa_issues")
    op.drop_table("dfa_issues")
    op.drop_index("ix_raw_documents_source_external_id", table_name="raw_documents")
    op.drop_index("ix_raw_documents_fetched_at", table_name="raw_documents")
    op.drop_table("raw_documents")
    op.drop_index(op.f("ix_issuers_inn"), table_name="issuers")
    op.drop_table("issuers")
