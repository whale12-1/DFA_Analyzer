"""Схемы API для выпусков ЦФА (скринер)."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import Field

from api.schemas.common import ApiModel
from domain.types import (
    CouponType,
    ExtractionStatus,
    FlowType,
    PremiumClass,
    RiskLevel,
    ValidationStatus,
)


class IssueListItem(ApiModel):
    """Строка скринера: выпуск + эмитент + рассчитанная доходность и спред."""

    id: int
    ois_name: str = Field(description="Информационная система (ОИС), где выпущен ЦФА")
    external_id: str = Field(description="Идентификатор выпуска в ОИС")
    title: str
    issuer_inn: str | None = Field(
        default=None,
        description="ИНН эмитента; null — источник не сообщил его (не подделывается)",
    )
    issuer_name: str = Field(description="Наименование эмитента для отображения")
    issuer_credit_rating: str | None = Field(
        default=None, description="Рейтинг из колонки `issuers.credit_rating` (legacy / demo)"
    )
    issuer_rating: str | None = Field(
        default=None,
        description=(
            "Актуальный действующий рейтинг эмитента из реестров АКРА / Эксперт РА "
            "(`AAA(RU)`, `ruA`); `null` — рейтинга нет"
        ),
    )
    risk_level: RiskLevel | None = Field(
        default=None, description="Уровень риска эмитента; null — эмитент ещё не связан по ИНН"
    )
    coupon_type: CouponType | None = Field(
        default=None, description="Тип купона; null — параметры только в PDF решения"
    )
    nominal: str | None = Field(default=None, description="Номинал, ₽ (Decimal-строка)")
    issue_volume: str | None = Field(default=None, description="Объём выпуска, ₽")
    placement_price_percent: str = Field(description="Цена размещения, % от номинала")
    coupon_rate: str | None = Field(default=None, description="Ставка купона, % годовых")
    floater_spread: str | None = Field(default=None, description="Спред флоатера, п.п.")
    placement_date: date | None = Field(default=None, description="Дата размещения (МСК)")
    maturity_date: date | None = Field(default=None, description="Дата погашения (МСК)")
    is_qualified_only: bool
    has_call_option: bool = Field(description="Есть call-опцион (досрочный выкуп)")
    has_put_option: bool | None = Field(
        default=None,
        description=(
            "Есть put-опцион (досрочное погашение по требованию владельца); null — не упомянут"
        ),
    )
    has_collateral: bool | None = Field(
        default=None,
        description="Выпуск обеспечен (залог/поручительство); null — в документе не указано",
    )
    validation_status: ValidationStatus
    extraction_status: ExtractionStatus = Field(
        description="Полнота данных: complete / needs_extraction / needs_review / failed"
    )
    is_demo: bool = Field(description="Демонстрационные данные seed")
    is_matured: bool = Field(
        default=False,
        description=(
            "Выпуск погашен: дата погашения раньше сегодняшней (МСК). "
            "Считается на backend — UI не сравнивает даты сам"
        ),
    )
    source_url: str | None = Field(default=None, description="Страница выпуска на сайте ОИС")
    has_document: bool = Field(
        description=(
            "Есть сохранённый PDF «Решение о выпуске» (доступен через /issues/{id}/document)"
        )
    )

    yield_gross_percent: str | None = Field(
        default=None, description="Эффективная доходность (XIRR) до НДФЛ, %"
    )
    yield_net_percent: str | None = Field(
        default=None, description="Эффективная доходность (XIRR) после НДФЛ 13%, %"
    )
    yield_net_15_percent: str | None = Field(
        default=None, description="Эффективная доходность (XIRR) после НДФЛ 15%, %"
    )
    days_to_maturity: int | None = Field(
        default=None, description="Дней до погашения на момент расчёта метрик"
    )
    benchmark_secid: str | None = Field(
        default=None, description="Облигация-бенчмарк эмитента на Мосбирже"
    )
    benchmark_ytm_percent: str | None = Field(default=None, description="YTM бенчмарка, %")
    spread_to_benchmark_bps: str | None = Field(
        default=None, description="Премия ЦФА к облигации эмитента, базисные пункты"
    )
    ofz_benchmark_ytm: str | None = Field(
        default=None,
        description="Интерполированная доходность ОФЗ сопоставимого срока (G-curve), %",
    )
    spread_to_ofz_bps: str | None = Field(
        default=None, description="G-spread ЦФА к кривой ОФЗ, базисные пункты"
    )
    premium_class: PremiumClass | None = Field(
        default=None, description="Класс премии для подсветки в UI"
    )


class IssueListResponse(ApiModel):
    """Постраничный ответ скринера."""

    items: list[IssueListItem]
    total: int = Field(description="Всего записей по фильтру (без учёта limit/offset)")
    limit: int
    offset: int
    generated_at: datetime


class IssuerOption(ApiModel):
    """Элемент справочника эмитентов для фильтров."""

    inn: str
    name: str
    risk_level: RiskLevel


class IssueFiltersResponse(ApiModel):
    """Справочники для выпадающих списков скринера."""

    ois_names: list[str]
    coupon_types: list[CouponType]
    risk_levels: list[RiskLevel]
    issuers: list[IssuerOption]


class LegalClauseItem(ApiModel):
    """Юридическая оговорка из PDF «Решение о выпуске» (с цитатой)."""

    code: str = Field(
        description="Код: call_option / put_option / collateral_or_guarantee / default_terms"
    )
    title: str = Field(description="Человекочитаемый заголовок оговорки")
    detected: bool | None = Field(
        default=None,
        description="true — оговорка есть, false — прямо исключена, null — не упомянута",
    )
    quote: str | None = Field(default=None, description="Короткая точная цитата из документа")
    page: int | None = Field(default=None, description="Номер страницы PDF (с 1)")


class ExtractionNoteItem(ApiModel):
    """Замечание валидатора извлечённых условий."""

    code: str = Field(description="Машинный код замечания")
    message: str = Field(description="Человекочитаемое пояснение")


class IssueCashFlowItem(ApiModel):
    """Строка графика выплат выпуска."""

    payment_date: date = Field(description="Дата выплаты (МСК)")
    amount: str = Field(description="Сумма на единицу номинала, ₽ (Decimal-строка)")
    flow_type: FlowType = Field(description="Тип выплаты: coupon или redemption")


class IssueMetricsSchema(ApiModel):
    """Материализованные метрики выпуска (срез на `computed_at`)."""

    gross_xirr: str | None = Field(default=None, description="XIRR до НДФЛ, %")
    net_xirr_13: str | None = Field(default=None, description="XIRR после НДФЛ 13%, %")
    net_xirr_15: str | None = Field(default=None, description="XIRR после НДФЛ 15%, %")
    days_to_maturity: int | None = Field(default=None, description="Дней до погашения")
    cbr_key_rate_used: str | None = Field(
        default=None, description="Ключевая ставка ЦБ, применённая к флоатеру, %"
    )
    benchmark_secid: str | None = Field(default=None, description="Облигация-бенчмарк MOEX")
    benchmark_ytm: str | None = Field(default=None, description="YTM бенчмарка, %")
    spread_to_moex_bps: str | None = Field(default=None, description="Премия к бенчмарку, б.п.")
    ofz_benchmark_ytm: str | None = Field(default=None, description="Доходность ОФЗ, %")
    spread_to_ofz_bps: str | None = Field(default=None, description="G-spread к ОФЗ, б.п.")
    premium_class: PremiumClass | None = None
    computed_at: datetime | None = Field(default=None, description="Момент расчёта метрик (UTC)")


class IssueCardResponse(ApiModel):
    """Полная карточка выпуска ЦФА: параметры, метрики, график и оговорки."""

    id: int
    ois_name: str
    external_id: str
    title: str
    issuer_inn: str | None
    issuer_name: str
    issuer_credit_rating: str | None
    issuer_rating: str | None = Field(
        default=None,
        description="Актуальный действующий рейтинг эмитента (АКРА / Эксперт РА)",
    )
    risk_level: RiskLevel | None
    coupon_type: CouponType | None
    nominal: str | None
    issue_volume: str | None
    placement_price_percent: str
    coupon_rate: str | None
    floater_spread: str | None
    placement_date: date | None
    maturity_date: date | None
    is_matured: bool = Field(
        default=False,
        description="Выпуск погашен: дата погашения раньше сегодняшней (МСК)",
    )
    is_qualified_only: bool
    has_call_option: bool
    has_put_option: bool | None
    has_collateral: bool | None
    validation_status: ValidationStatus
    extraction_status: ExtractionStatus
    extraction_notes: list[ExtractionNoteItem] = Field(default_factory=list)
    legal_terms: list[LegalClauseItem] = Field(default_factory=list)
    is_demo: bool
    source_url: str | None
    has_document: bool = Field(
        description="Есть PDF «Решение о выпуске» (/api/v1/issues/{id}/document)"
    )
    document_url: str | None = Field(
        default=None, description="Прямая ссылка на PDF решения о выпуске"
    )
    extracted_at: datetime | None = Field(default=None, description="Момент разбора PDF (UTC)")
    cashflows: list[IssueCashFlowItem] = Field(default_factory=list)
    metrics: IssueMetricsSchema | None = Field(
        default=None, description="Материализованные метрики (XIRR, спреды)"
    )
    generated_at: datetime
