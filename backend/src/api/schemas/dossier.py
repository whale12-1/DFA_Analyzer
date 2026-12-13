"""Схемы API полного досье эмитента (`GET /api/v1/issuers/{inn}/dossier`)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import Field

from api.schemas.common import ApiModel
from api.schemas.issuers import IssuerFinancialRatiosSchema, RiskFactor
from domain.audit import AuditRiskLevel
from domain.types import CouponType, ExtractionStatus, LiquidityTier, RatingQuality, RiskLevel


class DossierCompanyProfileItem(ApiModel):
    """Краткая справка/история компании и честный статус источника."""

    status: str = Field(description="ok / missing / unavailable")
    summary: str | None = Field(default=None, description="Краткая сводка о компании")
    history: list[str] = Field(default_factory=list, description="Тезисы истории компании")
    source: str = Field(description="Источник: wikipedia / issuer_report / none")
    source_url: str | None = Field(default=None, description="Ссылка на источник")
    reason: str | None = Field(default=None, description="Причина статуса missing/unavailable")
    fetched_at: datetime | None = Field(default=None, description="Момент получения (UTC)")


class DossierRatingItem(ApiModel):
    """Кредитный рейтинг эмитента из реестра агентства."""

    agency: str = Field(description="Слаг агентства: acra / raexpert")
    rating: str = Field(description="Код рейтинга в записи агентства")
    outlook: str | None = Field(default=None, description="Прогноз")
    grade: int | None = Field(default=None, description="Грейд 0..21 (0 — AAA)")
    quality: RatingQuality | None = Field(default=None, description="Группа качества")
    rating_date: date | None = Field(default=None, description="Дата рейтингового действия")
    is_withdrawn: bool = Field(description="Рейтинг отозван")
    source_url: str | None = Field(default=None, description="Карточка рейтинга в источнике")


class DossierFinancialYearItem(ApiModel):
    """Одна строка финансовой отчётности эмитента за год."""

    year: int
    revenue: str | None = Field(default=None, description="Выручка, ₽")
    net_profit: str | None = Field(default=None, description="Чистая прибыль, ₽")
    total_debt: str | None = Field(default=None, description="Совокупный долг, ₽")
    equity: str | None = Field(default=None, description="Собственный капитал, ₽")
    cash: str | None = Field(default=None, description="Денежные средства, ₽")
    interest_expense: str | None = Field(default=None, description="Проценты к уплате, ₽")


class DossierLegalTermItem(ApiModel):
    """Юридическая оговорка выпуска из PDF «Решение о выпуске»."""

    code: str
    title: str
    detected: bool | None = Field(default=None, description="true/false/null — оговорка")
    quote: str | None = Field(default=None, description="Точная цитата из PDF")
    page: int | None = Field(default=None, description="Страница PDF")


class DossierIssueItem(ApiModel):
    """Выпуск ЦФА эмитента с извлечёнными условиями."""

    issue_id: int
    ois_name: str
    external_id: str
    title: str
    coupon_type: CouponType | None = None
    coupon_rate: str | None = Field(default=None, description="Ставка купона, %")
    floater_spread: str | None = Field(default=None, description="Спред флоатера, п.п.")
    placement_date: date | None = None
    maturity_date: date | None = None
    issue_volume: str | None = Field(default=None, description="Объём выпуска, ₽")
    is_qualified_only: bool = False
    has_collateral: bool | None = None
    has_call_option: bool | None = None
    has_put_option: bool | None = None
    extraction_status: ExtractionStatus = ExtractionStatus.COMPLETE
    promised_xirr_pct: str | None = Field(default=None, description="Доходность XIRR, %")
    legal_terms: list[DossierLegalTermItem] = Field(default_factory=list)


class DossierMoexBondItem(ApiModel):
    """Облигация эмитента на Мосбирже со спредом к ОФЗ."""

    secid: str
    short_name: str
    ytm_percent: str = Field(description="Доходность к погашению, %")
    maturity_date: date
    liquidity_tier: LiquidityTier
    is_traded: bool = True
    turnover_rub: str | None = Field(default=None, description="Дневной оборот, ₽")
    num_trades: int | None = Field(default=None, description="Количество сделок")
    spread_to_ofz_bps: str | None = Field(default=None, description="G-spread к ОФЗ, б.п.")
    updated_at: datetime | None = Field(default=None, description="Момент обновления данных")


class DossierFactItem(ApiModel):
    """Наблюдаемый факт досье с параметрами."""

    code: str
    severity: str = Field(description="info / low / medium / high")
    title: str
    detail: str
    source: str = Field(description="detector / moex / audit")
    params: dict[str, Any] = Field(default_factory=dict, description="Параметры факта")


class DossierAuditItem(ApiModel):
    """Сохранённый ИИ-аудит отчётности эмитента."""

    risk_level: AuditRiskLevel
    summary: str
    red_flags: list[str] = Field(default_factory=list)
    source: str
    model_name: str
    generated_at: datetime | None = None


class IssuerDossierResponse(ApiModel):
    """Полное досье эмитента: компания, финансы, выпуски, MOEX, рейтинги и факты."""

    issuer_id: int
    inn: str
    name: str
    short_name: str | None
    ogrn: str | None
    company_profile: DossierCompanyProfileItem
    ratings: list[DossierRatingItem] = Field(default_factory=list)
    financials: list[DossierFinancialYearItem] = Field(default_factory=list)
    financial_ratios: IssuerFinancialRatiosSchema | None = None
    issues: list[DossierIssueItem] = Field(default_factory=list)
    moex_bonds: list[DossierMoexBondItem] = Field(default_factory=list)
    moex_gspread_bps: str | None = Field(default=None, description="Медианный G-spread к ОФЗ")
    moex_bond_count: int | None = Field(default=None, description="Сколько бумаг в медиане")
    facts: list[DossierFactItem] = Field(default_factory=list)
    risk_level: RiskLevel
    risk_score: int
    risk_factors: list[RiskFactor] = Field(default_factory=list)
    audit: DossierAuditItem | None = None
    notes: list[str] = Field(default_factory=list, description="Чего в досье нет")
    generated_at: datetime
