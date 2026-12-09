"""Схемы API для выпусков ЦФА (скринер)."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import Field

from api.schemas.common import ApiModel
from domain.types import CouponType, PremiumClass, RiskLevel, ValidationStatus


class IssueListItem(ApiModel):
    """Строка скринера: выпуск + эмитент + рассчитанная доходность и спред."""

    id: int
    ois_name: str = Field(description="Информационная система (ОИС), где выпущен ЦФА")
    external_id: str = Field(description="Идентификатор выпуска в ОИС")
    title: str
    issuer_inn: str
    issuer_name: str
    issuer_credit_rating: str | None = None
    risk_level: RiskLevel
    coupon_type: CouponType
    nominal: str = Field(description="Номинал, ₽ (Decimal-строка)")
    issue_volume: str = Field(description="Объём выпуска, ₽")
    placement_price_percent: str = Field(description="Цена размещения, % от номинала")
    coupon_rate: str | None = Field(default=None, description="Ставка купона, % годовых")
    floater_spread: str | None = Field(default=None, description="Спред флоатера, п.п.")
    placement_date: date
    maturity_date: date
    is_qualified_only: bool
    has_call_option: bool
    validation_status: ValidationStatus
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
