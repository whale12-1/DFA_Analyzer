"""Схемы API для карточки эмитента («рентген» эмитента)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import Field

from api.schemas.common import ApiModel
from api.schemas.issues import IssueListItem
from domain.issuer_kind import IssuerKind
from domain.types import LiquidityTier, RatingQuality, RiskLevel, RiskSeverity


class RiskFactor(ApiModel):
    """Один объяснимый фактор риска.

    Поля ``text``/``points`` сохранены для текущего UI; ``code``/``severity``/
    ``title``/``detail`` — структурированное представление для фильтров и
    раскрывающихся карточек (шаг 2Г-3).
    """

    text: str = Field(description="Формулировка риска одной строкой")
    points: int | None = Field(default=None, description="Вклад в балл скоринга")
    code: str | None = Field(
        default=None, description="Машинный код фактора, например `leverage_critical`"
    )
    severity: RiskSeverity | None = Field(
        default=None, description="Серьёзность: `info` / `low` / `medium` / `high`"
    )
    title: str | None = Field(default=None, description="Короткий заголовок фактора")
    detail: str | None = Field(
        default=None, description="Расшифровка: какие суммы, пороги и годы сработали"
    )
    params: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Наблюдаемые параметры факта (выпуски, даты, разрыв, ставки, суммы); "
            "не влияют на уровень риска"
        ),
    )


class IssuerRatingItem(ApiModel):
    """Кредитный рейтинг эмитента от одного агентства (`issuer_ratings`).

    Код хранится в записи источника: АКРА — ``AAA(RU)``, Эксперт РА — ``ruAAA``.
    Отозванный рейтинг остаётся в истории с ``is_withdrawn=true`` и **не**
    считается действующим: в скоринге риска он не участвует.
    """

    agency: str = Field(description="Слаг агентства: `acra` или `raexpert`")
    rating: str = Field(description="Код рейтинга в записи агентства: `AAA(RU)`, `ruAAA`")
    outlook: str | None = Field(default=None, description="Прогноз: Стабильный / Негативный / ...")
    rating_date: date | None = Field(
        default=None, description="Дата последнего рейтингового действия (МСК)"
    )
    is_withdrawn: bool = Field(description="Рейтинг отозван и не является действующим")
    source_url: str | None = Field(default=None, description="Карточка рейтинга в источнике")
    fetched_at: datetime | None = Field(
        default=None, description="Момент загрузки рейтинга из источника (UTC)"
    )
    quality: RatingQuality | None = Field(
        default=None,
        description=(
            "Группа качества: `investment_prime` (AAA..AA-), `investment_mid` (A+..BBB-), "
            "`speculative` (BB+..B-), `distressed` (CCC..D); `null` — код не распознан"
        ),
    )


class RiskAssessmentSchema(ApiModel):
    """Результат риск-скоринга на момент запроса."""

    level: RiskLevel
    score: int = Field(ge=0, le=100)
    reasons: list[str] = Field(description="Человекочитаемые причины риска")


class IssuerFinancialItem(ApiModel):
    """Финансовые показатели эмитента за отчётный год (ГИР БО).

    Отсутствующая в форме строка отдаётся как ``null`` (а не ``"0.00"``): ноль
    был бы утверждением о факте, которого в отчётности нет.
    """

    year: int
    revenue: str | None = Field(default=None, description="Выручка (2110), ₽")
    net_profit: str | None = Field(default=None, description="Чистая прибыль (2400), ₽")
    total_debt: str | None = Field(default=None, description="Совокупный долг (1410 + 1510), ₽")
    short_term_debt: str | None = Field(default=None, description="Краткосрочные займы (1510), ₽")
    long_term_debt: str | None = Field(default=None, description="Долгосрочные займы (1410), ₽")
    equity: str | None = Field(default=None, description="Собственный капитал (1300), ₽")
    cash: str | None = Field(default=None, description="Денежные средства (1250), ₽")
    current_assets: str | None = Field(default=None, description="Оборотные активы (1200), ₽")
    total_assets: str | None = Field(default=None, description="Итого активы (1600), ₽")
    interest_expense: str | None = Field(default=None, description="Проценты к уплате (2330), ₽")
    profit_before_tax: str | None = Field(
        default=None, description="Прибыль до налогообложения (2300), ₽"
    )
    receivables: str | None = Field(default=None, description="Дебиторская задолженность (1230), ₽")
    active_lawsuits_sum: str = Field(description="Сумма активных судебных исков, ₽")
    source: str | None = Field(
        default=None, description="Источник данных: `girbo`; `null` — демо-данные seed"
    )
    fetched_at: datetime | None = Field(
        default=None, description="Момент загрузки отчётности из источника (UTC)"
    )
    debt_to_equity: str | None = Field(default=None, description="Долг / капитал, %")
    net_margin_percent: str | None = Field(default=None, description="Рентабельность по ЧП, %")


class IssuerFinancialRatiosSchema(ApiModel):
    """Коэффициенты по последнему раскрытому году и динамика год к году."""

    year: int | None = Field(default=None, description="Год, за который посчитаны коэффициенты")
    debt_to_equity: str | None = Field(default=None, description="Долг / собственный капитал, x")
    debt_to_revenue: str | None = Field(default=None, description="Долг / выручка, x")
    short_term_debt_share: str | None = Field(
        default=None, description="Доля краткосрочного долга в совокупном, 0..1"
    )
    cash_to_short_term_debt: str | None = Field(
        default=None, description="Покрытие краткосрочного долга деньгами, x"
    )
    net_margin_percent: str | None = Field(default=None, description="Рентабельность по ЧП, %")
    revenue_yoy_percent: str | None = Field(
        default=None, description="Динамика выручки год к году, %"
    )
    net_profit_yoy_percent: str | None = Field(
        default=None, description="Динамика чистой прибыли год к году, %"
    )
    interest_coverage: str | None = Field(
        default=None, description="Покрытие процентов (EBIT / проценты к уплате), x"
    )
    receivables_to_revenue: str | None = Field(
        default=None, description="Дебиторская задолженность / выручка, 0..1"
    )
    receivables_yoy_percent: str | None = Field(
        default=None, description="Динамика дебиторской задолженности год к году, %"
    )
    negative_equity: bool = Field(description="Собственный капитал отрицательный или нулевой")
    years_available: int = Field(default=0, description="Сколько отчётных лет есть в базе")


class DebtSpiralSignalSchema(ApiModel):
    """Один сигнал долговой спирали по выпускам ЦФА эмитента."""

    code: str = Field(description="Машинный код сигнала")
    severity: RiskSeverity = Field(description="Серьёзность сигнала")
    title: str = Field(description="Короткий заголовок")
    detail: str = Field(description="Расшифровка: выпуски, даты, суммы, пороги")


class DebtSpiralSchema(ApiModel):
    """Результат детектора долговой спирали."""

    has_signals: bool = Field(description="Обнаружен хотя бы один сигнал")
    signals: list[DebtSpiralSignalSchema] = Field(
        default_factory=list, description="Найденные сигналы (разные типы, дубли схлопнуты)"
    )
    active_dfa_volume: str | None = Field(
        default=None, description="Объём активных (непогашенных) ЦФА, ₽"
    )


class MoexBondItem(ApiModel):
    """Облигация эмитента на Мосбирже — эталон доходности."""

    secid: str
    short_name: str
    ytm_percent: str
    maturity_date: date
    liquidity_tier: LiquidityTier
    is_traded: bool = Field(default=True, description="Торгуется ли бумага на дату выгрузки")
    turnover_rub: str | None = Field(default=None, description="Дневной оборот, ₽")
    num_trades: int | None = Field(default=None, description="Количество сделок за день")
    updated_at: datetime | None = Field(
        default=None, description="Момент обновления рыночных данных (UTC)"
    )
    benchmark_for: list[str] = Field(
        default_factory=list,
        description="Идентификаторы выпусков ЦФА, для которых бумага выбрана бенчмарком",
    )


class IssuerBankMetricsSchema(ApiModel):
    """Срез банковской отчётности и нормативов ЦБ РФ (ф.123 / 806 / 807)."""

    report_date: date = Field(description="Отчётная дата среза ЦБ РФ")
    reg_number: int = Field(description="Регистрационный номер КО в Банке России")
    capital_f123: str | None = Field(default=None, description="Капитал (форма 123), ₽")
    total_assets_f806: str | None = Field(default=None, description="Всего активов (форма 806), ₽")
    total_liabilities_f806: str | None = Field(
        default=None, description="Всего обязательств (форма 806), ₽"
    )
    equity_f806: str | None = Field(
        default=None, description="Источники собственных средств (форма 806), ₽"
    )
    net_profit_f807: str | None = Field(
        default=None, description="Прибыль (убыток) за период (форма 807), ₽"
    )
    n1_0: str | None = Field(default=None, description="Норматив достаточности капитала Н1.0, %")
    n1_1: str | None = Field(default=None, description="Норматив базового капитала Н1.1, %")
    n1_2: str | None = Field(default=None, description="Норматив основного капитала Н1.2, %")
    source: str = Field(default="cbr_soap", description="Источник данных: cbr_soap")
    fetched_at: datetime | None = Field(default=None, description="Момент загрузки (UTC)")


class IssuerLitigationSnapshotSchema(ApiModel):
    """Снимок арбитражных исков (ответчик) и банкротных сигналов Федресурса."""

    as_of_date: date = Field(description="Дата среза агрегатов (МСК)")
    fetched_at: datetime = Field(description="Момент получения данных (UTC)")
    source: str = Field(description="Источник: fedresurs / checko / merged")
    def_count_90d: int | None = Field(default=None, description="Дел (ответчик) за 90 дней")
    def_sum_90d: str | None = Field(default=None, description="Сумма исков (ответчик) за 90 дн., ₽")
    def_count_180d: int | None = Field(default=None, description="Дел (ответчик) за 180 дней")
    def_sum_180d: str | None = Field(default=None, description="Сумма исков за 180 дн., ₽")
    def_count_prev_365d: int | None = Field(
        default=None, description="Базовая линия: дел за 365 дн."
    )
    def_sum_prev_365d: str | None = Field(
        default=None, description="Базовая линия: сумма за 365 дн., ₽"
    )
    def_active_count: int | None = Field(default=None, description="Активные незавершённые дела")
    def_active_sum: str | None = Field(default=None, description="Сумма активных исков, ₽")
    material_threshold_used: str | None = Field(
        default=None, description="Порог существенности одного иска (для банков), ₽"
    )
    bankruptcy_cases_active: int | None = Field(
        default=None, description="Активные банкротные дела (тип Б)"
    )
    fedresurs_status_code: str | None = Field(
        default=None, description="Код статуса юрлица в Федресурсе / ЕГРЮЛ"
    )
    fedresurs_is_bankrupt: bool = Field(
        default=False, description="В процедуре банкротства / признан банкротом"
    )
    fedresurs_debtor_intentions_90d: int = Field(
        default=0, description="Уведомлений кредиторов о намерении банкротить за 90 дн."
    )
    fedresurs_last_debtor_intention_date: date | None = Field(
        default=None, description="Дата последнего намерения кредитора против эмитента"
    )


class IssuerCardResponse(ApiModel):
    """Полная карточка эмитента."""

    issuer_id: int = Field(
        description="Внутренний идентификатор эмитента (ключ эндпоинтов ИИ-аудита `…/audit`)",
    )
    inn: str
    name: str
    short_name: str | None
    ogrn: str | None
    credit_rating: str | None = Field(
        default=None,
        description="Рейтинг из колонки `issuers.credit_rating` (legacy / демо-данные seed)",
    )
    ratings: list[IssuerRatingItem] = Field(
        default_factory=list,
        description="Рейтинги агентств АКРА / Эксперт РА (действующие и отозванные)",
    )
    best_rating: str | None = Field(
        default=None,
        description=(
            "Актуальный рейтинг для карточки: лучший действующий из реестров агентств, "
            "иначе значение legacy-колонки `credit_rating`; `null` — действующего рейтинга нет"
        ),
    )
    risk_level: RiskLevel = Field(description="Уровень риска из БД (результат пайплайна)")
    issuer_kind: IssuerKind | None = Field(
        default=None,
        description="Тип эмитента: bank / spv / leasing / corporate",
    )
    risk_data_status: str | None = Field(
        default=None,
        description="Достаточность данных о риске: assessed / data_insufficient / unknown",
    )
    bank_metrics: list[IssuerBankMetricsSchema] = Field(
        default_factory=list,
        description="Срезы банковской отчётности и нормативов ЦБ РФ (от новых к старым)",
    )
    litigation_snapshot: IssuerLitigationSnapshotSchema | None = Field(
        default=None,
        description="Последний снимок арбитражных дел и банкротных сигналов Федресурса",
    )
    risk_factors: list[RiskFactor] = Field(
        description="Структурированные факторы риска: code, severity, title, detail"
    )
    risk_reasons: list[str] = Field(
        default_factory=list,
        description="Человекочитаемые причины риска (совместимость с текущим UI)",
    )
    risk_assessment: RiskAssessmentSchema = Field(description="Скоринг, пересчитанный на запросе")
    financials: list[IssuerFinancialItem] = Field(
        description="Отчётность ГИР БО по годам (от новых к старым); отсутствующие строки — null"
    )
    financial_ratios: IssuerFinancialRatiosSchema | None = Field(
        default=None, description="Коэффициенты последнего раскрытого года и динамика год к году"
    )
    debt_spiral: DebtSpiralSchema = Field(description="Сигналы долговой спирали по выпускам ЦФА")
    moex_bond_gspread_bps: str | None = Field(
        default=None,
        description=(
            "Медианный G-spread биржевых облигаций эмитента к кривой ОФЗ, б.п. "
            "(рыночный барометр риска); `null` — сопоставимых торгуемых бумаг нет"
        ),
    )
    moex_bond_count: int | None = Field(
        default=None, description="Сколько облигаций участвовало в расчёте медианного спреда"
    )
    moex_bond_gspread_clamped: bool | None = Field(
        default=None,
        description=(
            "true — срок бумаги вне диапазона теноров кривой ОФЗ: доходность "
            "взята по краю кривой, G-spread приблизительный"
        ),
    )
    moex_bond_updated_at: datetime | None = Field(
        default=None, description="Момент расчёта рыночного G-spread (UTC)"
    )
    issues: list[IssueListItem]
    moex_bonds: list[MoexBondItem]
    generated_at: datetime
