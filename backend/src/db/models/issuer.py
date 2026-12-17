"""`issuers` + `issuer_financials` — эмитенты и их отчётность (ГИР БО).

ИНН — естественный ключ связи между сырыми данными, нормализованными выпусками
и облигациями Мосбиржи. Хранится строкой: ведущие нули значимы.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import MONEY, Base, TimestampMixin, enum_column
from domain.types import RiskLevel

if TYPE_CHECKING:
    from db.models.issue import DfaIssue
    from db.models.moex import MoexBond
    from db.models.rating import IssuerRating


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
    moex_bond_gspread_bps: Mapped[Decimal | None] = mapped_column(
        Numeric(10, 2),
        nullable=True,
        doc=(
            "Медианный G-spread биржевых облигаций эмитента к кривой ОФЗ, б.п. "
            "(рыночный барометр кредитного риска, этап 5.1)"
        ),
    )
    moex_bond_count: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        doc="Сколько облигаций эмитента участвовало в расчёте медианного G-spread",
    )
    moex_bond_gspread_clamped: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        doc=(
            "true — срок хотя бы одной бумаги вне диапазона теноров кривой ОФЗ "
            "(доходность ОФЗ взята по краю кривой, спред приблизительный)"
        ),
    )
    moex_bond_updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="Момент расчёта рыночного G-spread облигаций (UTC)",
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
    ratings: Mapped[list[IssuerRating]] = relationship(
        cascade="all, delete-orphan",
        order_by="IssuerRating.agency",
        lazy="selectin",
        doc="Действующие и отозванные рейтинги АКРА / Эксперт РА (`issuer_ratings`)",
    )


class IssuerFinancial(TimestampMixin, Base):
    """Годовая финансовая отчётность эмитента (нормализованная выжимка ГИР БО).

    Все суммы — в рублях (ГИР БО публикует тысячи рублей, коннектор переводит
    их в рубли до записи). Строка отчётности может отсутствовать в форме
    (упрощённая отчётность, кредитные организации), поэтому поля ``NULL``-able:
    ноль вместо отсутствующего значения исказил бы риск-скоринг.
    """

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
    revenue: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Выручка (строка 2110), ₽"
    )
    net_profit: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Чистая прибыль (строка 2400), ₽"
    )
    total_debt: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Совокупный долг (1410 + 1510), ₽"
    )
    short_term_debt: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Краткосрочные заёмные средства (строка 1510), ₽"
    )
    long_term_debt: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Долгосрочные заёмные средства (строка 1410), ₽"
    )
    equity: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Собственный капитал (строка 1300), ₽"
    )
    cash: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Денежные средства и эквиваленты (строка 1250), ₽"
    )
    current_assets: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Оборотные активы (строка 1200), ₽"
    )
    total_assets: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Итого активы (строка 1600), ₽"
    )
    interest_expense: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Проценты к уплате (строка 2330), ₽ — знаменатель покрытия"
    )
    profit_before_tax: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Прибыль до налогообложения (строка 2300), ₽ — база EBIT"
    )
    receivables: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Дебиторская задолженность (строка 1230), ₽"
    )
    active_lawsuits_sum: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, server_default="0", doc="Сумма активных судебных исков, ₽"
    )
    source: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        doc="Источник данных: girbo (ГИР БО ФНС); NULL — демо-данные seed",
    )
    fetched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="Момент загрузки отчётности из источника (UTC)",
    )

    issuer: Mapped[Issuer] = relationship(back_populates="financials")
