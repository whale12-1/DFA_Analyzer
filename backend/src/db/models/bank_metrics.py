"""`issuer_bank_metrics` — отчётность и нормативы кредитных организаций (ЦБ РФ SOAP)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from db.base import MONEY, RATE, Base, TimestampMixin


class IssuerBankMetrics(TimestampMixin, Base):
    """Срез форм отчётности Банка России (F123/F135/F806/F807) для банка-эмитента.

    Все денежные суммы хранятся в рублях (``NUMERIC(20,2)``): формы ЦБ РФ
    публикуют тысячи рублей, коннектор переводит их в рубли до записи.
    """

    __tablename__ = "issuer_bank_metrics"
    __table_args__ = ({"comment": "Банковские формы и нормативы ЦБ РФ (CreditOrgInfo.asmx)"},)

    issuer_inn: Mapped[str] = mapped_column(
        String(12),
        ForeignKey("issuers.inn", ondelete="CASCADE", name="fk_issuer_bank_metrics_issuer_inn"),
        primary_key=True,
    )
    report_date: Mapped[date] = mapped_column(
        Date,
        primary_key=True,
        doc="Отчётная дата среза (обычно первое число месяца/года)",
    )
    reg_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        doc="Регистрационный номер КО в Банке России",
    )
    capital_f123: Mapped[Decimal | None] = mapped_column(
        MONEY,
        nullable=True,
        doc="Собственные средства (капитал) по форме 123, ₽",
    )
    total_assets_f806: Mapped[Decimal | None] = mapped_column(
        MONEY,
        nullable=True,
        doc="Всего активов по форме 806 (баланс), ₽",
    )
    total_liabilities_f806: Mapped[Decimal | None] = mapped_column(
        MONEY,
        nullable=True,
        doc="Всего обязательств по форме 806, ₽",
    )
    equity_f806: Mapped[Decimal | None] = mapped_column(
        MONEY,
        nullable=True,
        doc="Всего источников собственных средств по форме 806, ₽",
    )
    net_profit_f807: Mapped[Decimal | None] = mapped_column(
        MONEY,
        nullable=True,
        doc="Прибыль (убыток) за отчётный период по форме 807, ₽",
    )
    n1_0: Mapped[Decimal | None] = mapped_column(
        RATE,
        nullable=True,
        doc="Норматив достаточности капитала Н1.0, %",
    )
    n1_1: Mapped[Decimal | None] = mapped_column(
        RATE,
        nullable=True,
        doc="Норматив достаточности базового капитала Н1.1, %",
    )
    n1_2: Mapped[Decimal | None] = mapped_column(
        RATE,
        nullable=True,
        doc="Норматив достаточности основного капитала Н1.2, %",
    )
    source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="cbr_soap",
        server_default="cbr_soap",
        doc="Источник данных: cbr_soap",
    )
    fetched_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="Момент загрузки из ЦБ РФ (UTC)",
    )
