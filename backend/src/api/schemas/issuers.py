"""Схемы API для карточки эмитента («рентген» эмитента)."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import Field

from api.schemas.common import ApiModel
from api.schemas.issues import IssueListItem
from domain.types import LiquidityTier, RiskLevel


class RiskFactor(ApiModel):
    """Одна причина риска из объяснимого скоринга."""

    text: str = Field(description="Формулировка риска")
    points: int | None = Field(default=None, description="Вклад в балл скоринга")


class RiskAssessmentSchema(ApiModel):
    """Результат риск-скоринга на момент запроса."""

    level: RiskLevel
    score: int = Field(ge=0, le=100)
    reasons: list[str] = Field(description="Человекочитаемые причины риска")


class IssuerFinancialItem(ApiModel):
    """Финансовые показатели эмитента за отчётный год (ГИР БО)."""

    year: int
    revenue: str
    net_profit: str
    total_debt: str
    equity: str
    active_lawsuits_sum: str
    debt_to_equity: str | None = Field(default=None, description="Долг / собственный капитал")
    net_margin_percent: str | None = Field(default=None, description="Рентабельность по ЧП, %")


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


class IssuerCardResponse(ApiModel):
    """Полная карточка эмитента."""

    inn: str
    name: str
    short_name: str | None
    ogrn: str | None
    credit_rating: str | None
    risk_level: RiskLevel = Field(description="Уровень риска из БД (результат пайплайна)")
    risk_factors: list[RiskFactor] = Field(description="Причины риска, сохранённые пайплайном")
    risk_assessment: RiskAssessmentSchema = Field(description="Скоринг, пересчитанный на запросе")
    financials: list[IssuerFinancialItem]
    issues: list[IssueListItem]
    moex_bonds: list[MoexBondItem]
    generated_at: datetime
