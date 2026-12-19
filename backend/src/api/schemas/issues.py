"""Схемы API для выпусков ЦФА (скринер)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import Field

from api.schemas.common import ApiModel
from domain.monte_carlo import PdAnchorSource, SimulationImpact
from domain.types import (
    CouponType,
    DocumentUnavailableReason,
    ExtractionStatus,
    FlowType,
    InstrumentKind,
    KeyRateSource,
    MetricsSkipReason,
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
    risk_data_status: str | None = Field(
        default=None,
        description=(
            "Достаточность данных о риске: assessed / data_insufficient / unknown / "
            "missing_inn / missing_metrics"
        ),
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
    document_unavailable_reason: DocumentUnavailableReason | None = Field(
        default=None,
        description=(
            "Причина недоступности текста «Решения о выпуске» "
            "(empty_url, sber_unavailable, empty_archive, scanned_document и др.); "
            "null — документ доступен или ещё не проверялся"
        ),
    )
    instrument_kind: InstrumentKind | None = Field(
        default=None,
        description=(
            "Экономический тип инструмента ЦФА (debt, structured, commodity_hybrid, "
            "equity_like, amortizing, charity_or_non_debt); null — не классифицирован"
        ),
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
    ofz_curve_clamped: bool | None = Field(
        default=None,
        description=(
            "true — срок выпуска вне диапазона теноров кривой ОФЗ: доходность "
            "взята по краю кривой, G-spread приблизительный (не точный)"
        ),
    )
    metrics_skip_reason: MetricsSkipReason | None = Field(
        default=None,
        description=(
            "Причина, по которой метрики не рассчитаны/неполны: non_debt_instrument, "
            "document_unavailable, needs_extraction, needs_review, failed, incomplete_data, "
            "calculation_error, matured, missing_ofz_curve, missing_benchmark; "
            "null — метрики полные"
        ),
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
    key_rate_source: KeyRateSource | None = Field(
        default=None,
        description=(
            "Источник ключевой ставки флоатера: cbr — ставка ЦБ, "
            "assumed — допущение выпуска, missing — ставки нет"
        ),
    )
    benchmark_secid: str | None = Field(default=None, description="Облигация-бенчмарк MOEX")
    benchmark_ytm: str | None = Field(default=None, description="YTM бенчмарка, %")
    spread_to_moex_bps: str | None = Field(default=None, description="Премия к бенчмарку, б.п.")
    ofz_benchmark_ytm: str | None = Field(default=None, description="Доходность ОФЗ, %")
    spread_to_ofz_bps: str | None = Field(default=None, description="G-spread к ОФЗ, б.п.")
    ofz_curve_clamped: bool | None = Field(
        default=None,
        description=(
            "true — срок выпуска вне диапазона теноров кривой ОФЗ: доходность "
            "взята по краю кривой, G-spread приблизительный"
        ),
    )
    ofz_curve_date: date | None = Field(
        default=None, description="Дата кривой ОФЗ, по которой посчитан G-spread"
    )
    rates_as_of: date | None = Field(
        default=None,
        description=(
            "Дата, на которую сопоставлены рыночные ориентиры: as_of расчёта "
            "или дата размещения для ещё не размещённого выпуска"
        ),
    )
    metrics_skip_reason: MetricsSkipReason | None = Field(
        default=None,
        description=(
            "Причина отсутствия/неполноты метрик (needs_extraction, needs_review, "
            "incomplete_data, matured, missing_ofz_curve, missing_benchmark и др.)"
        ),
    )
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
    risk_data_status: str | None = Field(
        default=None,
        description=(
            "Достаточность данных о риске: assessed / data_insufficient / unknown / "
            "missing_inn / missing_metrics"
        ),
    )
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
    document_unavailable_reason: DocumentUnavailableReason | None = Field(
        default=None,
        description=(
            "Причина недоступности текста «Решения о выпуске» "
            "(empty_url, sber_unavailable, empty_archive, scanned_document и др.)"
        ),
    )
    instrument_kind: InstrumentKind | None = Field(
        default=None,
        description=(
            "Экономический тип инструмента ЦФА (debt, structured, commodity_hybrid, "
            "equity_like, amortizing, charity_or_non_debt)"
        ),
    )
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


class SimulationDriverItem(ApiModel):
    """Фактор, сдвинувший базовую вероятность дефолта в симуляции."""

    code: str = Field(
        description=(
            "Машинный код: rating_anchor / financials_anchor / sme_baseline / "
            "rating_outlook_negative / negative_equity / leverage_critical / "
            "stress_revenue_shock / stress_key_rate_shift / collateral / no_collateral"
        )
    )
    label: str = Field(description="Человекочитаемое пояснение с множителем PD")
    impact: SimulationImpact = Field(description="Направление влияния на риск дефолта")


class SimulationHistogramBinItem(ApiModel):
    """Корзина гистограммы распределения доходности (для графика)."""

    bin_start_pct: str = Field(description="Нижняя граница корзины, % годовых")
    bin_end_pct: str = Field(description="Верхняя граница корзины, % годовых")
    count: int = Field(description="Число сценариев в корзине")
    share_pct: str = Field(description="Доля сценариев в корзине, %")


class IssueSimulationResponse(ApiModel):
    """Результат Монте-Карло симуляции выпуска (риск-скорректированная доходность)."""

    issue_id: int
    ois_name: str
    external_id: str
    title: str
    issuer_inn: str | None
    issuer_name: str
    issuer_rating: str | None = Field(
        default=None,
        description="Действующий рейтинг, по которому калибровалась PD (АКРА / Эксперт РА)",
    )
    rating_grade: int | None = Field(
        default=None,
        description="Грейд рейтинга 0..21 (0 — AAA, 21 — D); null — калибровка по БФО/базе МСБ",
    )
    risk_level: RiskLevel | None
    coupon_type: CouponType | None
    nominal: str | None = Field(default=None, description="Номинал, ₽")
    maturity_date: date | None
    maturity_years: float = Field(description="Горизонт симуляции, лет")
    key_rate_pct: str = Field(description="Ключевая ставка ЦБ, применённая в модели, %")
    key_rate_shift_bps: int = Field(description="Сдвиг ставки из стресс-теста, б.п.")
    revenue_shock_pct: str = Field(description="Шок выручки из стресс-теста, %")
    n_simulations: int
    seed: int = Field(description="Seed генератора (фиксирован — результат воспроизводим)")
    promised_xirr_pct: str = Field(description="Обещанная доходность выпуска (XIRR до НДФЛ), %")
    expected_xirr_pct: str = Field(description="Ожидаемая доходность (среднее по сценариям), %")
    median_xirr_pct: str = Field(description="Медиана распределения доходности, %")
    var_95_xirr_pct: str = Field(description="VaR 95%: 5-й перцентиль доходности, %")
    p10_xirr_pct: str = Field(description="10-й перцентиль доходности, %")
    p90_xirr_pct: str = Field(description="90-й перцентиль доходности, %")
    default_probability_pct: str = Field(description="Вероятность дефолта на горизонте выпуска, %")
    call_probability_pct: str = Field(description="Вероятность досрочного выкупа (call), %")
    assumed_annual_pd_pct: str = Field(description="Принятая годовая PD после поправок, %")
    assumed_recovery_rate_pct: str = Field(description="Ожидаемый recovery rate, % номинала")
    pd_anchor_source: PdAnchorSource = Field(
        description=(
            "Источник якоря PD: credit_rating — рейтинг агентства, "
            "girbo_financials — отчётность ГИР БО, sme_baseline — база МСБ без данных"
        )
    )
    has_collateral: bool = Field(description="Обеспечение/поручительство учтено в recovery")
    has_call_option: bool = Field(description="Call-опцион учтён в симуляции")
    drivers: list[SimulationDriverItem] = Field(
        default_factory=list, description="Почему получилась именно такая PD"
    )
    histogram: list[SimulationHistogramBinItem] = Field(
        default_factory=list, description="Гистограмма распределения доходности"
    )
    generated_at: datetime


class IssueReportDetails(ApiModel):
    """Содержимое аналитического отчёта по выпуску ЦФА.

    ``source="ollama"`` — ответ локальной LLM (только такие отчёты кэшируются),
    ``source="fallback"`` — детерминированные правила (Ollama недоступна или
    отключена); причина видна в ``fallback_reason`` верхнего уровня.
    """

    verdict: Literal["attractive", "neutral", "cautious", "high_risk"] = Field(
        description=(
            "Вердикт: attractive — доходность оправдывает риск, neutral — риск "
            "соразмерен доходности, cautious — данных мало или есть ограничения, "
            "high_risk — риск дефолта/потерь высок"
        )
    )
    verdict_label: str = Field(description="Короткий русский заголовок вердикта")
    summary: str = Field(description="Резюме о соотношении доходности и риска")
    pros: list[str] = Field(description="Сильные стороны, подтверждённые фактами")
    red_flags: list[str] = Field(description="Риски и ограничения выпуска")
    checklist: list[str] = Field(description="Что проверить инвестору перед покупкой")
    source: Literal["ollama", "fallback"] = Field(
        description="Источник отчёта: ollama — локальная LLM, fallback — детерминированные правила"
    )
    model_name: str = Field(description="Модель Ollama или имя детерминированного генератора")
    prompt_version: str = Field(description="Версия промпта и схемы отчёта")
    generation_ms: int = Field(description="Время генерации отчёта, миллисекунды")
    generated_at: datetime = Field(description="Момент генерации отчёта (UTC)")


class IssueReportResponse(ApiModel):
    """Состояние кэша отчёта и сам отчёт (``report=null`` — отчёта ещё нет).

    ``GET /issues/{issue_id}/report`` читает только кэш (`issue_reports`) и
    никогда не вызывает модель: ``status="missing"`` — отчёта нет,
    ``is_stale=true`` — сохранённый отчёт построен по другим фактам.
    ``POST /issues/{issue_id}/report/generate`` генерирует отчёт (Ollama или
    детерминированные правила) и сохраняет только успешные ответы модели.
    """

    issue_id: int
    ois_name: str
    external_id: str
    title: str
    issuer_inn: str | None
    issuer_name: str
    status: Literal["ready", "missing"] = Field(
        description="ready — отчёт есть (кэш или только что сгенерирован), missing — отчёта нет"
    )
    input_hash: str = Field(
        description="SHA-256 канонического JSON фактов на момент запроса (актуальный ключ кэша)"
    )
    prompt_version: str = Field(description="Версия промпта и схемы отчёта (сейчас v4)")
    is_stale: bool = Field(
        description="true — сохранённый отчёт построен по другим фактам (или версии промпта)"
    )
    cached: bool = Field(
        description="true — отчёт взят из кэша, false — сгенерирован в этом запросе"
    )
    fallback_reason: str | None = Field(
        default=None,
        description=(
            "Почему отдан детерминированный отчёт (`source=fallback`): ошибка "
            "Ollama, таймаут, невалидный JSON или `use_llm=false`; null — отчёт от LLM"
        ),
    )
    report: IssueReportDetails | None = Field(
        default=None, description="Сам отчёт; null — отчёта в кэше нет (`status=missing`)"
    )
    disclaimer: str = Field(description="Напоминание, что это не инвестиционная рекомендация")
    generated_at: datetime = Field(description="Момент формирования ответа API (UTC)")
