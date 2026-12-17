"""`issue_metrics` — материализованные метрики выпуска (источник для скринера).

Почему таблица, а не расчёт «на лету»: сортировка и пагинация по доходности,
спредам и сроку должны выполняться в SQL (B-tree индексы), иначе при росте базы
скринер деградирует. Метрики пересчитываются сервисом
`services.metrics.recompute_metrics` после каждой синхронизации рыночных данных —
XIRR в HTTP-хэндлере не считается (см. ADR
`docs/adr/0004-materialized-issue-metrics.md`).

Строка создаётся и для выпусков, по которым метрики не рассчитаны: тогда все
числовые поля ``NULL``, а причина видна в ``metrics_skip_reason`` (``needs_extraction``
/ ``needs_review`` / ``matured`` / ``missing_ofz_curve`` / ...). Отсутствие метрики
не выглядит как ноль.
"""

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
    Numeric,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from db.base import RATE, Base, enum_column
from domain.types import KeyRateSource, MetricsSkipReason

#: Спреды в базисных пунктах (целые значения, допускаем копейки б.п. на будущее).
BPS = Numeric(10, 2)


class IssueMetrics(Base):
    """Готовая аналитика по выпуску ЦФА на момент ``computed_at``."""

    __tablename__ = "issue_metrics"
    __table_args__ = (
        Index("ix_issue_metrics_gross_xirr", "gross_xirr"),
        Index("ix_issue_metrics_net_xirr_13", "net_xirr_13"),
        Index("ix_issue_metrics_spread_to_ofz_bps", "spread_to_ofz_bps"),
        Index("ix_issue_metrics_spread_to_moex_bps", "spread_to_moex_bps"),
        Index("ix_issue_metrics_days_to_maturity", "days_to_maturity"),
        {"comment": "Материализованные метрики выпусков: XIRR, спреды, срок"},
    )

    issue_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("dfa_issues.id", ondelete="CASCADE", name="fk_issue_metrics_issue_id"),
        primary_key=True,
        doc="Выпуск ЦФА",
    )
    cbr_key_rate_used: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="Ключевая ставка ЦБ, использованная в расчёте, %"
    )
    key_rate_source: Mapped[KeyRateSource | None] = mapped_column(
        enum_column(KeyRateSource, "key_rate_source", length=16),
        nullable=True,
        doc=(
            "Источник ключевой ставки флоатера: cbr — ставка ЦБ, "
            "assumed — допущение выпуска, missing — ставки нет"
        ),
    )
    gross_xirr: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="Эффективная доходность (XIRR) до НДФЛ, %"
    )
    net_xirr_13: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="XIRR после НДФЛ по плоской ставке 13%"
    )
    net_xirr_15: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="XIRR после НДФЛ по плоской ставке 15%"
    )
    days_to_maturity: Mapped[int | None] = mapped_column(
        Integer, nullable=True, doc="Дней до погашения на дату расчёта"
    )
    moex_benchmark_secid: Mapped[str | None] = mapped_column(
        String(32), nullable=True, doc="Выбранный бенчмарк на Мосбирже (SECID)"
    )
    moex_benchmark_ytm: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="YTM бенчмарка Мосбиржи, % годовых"
    )
    spread_to_moex_bps: Mapped[Decimal | None] = mapped_column(
        BPS, nullable=True, doc="Премия ЦФА к облигации эмитента, б.п."
    )
    ofz_benchmark_ytm: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="Интерполированная доходность ОФЗ сопоставимого срока, %"
    )
    spread_to_ofz_bps: Mapped[Decimal | None] = mapped_column(
        BPS, nullable=True, doc="G-spread ЦФА к кривой ОФЗ, б.п."
    )
    ofz_curve_clamped: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        doc=(
            "true — срок выпуска вне диапазона теноров кривой ОФЗ, доходность "
            "взята по краю кривой (G-spread приблизительный)"
        ),
    )
    ofz_curve_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, doc="Дата кривой ОФЗ, по которой посчитан G-spread"
    )
    rates_as_of: Mapped[date | None] = mapped_column(
        Date,
        nullable=True,
        doc=(
            "Дата, на которую сопоставлены рыночные ориентиры: as_of расчёта "
            "или дата размещения для ещё не размещённых выпусков"
        ),
    )
    metrics_skip_reason: Mapped[MetricsSkipReason | None] = mapped_column(
        enum_column(MetricsSkipReason, "metrics_skip_reason", length=32),
        nullable=True,
        doc=(
            "Причина, по которой метрики не рассчитаны или неполны: "
            "needs_extraction / needs_review / failed / incomplete_data / "
            "calculation_error / matured / missing_ofz_curve / missing_benchmark"
        ),
    )
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Момент расчёта метрик (UTC)"
    )
