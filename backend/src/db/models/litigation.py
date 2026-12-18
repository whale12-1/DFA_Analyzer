"""`issuer_litigation_snapshots` — снимки арбитражных исков и банкротств по ИНН."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from db.base import MONEY, Base, TimestampMixin


class IssuerLitigationSnapshot(TimestampMixin, Base):
    """Агрегированный снимок арбитражных дел (ответчик) и банкротных сигналов эмитента.

    Служит одновременно для ротации суточного бюджета Checko API
    (``next_refresh_at``) и для расчёта риск-фактора ускорения исков и
    банкротного стоп-фактора в ``domain.arbitration``.
    """

    __tablename__ = "issuer_litigation_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "issuer_inn",
            "source",
            "as_of_date",
            name="uq_issuer_litigation_inn_source_date",
        ),
        Index("ix_issuer_litigation_next_refresh_at", "next_refresh_at"),
        Index("ix_issuer_litigation_issuer_inn", "issuer_inn"),
        {"comment": "Снимки арбитражных исков (ответчик) и банкротных сигналов по ИНН"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    issuer_inn: Mapped[str] = mapped_column(
        String(12),
        ForeignKey(
            "issuers.inn",
            ondelete="CASCADE",
            name="fk_issuer_litigation_snapshots_issuer_inn",
        ),
        nullable=False,
    )
    as_of_date: Mapped[date] = mapped_column(Date, nullable=False, doc="Дата среза агрегатов (МСК)")
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Момент получения данных (UTC)"
    )
    next_refresh_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Плановый срок следующего обновления (UTC)"
    )
    source: Mapped[str] = mapped_column(
        String(32), nullable=False, doc="Источник: fedresurs / checko / merged"
    )
    payload_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, doc="SHA-256 последнего ответа источника"
    )

    # --- Арбитражные иски в роли ответчика ---
    def_count_90d: Mapped[int | None] = mapped_column(
        Integer, nullable=True, doc="Число дел (ответчик) за последние 90 дней"
    )
    def_sum_90d: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Сумма исков (ответчик) за последние 90 дней, ₽"
    )
    def_count_180d: Mapped[int | None] = mapped_column(
        Integer, nullable=True, doc="Число дел (ответчик) за последние 180 дней"
    )
    def_sum_180d: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Сумма исков (ответчик) за последние 180 дней, ₽"
    )
    def_count_prev_365d: Mapped[int | None] = mapped_column(
        Integer, nullable=True, doc="Базовая линия: дел за предыдущие 365 дней"
    )
    def_sum_prev_365d: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Базовая линия: сумма исков за предыдущие 365 дней, ₽"
    )
    def_active_count: Mapped[int | None] = mapped_column(
        Integer, nullable=True, doc="Активные незавершённые дела (ответчик)"
    )
    def_active_sum: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Сумма активных незавершённых исков (ответчик), ₽"
    )
    material_threshold_used: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Применённый фильтр claim_amount_from (для банков), ₽"
    )

    # --- Банкротные сигналы ---
    bankruptcy_cases_active: Mapped[int | None] = mapped_column(
        Integer, nullable=True, doc="Активные банкротные дела (type=Б)"
    )
    fedresurs_status_code: Mapped[str | None] = mapped_column(
        String(16), nullable=True, doc="Код статуса юрлица в Федресурсе/ЕГРЮЛ"
    )
    fedresurs_is_bankrupt: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        doc="Юрлицо признано банкротом / в процедуре банкротства по Федресурсу",
    )
    fedresurs_debtor_intentions_90d: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
        doc="Число уведомлений о намерении банкротить должника за 90 дней",
    )
    fedresurs_last_debtor_intention_date: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        doc="Дата последнего подтверждённого намерения кредитора против эмитента",
    )
