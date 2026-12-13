"""Схемы API ИИ-аудита финансовых отчётов эмитента (этап 5.2)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from api.schemas.common import ApiModel
from domain.audit import AuditRiskLevel

AuditSourceKind = Literal["ollama", "fallback"]


class IssuerAuditFlagItem(ApiModel):
    """Красный флаг аудита с цитатой и отметкой её проверки."""

    text: str = Field(description="Короткая формулировка риска")
    quote: str | None = Field(default=None, description="Цитата из отчёта (если приведена)")
    source_section: str | None = Field(
        default=None,
        description=(
            "Раздел источника: `audit_opinion` / `going_concern` / `debt` / "
            "`related_parties` / `contingent_liabilities` / `subsequent_events`"
        ),
    )
    page: int | None = Field(default=None, description="Страница отчёта (с 1)")
    quote_verified: bool = Field(
        description="Цитата найдена в переданных фрагментах отчёта (сверка на backend)"
    )
    note: str | None = Field(
        default=None,
        description="Пояснение, если цитата не приведена или не найдена в тексте",
    )


class IssuerAuditFragmentItem(ApiModel):
    """Раздел отчёта, который попал в контекст LLM (сгруппировано по разделу)."""

    section: str = Field(description="Код раздела (`debt`, `audit_opinion`, ...)")
    title: str = Field(description="Человекочитаемое название раздела")
    pages: list[int] = Field(description="Страницы фрагментов этого раздела")
    chars: int = Field(description="Суммарная длина фрагментов раздела, символов")


class IssuerAuditDetails(ApiModel):
    """Содержимое ИИ-аудита отчёта эмитента."""

    risk_level: AuditRiskLevel = Field(
        description="Уровень риска по аудиту: low / medium / high / unknown"
    )
    summary: str = Field(description="Резюме аудита: что показал отчёт")
    red_flags: list[IssuerAuditFlagItem] = Field(
        default_factory=list, description="Красные флаги с цитатами"
    )
    related_party_notes: list[str] = Field(
        default_factory=list, description="Наблюдения по связанным сторонам"
    )
    contingent_liabilities_notes: list[str] = Field(
        default_factory=list, description="Наблюдения по поручительствам и условным обязательствам"
    )
    audit_opinion_notes: list[str] = Field(
        default_factory=list, description="Наблюдения по аудиторскому заключению"
    )
    fragments: list[IssuerAuditFragmentItem] = Field(
        default_factory=list, description="Какие разделы отчёта вырезаны для LLM"
    )
    source: AuditSourceKind = Field(
        description="Источник аудита: ollama — локальная LLM, fallback — детерминированные правила"
    )
    model_name: str = Field(description="Модель Ollama или имя детерминированного генератора")
    prompt_version: str = Field(description="Версия промпта и схемы аудита")
    generation_ms: int = Field(description="Время генерации аудита, миллисекунды")
    generated_at: datetime = Field(description="Момент генерации аудита (UTC)")


class IssuerAuditSourceItem(ApiModel):
    """Сохранённый исходный отчёт эмитента (контур Raw)."""

    raw_document_id: int
    kind: str = Field(
        description="Тип источника: local_pdf / local_text / girbo_excerpt / disclosure_pdf"
    )
    name: str = Field(description="Имя файла или адрес исходного отчёта")
    period_key: str = Field(description="Период отчётности, например 2025")
    doc_hash: str = Field(description="SHA-256 документа (часть ключа кэша аудита)")
    media_type: str = Field(description="Content-Type сохранённого документа")
    fetched_at: datetime = Field(description="Момент сохранения документа (UTC)")


class IssuerDisclosureStatusItem(ApiModel):
    """Результат проверки доступности e-disclosure (без обхода защиты)."""

    checked: bool = Field(description="Проверка выполнялась")
    available: bool | None = Field(
        default=None,
        description=(
            "true — сайт отдал HTML с компаниями; false — JS-челлендж/капча/отказ; "
            "null — снимок без статуса"
        ),
    )
    reason: str | None = Field(
        default=None,
        description=(
            "Причина недоступности: `javascript_challenge`, `captcha_or_js_challenge`, ..."
        ),
    )
    companies_found: int = Field(description="Сколько компаний нашлось в HTML-выдаче")
    checked_at: datetime | None = Field(default=None, description="Момент проверки (UTC)")
    source_url: str | None = Field(default=None, description="Адрес проверенного поиска")


class IssuerAuditResponse(ApiModel):
    """Состояние кэша ИИ-аудита и сам аудит (``report=null`` — аудита ещё нет)."""

    issuer_id: int
    issuer_inn: str
    issuer_name: str
    status: Literal["ready", "missing"] = Field(
        description="ready — аудит есть (кэш или только что сгенерирован), missing — аудита нет"
    )
    prompt_version: str = Field(description="Версия промпта и схемы аудита (сейчас v1)")
    source_doc_hash: str | None = Field(
        default=None,
        description="SHA-256 последнего загруженного отчёта эмитента (актуальный ключ кэша)",
    )
    is_stale: bool = Field(
        description="true — сохранённый аудит построен по другому документу/версии промпта"
    )
    cached: bool = Field(
        description="true — аудит взят из кэша, false — сгенерирован в этом запросе"
    )
    fallback_reason: str | None = Field(
        default=None,
        description=(
            "Почему отдан детерминированный аудит (`source=fallback`): ошибка Ollama, "
            "таймаут, невалидный JSON или `use_llm=false`; null — аудит от LLM"
        ),
    )
    report: IssuerAuditDetails | None = Field(
        default=None, description="Сам аудит; null — аудита в кэше нет (`status=missing`)"
    )
    sources: list[IssuerAuditSourceItem] = Field(
        default_factory=list, description="Сохранённые исходные отчёты эмитента"
    )
    disclosure: IssuerDisclosureStatusItem | None = Field(
        default=None,
        description="Последняя проверка доступности e-disclosure (null — не проверяли)",
    )
    disclaimer: str = Field(description="Напоминание, что это не инвестиционная рекомендация")
    generated_at: datetime = Field(description="Момент формирования ответа API (UTC)")
