"""`cashflows` — график выплат по выпуску (купон/погашение)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, Date, ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import MONEY, Base, TimestampMixin, enum_column
from domain.types import FlowType

if TYPE_CHECKING:
    from db.models.issue import DfaIssue


class CashFlowRecord(TimestampMixin, Base):
    """Запланированная выплата инвестору по выпуску ЦФА."""

    __tablename__ = "cashflows"
    __table_args__ = (
        UniqueConstraint(
            "issue_id",
            "payment_date",
            "flow_type",
            name="uq_cashflows_issue_id_payment_date_flow_type",
        ),
        {"comment": "Графики выплат по выпускам ЦФА (купон/погашение)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    issue_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("dfa_issues.id", ondelete="CASCADE", name="fk_cashflows_issue_id"),
        nullable=False,
        index=True,
    )
    payment_date: Mapped[date] = mapped_column(
        Date, nullable=False, doc="Дата выплаты по московскому времени"
    )
    amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, doc="Сумма на единицу номинала, ₽"
    )
    flow_type: Mapped[FlowType] = mapped_column(
        enum_column(FlowType, "flow_type", length=16),
        nullable=False,
        doc="Тип выплаты: coupon или redemption",
    )

    issue: Mapped[DfaIssue] = relationship(back_populates="cashflows")
