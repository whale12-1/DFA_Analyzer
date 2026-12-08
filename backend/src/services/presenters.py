"""Презентация: преобразование доменных/ORM-структур в схемы API.

Все Decimal-величины конвертируются в канонические строки
(`api.schemas.common.money_to_str` / `percent_to_str`), чтобы клиенты не
сталкивались с потерей точности в JSON-числах.
"""

from __future__ import annotations

from api.schemas.common import bps_to_str, money_to_str, percent_to_str, utc_now
from api.schemas.issuers import (
    IssuerCardResponse,
    IssuerFinancialItem,
    MoexBondItem,
    RiskAssessmentSchema,
    RiskFactor,
)
from api.schemas.issues import IssueListItem
from db.models.issuer import IssuerFinancial
from domain.money import safe_divide
from services.issuers import IssuerCardData
from services.issues import IssueRow


def issue_list_item(row: IssueRow) -> IssueListItem:
    """Строка скринера из выпуска и его метрик."""
    issue = row.issue
    metrics = row.metrics
    benchmark = metrics.benchmark
    return IssueListItem(
        id=issue.id,
        ois_name=issue.ois_name,
        external_id=issue.external_id,
        title=issue.title,
        issuer_inn=issue.issuer_inn,
        issuer_name=issue.issuer.short_name or issue.issuer.name,
        issuer_credit_rating=issue.issuer.credit_rating,
        risk_level=issue.issuer.risk_level,
        coupon_type=issue.coupon_type,
        nominal=money_to_str(issue.nominal) or "0.00",
        issue_volume=money_to_str(issue.issue_volume) or "0.00",
        placement_price_percent=percent_to_str(issue.placement_price_percent) or "100.0000",
        coupon_rate=percent_to_str(issue.coupon_rate),
        floater_spread=percent_to_str(issue.floater_spread),
        placement_date=issue.placement_date,
        maturity_date=issue.maturity_date,
        is_qualified_only=issue.is_qualified_only,
        has_call_option=issue.has_call_option,
        validation_status=issue.validation_status,
        yield_gross_percent=percent_to_str(metrics.summary.yield_gross_percent) or "0.0000",
        yield_net_percent=percent_to_str(metrics.summary.yield_net_percent) or "0.0000",
        benchmark_secid=benchmark.secid if benchmark else None,
        benchmark_ytm_percent=percent_to_str(benchmark.ytm) if benchmark else None,
        spread_to_benchmark_bps=bps_to_str(metrics.spread_bps),
        premium_class=metrics.premium_class,
    )


def financial_item(financials: IssuerFinancial) -> IssuerFinancialItem:
    """Строка финансовой отчётности с производными коэффициентами."""
    debt_to_equity = safe_divide(financials.total_debt, financials.equity)
    net_margin = safe_divide(financials.net_profit, financials.revenue)
    return IssuerFinancialItem(
        year=financials.year,
        revenue=money_to_str(financials.revenue) or "0.00",
        net_profit=money_to_str(financials.net_profit) or "0.00",
        total_debt=money_to_str(financials.total_debt) or "0.00",
        equity=money_to_str(financials.equity) or "0.00",
        active_lawsuits_sum=money_to_str(financials.active_lawsuits_sum) or "0.00",
        debt_to_equity=percent_to_str(debt_to_equity * 100) if financials.equity else None,
        net_margin_percent=percent_to_str(net_margin * 100) if financials.revenue else None,
    )


def issuer_card_response(data: IssuerCardData) -> IssuerCardResponse:
    """Полная карточка эмитента."""
    issuer = data.issuer
    risk_factors = [
        RiskFactor(text=str(item.get("text", "")), points=item.get("points"))
        for item in (issuer.risk_reasons or [])
        if isinstance(item, dict)
    ]
    return IssuerCardResponse(
        inn=issuer.inn,
        name=issuer.name,
        short_name=issuer.short_name,
        ogrn=issuer.ogrn,
        credit_rating=issuer.credit_rating,
        risk_level=issuer.risk_level,
        risk_factors=risk_factors,
        risk_assessment=RiskAssessmentSchema(
            level=data.risk_level,
            score=data.risk_score,
            reasons=list(data.reason_texts),
        ),
        financials=[financial_item(item) for item in issuer.financials],
        issues=[issue_list_item(row) for row in data.issue_rows],
        moex_bonds=[
            MoexBondItem(
                secid=bond.secid,
                short_name=bond.short_name,
                ytm_percent=percent_to_str(bond.ytm) or "0.0000",
                maturity_date=bond.maturity_date,
                liquidity_tier=bond.liquidity_tier,
            )
            for bond in issuer.moex_bonds
        ],
        generated_at=utc_now(),
    )
