"""Схемы API рыночной сводки: `GET /api/v1/meta/market`."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import Field

from api.schemas.common import ApiModel
from domain.types import SyncStatus


class KeyRateSchema(ApiModel):
    """Действующая ключевая ставка Банка России."""

    value_percent: str = Field(description="Ключевая ставка, % годовых")
    effective_date: date = Field(description="Дата вступления ставки в силу (МСК)")
    fetched_at: datetime | None = Field(default=None, description="Момент получения (UTC)")


class SyncRunSchema(ApiModel):
    """Последний запуск синхронизации по источнику."""

    source: str = Field(description="Источник: cbr / moex / metrics")
    status: SyncStatus
    started_at: datetime
    finished_at: datetime | None = None
    records_processed: int = Field(description="Сколько записей обработано")
    error_message: str | None = Field(
        default=None, description="Текст ошибки, если запуск неуспешен"
    )


class MarketMetaResponse(ApiModel):
    """Рыночная шапка: ставка ЦБ, кривая ОФЗ, статусы источников и объёмы базы."""

    key_rate: KeyRateSchema | None = Field(
        default=None, description="Актуальная ключевая ставка ЦБ РФ (если синхронизирована)"
    )
    ofz_curve_date: date | None = Field(default=None, description="Дата последней кривой ОФЗ")
    ofz_curve_points: int = Field(default=0, description="Количество точек кривой ОФЗ")
    latest_syncs: list[SyncRunSchema] = Field(
        default_factory=list, description="Последний запуск по каждому источнику"
    )
    issues_total: int = Field(default=0, description="Выпусков ЦФА в базе")
    issuers_total: int = Field(default=0, description="Эмитентов в базе")
    moex_bonds_total: int = Field(default=0, description="Облигаций Мосбиржи в базе")
    live_issues_count: int = Field(default=0, description="Выпусков из живых коннекторов ОИС")
    demo_issues_count: int = Field(default=0, description="Демонстрационных выпусков seed")
    needs_extraction_count: int = Field(
        default=0, description="Выпусков, параметры которых ждут разбора PDF"
    )
    needs_review_count: int = Field(
        default=0, description="Выпусков, требующих ручной проверки после разбора PDF"
    )
    awaiting_document_count: int = Field(
        default=0,
        description="Реально ждут скачивания документа (нет документа и нет терминальной причины)",
    )
    parser_gap_count: int = Field(
        default=0,
        description="Документ уже скачан, но парсер не извлёк все обязательные поля",
    )
    non_debt_count: int = Field(
        default=0,
        description="Документ скачан: недолговые/гибридные инструменты без классического XIRR",
    )
    document_unavailable_count: int = Field(
        default=0,
        description="Документ недоступен (empty_url, WAF 403, протухшая ссылка, пустой архив)",
    )
    last_pdf_extraction: SyncRunSchema | None = Field(
        default=None, description="Последний запуск разбора PDF «Решений о выпуске»"
    )
    last_girbo_sync: SyncRunSchema | None = Field(
        default=None, description="Последняя синхронизация официальной БФО ФНС (ГИР БО)"
    )
    last_ratings_acra_sync: SyncRunSchema | None = Field(
        default=None, description="Последняя синхронизация кредитных рейтингов АКРА"
    )
    last_ratings_raexpert_sync: SyncRunSchema | None = Field(
        default=None, description="Последняя синхронизация кредитных рейтингов Эксперт РА"
    )
    issuers_with_financials_count: int = Field(
        default=0, description="Сколько эмитентов имеют отчётность ГИР БО в базе"
    )
    issuers_with_ratings_count: int = Field(
        default=0, description="Сколько эмитентов имеют действующий рейтинг агентств"
    )
    issuers_with_bank_metrics_count: int = Field(
        default=0, description="Сколько банков имеют загруженные нормативы ЦБ РФ"
    )
    issuers_with_litigation_count: int = Field(
        default=0, description="Сколько эмитентов имеют снимок арбитража / Федресурса"
    )
    generated_at: datetime
