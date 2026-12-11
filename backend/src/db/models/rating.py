"""`issuer_ratings` — кредитные рейтинги эмитентов из официальных реестров.

Одно агентство = одна актуальная строка на эмитента: история рейтинговых
действий не нужна скорингу (он смотрит только текущий уровень), а
`UNIQUE (issuer_inn, agency)` делает синхронизацию идемпотентной.

Код рейтинга хранится в записи источника как есть (АКРА — ``AAA(RU)``,
Эксперт РА — ``ruAAA``): международная и национальная шкалы — разные
величины, пересчитывать их друг в друга нельзя.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base, BigIntPrimaryKeyMixin, TimestampMixin


class IssuerRating(TimestampMixin, BigIntPrimaryKeyMixin, Base):
    """Актуальный кредитный рейтинг эмитента от одного агентства."""

    __tablename__ = "issuer_ratings"
    __table_args__ = (
        UniqueConstraint("issuer_inn", "agency", name="uq_issuer_ratings_issuer_inn_agency"),
        {"comment": "Актуальные кредитные рейтинги эмитентов (АКРА, Эксперт РА)"},
    )

    issuer_inn: Mapped[str] = mapped_column(
        String(12),
        ForeignKey("issuers.inn", ondelete="CASCADE", name="fk_issuer_ratings_issuer_inn"),
        nullable=False,
        index=True,
        doc="ИНН эмитента (естественный ключ связи)",
    )
    agency: Mapped[str] = mapped_column(
        String(32), nullable=False, doc="Слаг агентства: acra, raexpert"
    )
    rating: Mapped[str] = mapped_column(
        String(32), nullable=False, doc="Код рейтинга в записи агентства: AAA(RU), ruAAA, BBB+(RU)"
    )
    outlook: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        doc="Прогноз: Стабильный, Позитивный, Негативный, Развивающийся, На пересмотре",
    )
    rating_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, doc="Дата последнего рейтингового действия (МСК)"
    )
    is_withdrawn: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
        doc="Рейтинг отозван (код при этом сохраняется как последний присвоенный)",
    )
    source_url: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Адрес карточки рейтинга/компании в источнике"
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Момент загрузки из источника (UTC)"
    )
