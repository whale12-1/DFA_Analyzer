"""Схемы API радара скорых размещений ЦФА (этап 6.1)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import Field

from api.schemas.common import ApiModel
from domain.types import AnnouncementCouponKind, AnnouncementStage, RiskLevel


class UpcomingIssuerSchema(ApiModel):
    """Обогащение карточки радара данными эмитента из нашей БД."""

    issuer_id: int | None = Field(default=None, description="`issuers.id`; null — не сматчен")
    issuer_inn: str | None = Field(default=None, description="ИНН эмитента")
    issuer_name: str | None = Field(default=None, description="Наименование для отображения")
    credit_rating: str | None = Field(
        default=None, description="Актуальный рейтинг АКРА / Эксперт РА (или legacy-колонка)"
    )
    risk_level: RiskLevel | None = Field(default=None, description="Уровень риска эмитента")
    risk_score: int | None = Field(
        default=None, description="Суммарный вес причин риска (`risk_reasons[].points`)"
    )
    moex_bond_gspread_bps: str | None = Field(
        default=None, description="Медианный G-spread облигаций эмитента к ОФЗ, б.п."
    )
    has_cached_audit: bool = Field(
        default=False, description="Есть сохранённый ИИ-аудит отчётности (`issuer_audits`)"
    )


class UpcomingAnnouncementLink(ApiModel):
    """Ссылка на ранний анонс, прикреплённая к подтверждённому выпуску ОИС."""

    source_kind: str = Field(description="Тип источника: telegram / rss / web")
    source_name: str = Field(description="Идентификатор источника: tg:cfa_rf")
    source_url: str | None = Field(default=None, description="Адрес публикации")
    published_at: datetime | None = Field(default=None, description="Момент публикации (UTC)")
    stage: AnnouncementStage = Field(description="Стадия анонса")


class UpcomingItem(ApiModel):
    """Карточка единой ленты: выпуск ОИС или ранний анонс."""

    stage: AnnouncementStage = Field(
        description="open_book / scheduled / early_announcement (подтверждённые — отдельно)"
    )
    source_kind: Literal["ois", "telegram", "rss", "web"] = Field(
        description="Источник карточки: ois — каталог площадки, telegram/rss/web — ранний анонс"
    )
    source_name: str = Field(description="Имя ОИС или идентификатор источника анонса")
    source_url: str | None = Field(default=None, description="Адрес страницы выпуска/публикации")
    title: str
    issuer: UpcomingIssuerSchema
    ois_slug: str | None = Field(default=None, description="Слаг площадки ОИС (tokeon, sber, …)")
    ois_name: str | None = Field(default=None, description="Имя площадки ОИС")
    issue_id: int | None = Field(default=None, description="`dfa_issues.id`, если выпуск есть")
    announcement_id: int | None = Field(
        default=None, description="`placement_announcements.id` для раннего анонса"
    )
    external_id: str | None = Field(default=None, description="Идентификатор выпуска/публикации")
    coupon_type: AnnouncementCouponKind | None = Field(
        default=None, description="Тип купона анонса; null — у подтверждённого выпуска"
    )
    rate_text: str | None = Field(default=None, description="Ставка как в тексте: «КС + 3%»")
    expected_rate_pct: str | None = Field(
        default=None, description="Ожидаемая фиксированная ставка, % годовых"
    )
    coupon_rate: str | None = Field(default=None, description="Ставка купона выпуска, % годовых")
    volume_rub: str | None = Field(default=None, description="Объявленный объём, ₽")
    qualified_only: bool | None = Field(
        default=None, description="Только для квалифицированных; null — не указано"
    )
    book_start_at: datetime | None = Field(default=None, description="Начало сбора заявок (UTC)")
    book_end_at: datetime | None = Field(default=None, description="Окончание сбора заявок (UTC)")
    maturity_date: date | None = Field(default=None, description="Дата погашения (МСК)")
    term_days: int | None = Field(default=None, description="Срок выпуска, дней")
    published_at: datetime | None = Field(default=None, description="Публикация анонса (UTC)")
    match_confidence: str | None = Field(
        default=None, description="Уверенность матчинга с выпуском ОИС (0.000…0.950)"
    )
    days_left: int | None = Field(default=None, description="Полных дней до конца/начала сбора")
    hours_left: int | None = Field(default=None, description="Часов сверх `days_left`")
    announcement_links: list[UpcomingAnnouncementLink] = Field(
        default_factory=list, description="Ранние анонсы, подтверждённые этим выпуском"
    )


class UpcomingCountsSchema(ApiModel):
    """Счётчики стадий по фильтрованной выборке (без пагинации)."""

    total: int
    open_book: int
    scheduled: int
    early_announcement: int


class UpcomingSourceStatusSchema(ApiModel):
    """Свежесть и доступность источника радара."""

    source_kind: str = Field(description="telegram / rss / web")
    source_name: str = Field(description="Идентификатор источника: tg:cfa_rf")
    status: str = Field(description="ok / failed / missing (источник ещё не собирался)")
    last_run_at: datetime | None = Field(default=None, description="Последний прогон (UTC)")
    records_processed: int = Field(default=0, description="Сколько анонсов извлечено в прогоне")
    error_message: str | None = Field(default=None, description="Причина сбоя источника")


class UpcomingResponse(ApiModel):
    """Единая лента скорых размещений + счётчики + статус источников."""

    items: list[UpcomingItem]
    counts: UpcomingCountsSchema
    sources_status: list[UpcomingSourceStatusSchema]
    limit: int
    offset: int
    generated_at: datetime


class UpcomingSyncSourceResult(ApiModel):
    """Итог сбора одного источника (`POST /upcoming/sync`)."""

    source_kind: str
    source_name: str
    available: bool = Field(description="Источник ответил и разобран")
    status: str = Field(description="ok / http_error / unavailable / parse_error")
    error: str | None = None
    posts_checked: int
    announcements: int
    new_saved: int
    updated: int
    matched_issuers: int
    matched_issues: int


class UpcomingSyncResponse(ApiModel):
    """Итог ручного обновления радара."""

    dry_run: bool = Field(description="true — ничего не записано в БД")
    sources: list[UpcomingSyncSourceResult]
    posts_checked: int
    announcements: int
    new_saved: int
    updated: int
    matched_issuers: int
    matched_issues: int
    generated_at: datetime
