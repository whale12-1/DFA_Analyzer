"""`issuers` + `issuer_financials` — эмитенты и их отчётность (ГИР БО).

ИНН — естественный ключ связи между сырыми данными, нормализованными выпусками
и облигациями Мосбиржи. Хранится строкой: ведущие нули значимы.
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import BigInteger, Boolean, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import MONEY, Base, TimestampMixin, enum_column
from domain.types import RiskLevel

if TYPE_CHECKING:
    from db.models.issue import DfaIssue
    from db.models.moex import MoexBond


class Issuer(TimestampMixin, Base):
    """Юридическое лицо — эмитент ЦФА."""

    __tablename__ = "issuers"
    __table_args__ = ({"comment": "Эмитенты ЦФА и облигаций (ИНН — естественный ключ)"},)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    inn: Mapped[str] = mapped_column(
        String(12), nullable=False, unique=True, index=True, doc="ИНН (10 или 12 цифр)"
    )
    name: Mapped[str] = mapped_column(String(512), nullable=False, doc="Полное наименование")
    short_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    ogrn: Mapped[str | None] = mapped_column(String(15), nullable=True, doc="ОГРН")
    credit_rating: Mapped[str | None] = mapped_column(
        String(32), nullable=True, doc="Кредитный рейтинг (АКРА/Эксперт РА), например ruAA+"
    )
    risk_level: Mapped[RiskLevel] = mapped_column(
        enum_column(RiskLevel, "risk_level", length=16),
        nullable=False,
        default=RiskLevel.MEDIUM,
        server_default=RiskLevel.MEDIUM.value,
        doc="Уровень риска («светофор») по результатам скоринга",
    )
    risk_reasons: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default="[]",
        doc="Массив причин риска: [{code, text, points}]",
    )
    is_demo: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
        doc="Демонстрационные данные seed (не относятся к живому рынку)",
    )

    financials: Mapped[list[IssuerFinancial]] = relationship(
        back_populates="issuer",
        cascade="all, delete-orphan",
        order_by="IssuerFinancial.year.desc()",
        lazy="selectin",
    )
    issues: Mapped[list[DfaIssue]] = relationship(
        back_populates="issuer",
        cascade="all, delete-orphan",
        order_by="DfaIssue.maturity_date",
        lazy="selectin",
    )
    moex_bonds: Mapped[list[MoexBond]] = relationship(
        back_populates="issuer",
        cascade="all, delete-orphan",
        order_by="MoexBond.ytm",
        lazy="selectin",
    )


class IssuerFinancial(TimestampMixin, Base):
    """Годовая финансовая отчётность эмитента (нормализованная выжимка ГИР БО)."""

    __tablename__ = "issuer_financials"
    __table_args__ = (
        UniqueConstraint("issuer_inn", "year", name="uq_issuer_financials_issuer_inn_year"),
        {"comment": "Финансовые показатели эмитентов по годам (ГИР БО)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    issuer_inn: Mapped[str] = mapped_column(
        String(12),
        ForeignKey("issuers.inn", ondelete="CASCADE", name="fk_issuer_financials_issuer_inn"),
        nullable=False,
        index=True,
    )
    year: Mapped[int] = mapped_column(Integer, nullable=False, doc="Отчётный год")
    revenue: Mapped[Decimal] = mapped_column(MONEY, nullable=False, doc="Выручка, ₽")
    net_profit: Mapped[Decimal] = mapped_column(MONEY, nullable=False, doc="Чистая прибыль, ₽")
    total_debt: Mapped[Decimal] = mapped_column(MONEY, nullable=False, doc="Совокупный долг, ₽")
    equity: Mapped[Decimal] = mapped_column(MONEY, nullable=False, doc="Собственный капитал, ₽")
    active_lawsuits_sum: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, server_default="0", doc="Сумма активных судебных исков, ₽"
    )

    issuer: Mapped[Issuer] = relationship(back_populates="financials")
