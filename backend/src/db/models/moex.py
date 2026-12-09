"""`moex_bonds` — облигации эмитента на Мосбирже: бенчмарк для расчёта премии ЦФА."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import BigInteger, Boolean, Date, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import MONEY, RATE, Base, TimestampMixin, enum_column
from domain.types import LiquidityTier

if TYPE_CHECKING:
    from db.models.issuer import Issuer


class MoexBond(TimestampMixin, Base):
    """Биржевая облигация того же эмитента — эталон для расчёта спреда."""

    __tablename__ = "moex_bonds"
    __table_args__ = (
        Index("ix_moex_bonds_issuer_inn", "issuer_inn"),
        Index("ix_moex_bonds_maturity_date", "maturity_date"),
        {"comment": "Облигации эмитентов на Мосбирже (бенчмарки доходности)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    secid: Mapped[str] = mapped_column(
        String(32), nullable=False, unique=True, doc="Код бумаги на Мосбирже (SECID)"
    )
    issuer_inn: Mapped[str] = mapped_column(
        String(12),
        ForeignKey("issuers.inn", ondelete="CASCADE", name="fk_moex_bonds_issuer_inn"),
        nullable=False,
    )
    short_name: Mapped[str] = mapped_column(String(256), nullable=False)
    ytm: Mapped[Decimal] = mapped_column(
        RATE, nullable=False, doc="Доходность к погашению (YTM), % годовых"
    )
    maturity_date: Mapped[date] = mapped_column(Date, nullable=False, doc="Дата погашения")
    liquidity_tier: Mapped[LiquidityTier] = mapped_column(
        enum_column(LiquidityTier, "liquidity_tier", length=16),
        nullable=False,
        server_default=LiquidityTier.MEDIUM.value,
        doc="Оценка ликвидности: high/medium/low",
    )
    is_traded: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="true",
        doc="Признак торгуемости на дату выгрузки MOEX (is_traded)",
    )
    turnover_rub: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Дневной оборот, ₽ (VALTODAY) — основа liquidity_tier"
    )
    num_trades: Mapped[int | None] = mapped_column(
        Integer, nullable=True, doc="Количество сделок за день (NUMTRADES)"
    )

    issuer: Mapped[Issuer] = relationship(back_populates="moex_bonds")
