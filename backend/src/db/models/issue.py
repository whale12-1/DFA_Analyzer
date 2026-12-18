"""`dfa_issues` — нормализованные выпуски ЦФА (аналитическая таблица)."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from db.base import MONEY, RATE, Base, TimestampMixin, enum_column
from domain.types import (
    CouponType,
    DocumentUnavailableReason,
    ExtractionStatus,
    InstrumentKind,
    ValidationStatus,
)

if TYPE_CHECKING:
    from db.models.cashflow import CashFlowRecord
    from db.models.issuer import Issuer


class DfaIssue(TimestampMixin, Base):
    """Выпуск цифровых финансовых активов.

    Естественный ключ — пара (`ois_name`, `external_id`): идентификатор выпуска
    уникален внутри информационной системы (ОИС), но не между платформами.

    Поля ``nominal``/``issue_volume``/``coupon_type``/даты допускают ``NULL``:
    каталог ОИС может не публиковать параметры выпуска (они есть только в PDF
    «Решения о выпуске»). Такой выпуск сохраняется со статусом
    ``extraction_status = needs_extraction`` и без графика выплат — числа не
    выдумываются (этап 2Б, `docs/ois-connectors.md`).
    """

    __tablename__ = "dfa_issues"
    __table_args__ = (
        UniqueConstraint("ois_name", "external_id", name="uq_dfa_issues_ois_name_external_id"),
        Index("ix_dfa_issues_coupon_type", "coupon_type"),
        Index("ix_dfa_issues_maturity_date", "maturity_date"),
        Index("ix_dfa_issues_issuer_inn", "issuer_inn"),
        Index("ix_dfa_issues_issuer_ogrn", "issuer_ogrn"),
        Index("ix_dfa_issues_extraction_status", "extraction_status"),
        Index("ix_dfa_issues_document_unavailable_reason", "document_unavailable_reason"),
        Index("ix_dfa_issues_instrument_kind", "instrument_kind"),
        {"comment": "Нормализованные выпуски ЦФА"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ois_name: Mapped[str] = mapped_column(
        String(128), nullable=False, doc="Информационная система (ОИС): Атомайз, Мастерчейн, ..."
    )
    external_id: Mapped[str] = mapped_column(
        String(128), nullable=False, doc="Идентификатор/тикер выпуска в ОИС"
    )
    issuer_inn: Mapped[str | None] = mapped_column(
        String(12),
        ForeignKey("issuers.inn", ondelete="CASCADE", name="fk_dfa_issues_issuer_inn"),
        nullable=True,
        doc="ИНН эмитента (NULL, если источник его не сообщил — фейковые ИНН запрещены)",
    )
    issuer_name: Mapped[str | None] = mapped_column(
        String(512),
        nullable=True,
        doc="Наименование эмитента из каталога ОИС (пока ИНН не сопоставлен)",
    )
    issuer_ogrn: Mapped[str | None] = mapped_column(
        String(15),
        nullable=True,
        doc="ОГРН эмитента из PDF «Решение о выпуске» (нужен для поиска ИНН в ГИР БО)",
    )
    title: Mapped[str] = mapped_column(String(512), nullable=False, doc="Название выпуска")
    coupon_type: Mapped[CouponType | None] = mapped_column(
        enum_column(CouponType, "coupon_type", length=16),
        nullable=True,
        doc="Тип купона (NULL до извлечения параметров из PDF)",
    )
    nominal: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Номинал, ₽ (NULL — источник не сообщил)"
    )
    issue_volume: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Объём выпуска, ₽"
    )
    placement_price_percent: Mapped[Decimal] = mapped_column(
        RATE,
        nullable=False,
        server_default="100",
        doc="Цена размещения в % от номинала (100 — по номиналу, <100 — дисконт)",
    )
    coupon_rate: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="Ставка купона, % годовых (фикс/флоатер: базовая)"
    )
    floater_spread: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="Спред флоатера к ключевой ставке, п.п."
    )
    assumed_key_rate: Mapped[Decimal | None] = mapped_column(
        RATE,
        nullable=True,
        doc="Допущение по ключевой ставке для моделирования флоатера, % годовых",
    )
    placement_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, doc="Дата размещения (МСК)"
    )
    subscription_end_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc=(
            "Момент окончания сбора заявок из каталога ОИС (UTC), этап 6.1: "
            "радар скорых размещений показывает по нему остаток времени"
        ),
    )
    maturity_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, doc="Дата погашения (МСК)"
    )
    is_qualified_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", doc="Только для квалифицированных"
    )
    has_call_option: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", doc="Есть call-опцион (досрочный выкуп)"
    )
    has_put_option: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        doc="Есть put-опцион (досрочное погашение по требованию владельца); NULL — не упомянут",
    )
    has_collateral: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        doc="Выпуск обеспечен (залог/поручительство); NULL — в документе не указано",
    )
    legal_terms: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSONB,
        nullable=True,
        doc="Юридические оговорки из PDF: [{code, title, detected, quote, page}]",
    )
    extraction_notes: Mapped[list[dict[str, str]] | None] = mapped_column(
        JSONB,
        nullable=True,
        doc="Замечания валидатора извлечённых условий: [{code, message}]",
    )
    extracted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        doc="Момент последнего разбора PDF «Решение о выпуске» (UTC)",
    )
    extracted_document_sha256: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        doc=(
            "SHA-256 документа в raw_documents, по которому выполнен последний "
            "детерминированный разбор (защита от повторного разбора неизменных файлов)"
        ),
    )
    extractor_version: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        doc="Версия детерминированного экстрактора при последнем разборе документа",
    )
    validation_status: Mapped[ValidationStatus] = mapped_column(
        enum_column(ValidationStatus, "validation_status", length=32),
        nullable=False,
        server_default=ValidationStatus.DRAFT.value,
        doc="Статус валидации нормализованных данных",
    )
    extraction_status: Mapped[ExtractionStatus] = mapped_column(
        enum_column(ExtractionStatus, "extraction_status", length=32),
        nullable=False,
        server_default=ExtractionStatus.COMPLETE.value,
        doc="Полнота данных: complete / needs_extraction / needs_review / failed",
    )
    document_unavailable_reason: Mapped[DocumentUnavailableReason | None] = mapped_column(
        enum_column(DocumentUnavailableReason, "document_unavailable_reason", length=32),
        nullable=True,
        doc=(
            "Терминальная причина недоступности текста решения о выпуске "
            "(empty_url / sber_unavailable / empty_archive / scanned_document / ...); "
            "NULL — документ есть или ещё не проверялся"
        ),
    )
    instrument_kind: Mapped[InstrumentKind | None] = mapped_column(
        enum_column(InstrumentKind, "instrument_kind", length=32),
        nullable=True,
        doc=(
            "Тип инструмента ЦФА (debt / structured / commodity_hybrid / equity_like / "
            "amortizing / charity_or_non_debt); NULL — ещё не классифицирован"
        ),
    )
    status: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        doc=(
            "Нормализованный статус выпуска из каталога ОИС (open/created/released/"
            "finished/burned/stopped/failed); NULL — источник не сообщил"
        ),
    )
    is_demo: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
        doc="Демонстрационные данные seed (скринер умеет их скрывать)",
    )
    source_url: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Страница выпуска на сайте ОИС"
    )
    document_raw_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "raw_documents.id",
            ondelete="SET NULL",
            name="fk_dfa_issues_document_raw_id",
        ),
        nullable=True,
        doc="PDF «Решения о выпуске» в контуре Raw (raw_documents.id)",
    )

    issuer: Mapped[Issuer | None] = relationship(back_populates="issues", lazy="joined")
    cashflows: Mapped[list[CashFlowRecord]] = relationship(
        back_populates="issue",
        cascade="all, delete-orphan",
        order_by="CashFlowRecord.payment_date",
        lazy="selectin",
    )
