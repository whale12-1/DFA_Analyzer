"""Живые коннекторы ОИС: полнота данных, PDF «Решений о выпуске», demo-флаг.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-09 22:30:00+00:00

Что добавляется:

* ``issuers.is_demo`` / ``dfa_issues.is_demo`` — отделение демо-данных seed от
  живых выпусков ОИС (скринер умеет показывать «только живые»);
* ``dfa_issues.extraction_status`` — полнота нормализации: ``complete`` /
  ``needs_extraction`` / ``failed`` (разбор PDF — этап 2В);
* ``dfa_issues.source_url`` — ссылка на страницу выпуска на сайте ОИС;
* ``dfa_issues.document_raw_id`` — FK на ``raw_documents`` с PDF решения
  (``ON DELETE SET NULL``: Raw — отдельный контур);
* ``dfa_issues.issuer_name`` — наименование эмитента из каталога ОИС, пока ИНН
  не сопоставлен с индексом MOEX ISS (фейковые ИНН не генерируются);
* ``issuer_inn`` и параметры выпуска (``coupon_type``, ``nominal``,
  ``issue_volume``, ``placement_date``, ``maturity_date``) становятся
  nullable: каталоги ОИС не всегда публикуют эти поля без PDF.

Существующие строки (демо-данные этапа 1) помечаются ``is_demo = true``;
живые выпуски при повторной синхронизации получают ``is_demo = false``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEMO_INNS_SQL = "'8401005730', '3528000597', '7736050003', '7701234560'"
DEMO_OIS_SQL = "'Атомайз', 'Мастерчейн', 'Сбер ЦФА'"



def _extraction_enum() -> sa.Enum:
    return sa.Enum(
        "complete",
        "needs_extraction",
        "failed",
        name="extraction_status",
        native_enum=False,
        create_constraint=False,
        length=32,
    )


def upgrade() -> None:
    # ---------------------------------------------------------------- issuers
    op.add_column(
        "issuers",
        sa.Column("is_demo", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.execute(f"update issuers set is_demo = true where inn in ({DEMO_INNS_SQL})")

    # ------------------------------------------------------------- dfa_issues
    op.add_column(
        "dfa_issues",
        sa.Column("issuer_name", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "dfa_issues",
        sa.Column("source_url", sa.Text(), nullable=True),
    )
    op.add_column(
        "dfa_issues",
        sa.Column(
            "document_raw_id",
            sa.BigInteger(),
            nullable=True,
        ),
    )
    op.add_column(
        "dfa_issues",
        sa.Column(
            "is_demo",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "dfa_issues",
        sa.Column("extraction_status", _extraction_enum(), server_default="complete", nullable=False),
    )
    op.create_check_constraint(
        "ck_dfa_issues_extraction_status",
        "dfa_issues",
        "extraction_status in ('complete', 'needs_extraction', 'failed')",
    )
    op.create_index(
        "ix_dfa_issues_extraction_status", "dfa_issues", ["extraction_status"], unique=False
    )
    op.create_foreign_key(
        "fk_dfa_issues_document_raw_id",
        "dfa_issues",
        "raw_documents",
        ["document_raw_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # Демо-выпуски и их эмитент из каталога (чтобы UI не показывал «без эмитента»).
    op.execute(f"update dfa_issues set is_demo = true where ois_name in ({DEMO_OIS_SQL})")
    op.execute(
        "update dfa_issues as i set issuer_name = coalesce(s.short_name, s.name) "
        "from issuers as s where s.inn = i.issuer_inn"
    )

    # Параметры выпуска могут отсутствовать в каталоге ОИС (есть только в PDF).
    for column, existing_type in (
        ("issuer_inn", sa.String(length=12)),
        ("coupon_type", sa.String(length=16)),
        ("nominal", sa.Numeric(precision=20, scale=2)),
        ("issue_volume", sa.Numeric(precision=20, scale=2)),
    ):
        op.alter_column("dfa_issues", column, existing_type=existing_type, nullable=True)
    for column in ("placement_date", "maturity_date"):
        op.alter_column("dfa_issues", column, existing_type=sa.Date(), nullable=True)


def downgrade() -> None:
    # Схема до 0003 не умеет хранить выпуски без ИНН/номинала/дат: живой контур
    # откатывается вместе с миграцией (Raw-документы остаются нетронутыми).
    op.execute("delete from dfa_issues where is_demo = false")

    for column in ("placement_date", "maturity_date"):
        op.alter_column("dfa_issues", column, existing_type=sa.Date(), nullable=False)
    for column, existing_type in (
        ("issue_volume", sa.Numeric(precision=20, scale=2)),
        ("nominal", sa.Numeric(precision=20, scale=2)),
        ("coupon_type", sa.String(length=16)),
        ("issuer_inn", sa.String(length=12)),
    ):
        op.alter_column("dfa_issues", column, existing_type=existing_type, nullable=False)

    op.drop_constraint("fk_dfa_issues_document_raw_id", "dfa_issues", type_="foreignkey")
    op.drop_index("ix_dfa_issues_extraction_status", table_name="dfa_issues")
    op.drop_constraint("ck_dfa_issues_extraction_status", "dfa_issues", type_="check")
    op.drop_column("dfa_issues", "extraction_status")
    op.drop_column("dfa_issues", "is_demo")
    op.drop_column("dfa_issues", "document_raw_id")
    op.drop_column("dfa_issues", "source_url")
    op.drop_column("dfa_issues", "issuer_name")
    op.drop_column("issuers", "is_demo")
