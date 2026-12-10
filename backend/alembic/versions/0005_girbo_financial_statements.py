"""ГИР БО: ОГРН выпуска и расширенная бухотчётность эмитента.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-10 14:00:00+00:00

Что добавляется:

* ``dfa_issues.issuer_ogrn`` — ОГРН эмитента из PDF «Решение о выпуске».
  Каталоги ОИС его не публикуют, а без него нельзя восстановить ИНН по
  официальному источнику ФНС (поиск ГИР БО принимает и ОГРН). Поле заполняется
  при ``extract-pdfs``; ``NULL`` — ОГРН в документе не найден;
* ``issuer_financials``: строки баланса и ОФР, которые нужны для оценки
  долговой нагрузки и ликвидности: ``short_term_debt`` (1510),
  ``long_term_debt`` (1410), ``cash`` (1250), ``current_assets`` (1200),
  ``total_assets`` (1600); технические ``source`` (``girbo``) и ``fetched_at``;
* ``revenue``/``net_profit``/``total_debt``/``equity`` становятся ``NULL``-able:
  ГИР БО не всегда публикует строку 2110 (упрощённые формы, кредитные
  организации), и подставлять ноль вместо отсутствующей строки нельзя —
  это исказило бы риск-скоринг.

Все денежные величины — ``NUMERIC(20,2)`` в рублях (ГИР БО отдаёт тысячи
рублей, коннектор переводит их в рубли до записи).
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

MONEY_COLUMNS = ("short_term_debt", "long_term_debt", "cash", "current_assets", "total_assets")
CORE_MONEY_COLUMNS = ("revenue", "net_profit", "total_debt", "equity")


def _money() -> sa.Numeric:
    return sa.Numeric(precision=20, scale=2)


def upgrade() -> None:
    op.add_column("dfa_issues", sa.Column("issuer_ogrn", sa.String(length=15), nullable=True))
    op.create_index("ix_dfa_issues_issuer_ogrn", "dfa_issues", ["issuer_ogrn"], unique=False)

    for column in MONEY_COLUMNS:
        op.add_column("issuer_financials", sa.Column(column, _money(), nullable=True))
    op.add_column("issuer_financials", sa.Column("source", sa.String(length=32), nullable=True))
    op.add_column(
        "issuer_financials",
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=True),
    )
    for column in CORE_MONEY_COLUMNS:
        op.alter_column(
            "issuer_financials",
            column,
            existing_type=_money(),
            existing_nullable=False,
            nullable=True,
        )


def downgrade() -> None:
    # Откат к обязательным полям: отсутствующие значения заменяются нулём,
    # иначе NOT NULL на существующих данных не установить.
    for column in CORE_MONEY_COLUMNS:
        op.execute(f"update issuer_financials set {column} = 0 where {column} is null")
        op.alter_column(
            "issuer_financials",
            column,
            existing_type=_money(),
            existing_nullable=True,
            nullable=False,
        )

    op.drop_column("issuer_financials", "fetched_at")
    op.drop_column("issuer_financials", "source")
    for column in reversed(MONEY_COLUMNS):
        op.drop_column("issuer_financials", column)

    op.drop_index("ix_dfa_issues_issuer_ogrn", table_name="dfa_issues")
    op.drop_column("dfa_issues", "issuer_ogrn")
