"""Рыночные ставки: ключевая ставка ЦБ РФ и кривая бескупонной доходности ОФЗ.

Таблицы заполняются коннекторами `ingestion.cbr` / `ingestion.moex` и являются
единственным источником для расчёта флоатеров (КС + спред) и G-spread к ОФЗ
(`issue_metrics.spread_to_ofz_bps`).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, Numeric
from sqlalchemy.orm import Mapped, mapped_column

from db.base import RATE, Base

#: Срок точки кривой в годах: 0.25, 0.5, 0.75, 1, 2, 3, 5, 7, 10, 15, 20, 30.
TENOR = Numeric(8, 4)


class CbrKeyRate(Base):
    """Ключевая ставка ЦБ РФ, действующая с даты ``effective_date``."""

    __tablename__ = "cbr_key_rates"
    __table_args__ = ({"comment": "Ключевая ставка Банка России (веб-сервис DailyInfo)"},)

    effective_date: Mapped[date] = mapped_column(
        Date, primary_key=True, doc="Дата вступления ставки в силу (МСК)"
    )
    rate: Mapped[Decimal] = mapped_column(RATE, nullable=False, doc="Ключевая ставка, % годовых")
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Момент получения значения (UTC)"
    )


class OfzYieldCurve(Base):
    """Точка кривой бескупонной доходности ОФЗ (MOEX ISS, эндпоинт ``zcyc``)."""

    __tablename__ = "ofz_yield_curve"
    __table_args__ = ({"comment": "Кривая бескупонной доходности ОФЗ (G-curve) по датам торгов"},)

    curve_date: Mapped[date] = mapped_column(
        Date, primary_key=True, doc="Дата кривой (день торгов MOEX)"
    )
    tenor_years: Mapped[Decimal] = mapped_column(
        TENOR, primary_key=True, doc="Срок до погашения, лет"
    )
    ytm: Mapped[Decimal] = mapped_column(RATE, nullable=False, doc="Доходность, % годовых")
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Момент получения точки (UTC)"
    )
