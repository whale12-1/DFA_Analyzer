"""`placement_announcements` — ранние анонсы размещений ЦФА (этап 6.1).

Радар скорых размещений собирает публичные анонсы (Telegram-ленты, RSS) и
сохраняет из них только детерминированно извлечённые факты: ставку, объём,
сроки сбора заявок, площадку и эмитента. Текст-источник хранится целиком
(``raw_text`` + ``content_hash``), чтобы каждое поле было трассируемо до
публикации, а повторный прогон не создавал дублей.

Анонс, который сматчился с официальным выпуском ОИС, помечается
``stage = confirmed_by_ois`` и ссылкой ``matched_issue_id``: в объединённой
выдаче он не дублируется, а прикрепляется к карточке выпуска. Строки не
удаляются: истёкший сбор заявок становится ``expired`` (история радара).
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
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from db.base import MONEY, RATE, Base, TimestampMixin, enum_column
from domain.types import AnnouncementCouponKind, AnnouncementSourceKind, AnnouncementStage


class PlacementAnnouncement(TimestampMixin, Base):
    """Анонс размещения ЦФА из публичного источника (Telegram / RSS / web)."""

    __tablename__ = "placement_announcements"
    __table_args__ = (
        UniqueConstraint(
            "source_name",
            "external_id",
            name="uq_placement_announcements_source_name_external_id",
        ),
        Index("ix_placement_announcements_stage", "stage"),
        Index("ix_placement_announcements_published_at", "published_at"),
        Index("ix_placement_announcements_matched_issuer_id", "matched_issuer_id"),
        Index("ix_placement_announcements_matched_issue_id", "matched_issue_id"),
        {"comment": "Ранние анонсы размещений ЦФА (радар скорых выпусков)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    source_kind: Mapped[AnnouncementSourceKind] = mapped_column(
        enum_column(AnnouncementSourceKind, "announcement_source_kind", length=16),
        nullable=False,
        doc="Тип источника: telegram / rss / web",
    )
    source_name: Mapped[str] = mapped_column(
        String(64), nullable=False, doc="Идентификатор источника: tg:cfa_rf, rss:cbr_news"
    )
    external_id: Mapped[str] = mapped_column(
        String(200), nullable=False, doc="ID поста/новости в источнике (часть ключа дедупликации)"
    )
    source_url: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Канонический адрес публикации"
    )
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, doc="Момент публикации (UTC)"
    )
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, doc="Момент последнего сбора источника (UTC)"
    )
    title: Mapped[str | None] = mapped_column(
        String(512), nullable=True, doc="Заголовок/первая строка публикации"
    )
    raw_text: Mapped[str | None] = mapped_column(
        Text, nullable=True, doc="Текст публикации (сниппет или целиком) для трассируемости"
    )
    content_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, doc="SHA-256 нормализованного текста публикации"
    )
    issuer_name_raw: Mapped[str | None] = mapped_column(
        String(512), nullable=True, doc="Наименование эмитента как в тексте анонса"
    )
    ois_slug: Mapped[str | None] = mapped_column(
        String(32), nullable=True, doc="Слаг упомянутой площадки ОИС (tokeon, sber, …)"
    )
    rate_text: Mapped[str | None] = mapped_column(
        String(64), nullable=True, doc="Ставка как в тексте: «до 19%», «КС + 3%»"
    )
    coupon_kind: Mapped[AnnouncementCouponKind] = mapped_column(
        enum_column(AnnouncementCouponKind, "announcement_coupon_kind", length=16),
        nullable=False,
        server_default=AnnouncementCouponKind.UNKNOWN.value,
        doc="Тип купона, распознанный в тексте: fixed / floater / discount / unknown",
    )
    expected_rate_pct: Mapped[Decimal | None] = mapped_column(
        RATE, nullable=True, doc="Ожидаемая фиксированная ставка, % годовых"
    )
    volume_rub: Mapped[Decimal | None] = mapped_column(
        MONEY, nullable=True, doc="Объявленный объём выпуска, ₽"
    )
    book_start_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, doc="Начало сбора заявок (UTC)"
    )
    book_end_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, doc="Окончание сбора заявок (UTC)"
    )
    maturity_date: Mapped[date | None] = mapped_column(
        Date, nullable=True, doc="Дата погашения из анонса (МСК)"
    )
    term_days: Mapped[int | None] = mapped_column(
        Integer, nullable=True, doc="Срок выпуска в днях (месяцы/годы переведены в дни)"
    )
    qualified_only: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, doc="Только для квалифицированных инвесторов; NULL — не указано"
    )
    matched_issuer_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("issuers.id", ondelete="SET NULL", name="fk_placement_announcements_issuer"),
        nullable=True,
        doc="Эмитент, с которым сматчился анонс (`issuers.id`)",
    )
    matched_issue_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("dfa_issues.id", ondelete="SET NULL", name="fk_placement_announcements_issue"),
        nullable=True,
        doc="Официальный выпуск ОИС, подтвердивший анонс (`dfa_issues.id`)",
    )
    match_confidence: Mapped[Decimal | None] = mapped_column(
        Numeric(4, 3),
        nullable=True,
        doc="Уверенность матчинга с выпуском ОИС (0.000…0.950)",
    )
    stage: Mapped[AnnouncementStage] = mapped_column(
        enum_column(AnnouncementStage, "announcement_stage", length=32),
        nullable=False,
        server_default=AnnouncementStage.EARLY_ANNOUNCEMENT.value,
        doc="Стадия: open_book / scheduled / early_announcement / confirmed_by_ois / expired",
    )
