"""`dfa_issues` — нормализованные выпуски ЦФА (аналитическая таблица)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, Boolean, Date, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import MONEY, RATE, Base, TimestampMixin, enum_column
from domain.types import CouponType, ValidationStatus

if TYPE_CHECKING:
    from db.models.cashflow import CashFlowRecord
    from db.models.issuer import Issuer


class DfaIssue(TimestampMixin, Base):
    """Выпуск цифровых финансовых активов.

    Естественный ключ — пара (`ois_name`, `external_id`): идентификатор выпуска
    уникален внутри информационной системы (ОИС), но не между платформами.
    """

    __tablename__ = "dfa_issues"
    __table_args__ = (
        UniqueConstraint("ois_name", "external_id", name="uq_dfa_issues_ois_name_external_id"),
        Index("ix_dfa_issues_coupon_type", "coupon_type"),
        Index("ix_dfa_issues_maturity_date", "maturity_date"),
        Index("ix_dfa_issues_issuer_inn", "issuer_inn"),
        {"comment": "Нормализованные выпуски ЦФА"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ois_name: Mapped[str] = mapped_column(
        String(128), nullable=False, doc="Информационная система (ОИС): Атомайз, Мастерчейн, ..."
    )
    external_id: Mapped[str] = mapped_column(
        String(128), nullable=False, doc="Идентификатор/тикер выпуска в ОИС"
    )
    issuer_inn: Mapped[str] = mapped_column(
        String(12),
        ForeignKey("issuers.inn", ondelete="CASCADE", name="fk_dfa_issues_issuer_inn"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False, doc="Название выпуска")
    coupon_type: Mapped[CouponType] = mapped_column(
        enum_column(CouponType, "coupon_type", length=16), nullable=False
    )
    nominal: Mapped[Decimal] = mapped_column(MONEY, nullable=False, doc="Номинал, ₽")
    issue_volume: Mapped[Decimal] = mapped_column(MONEY, nullable=False, doc="Объём выпуска, ₽")
    placement_price_percent: Mapped[Decimal] = mapped_column(
        RATE,
        nullable=False,
        server_default="100",
        doc="Цена размещения в % от номинала (100 — по номиналу, <100 — дисконт)",
    )
    coupon_rate: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="Ставка купона, % годовых (фикс/флоатер: базовая)"
    )
    floater_spread: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="Спред флоатера к ключевой ставке, п.п."
    )
    assumed_key_rate: Mapped[Decimal | None] = mapped_column(
        RATE,
        nullable=True,
        doc="Допущение по ключевой ставке для моделирования флоатера, % годовых",
    )
    placement_date: Mapped[date] = mapped_column(Date, nullable=False, doc="Дата размещения (МСК)")
    maturity_date: Mapped[date] = mapped_column(Date, nullable=False, doc="Дата погашения (МСК)")
    is_qualified_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", doc="Только для квалифицированных"
    )
    has_call_option: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", doc="Есть call-опцион (досрочный выкуп)"
    )
    validation_status: Mapped[ValidationStatus] = mapped_column(
        enum_column(ValidationStatus, "validation_status", length=32),
        nullable=False,
        server_default=ValidationStatus.DRAFT.value,
        doc="Статус валидации нормализованных данных",
    )

    issuer: Mapped[Issuer] = relationship(back_populates="issues", lazy="joined")
    cashflows: Mapped[list[CashFlowRecord]] = relationship(
        back_populates="issue",
        cascade="all, delete-orphan",
        order_by="CashFlowRecord.payment_date",
        lazy="selectin",
    )
