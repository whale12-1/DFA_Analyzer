"""Базовый класс моделей SQLAlchemy 2.0 + общие типы колонок."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, DateTime, Enum, MetaData, Numeric, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Единый стиль именования ограничений — обязателен для предсказуемых миграций.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

MONEY = Numeric(20, 2)
RATE = Numeric(10, 6)


def enum_column[EnumT: StrEnum](enum_class: type[EnumT], name: str, *, length: int = 32) -> Enum:
    """VARCHAR + CHECK вместо нативного PG-типа: миграции проще, значения читаемы."""
    return Enum(
        enum_class,
        name=name,
        native_enum=False,
        length=length,
        validate_strings=True,
        values_callable=lambda members: [member.value for member in members],
        create_constraint=True,
    )


class Base(DeclarativeBase):
    """Декларативная база: общая metadata и naming convention."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)

    def __repr__(self) -> str:  # pragma: no cover - отладочный вывод
        identifier = getattr(self, "id", None)
        return f"<{type(self).__name__} id={identifier}>"


class TimestampMixin:
    """Технические метки времени: UTC, генерируются БД."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
        doc="Момент создания записи (UTC)",
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
        doc="Момент последнего обновления записи (UTC)",
    )


class BigIntPrimaryKeyMixin:
    """Суррогатный первичный ключ BIGSERIAL."""

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)


JsonDict = dict[str, Any]
MoneyValue = Decimal
