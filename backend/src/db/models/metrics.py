"""`issue_metrics` — материализованные метрики выпуска (источник для скринера).

Почему таблица, а не расчёт «на лету»: сортировка и пагинация по доходности,
спредам и сроку должны выполняться в SQL (B-tree индексы), иначе при росте базы
скринер деградирует. Метрики пересчитываются сервисом
`services.metrics.recompute_metrics` после каждой синхронизации рыночных данных —
XIRR в HTTP-хэндлере не считается (см. ADR
`docs/adr/0004-materialized-issue-metrics.md`).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from db.base import RATE, Base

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
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Момент расчёта метрик (UTC)"
    )
