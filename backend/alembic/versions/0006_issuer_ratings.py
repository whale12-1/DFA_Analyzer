"""Кредитные рейтинги эмитентов: таблица `issuer_ratings` (этап 3Б-1).

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-11 08:20:00+00:00

Что добавляется:

* ``issuer_ratings`` — актуальный кредитный рейтинг эмитента от одного
  агентства (АКРА, Эксперт РА). Одно агентство = одна строка на эмитента,
  поэтому ``UNIQUE (issuer_inn, agency)`` делает синхронизацию идемпотентной
  (upsert по этому ключу); история рейтинговых действий скорингу не нужна;
* ``issuer_inn`` — FK на ``issuers.inn`` с ``ON DELETE CASCADE``: рейтинг без
  эмитента не имеет смысла, а удаление эмитента не должно ломаться на FK;
* ``rating`` — код в записи агентства (``AAA(RU)`` у АКРА, ``ruAAA`` у
  Эксперт РА): национальные шкалы разных агентств не переводятся друг в друга;
* ``outlook`` (прогноз), ``rating_date`` (дата последнего рейтингового
  действия, МСК), ``is_withdrawn`` (рейтинг отозван), ``source_url`` (адрес
  карточки), ``fetched_at`` (момент загрузки, UTC).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "issuer_ratings",
        sa.Column("issuer_inn", sa.String(length=12), nullable=False),
        sa.Column("agency", sa.String(length=32), nullable=False),
        sa.Column("rating", sa.String(length=32), nullable=False),
        sa.Column("outlook", sa.String(length=64), nullable=True),
        sa.Column("rating_date", sa.Date(), nullable=True),
        sa.Column("is_withdrawn", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.ForeignKeyConstraint(
            ["issuer_inn"],
            ["issuers.inn"],
            name="fk_issuer_ratings_issuer_inn",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_issuer_ratings")),
        sa.UniqueConstraint("issuer_inn", "agency", name="uq_issuer_ratings_issuer_inn_agency"),
        comment="Актуальные кредитные рейтинги эмитентов (АКРА, Эксперт РА)",
    )
    op.create_index(
        op.f("ix_issuer_ratings_issuer_inn"), "issuer_ratings", ["issuer_inn"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_issuer_ratings_issuer_inn"), table_name="issuer_ratings")
    op.drop_table("issuer_ratings")
