"""Презентация: преобразование доменных/ORM-структур в схемы API.

Все Decimal-величины конвертируются в канонические строки
(`api.schemas.common.money_to_str` / `percent_to_str`), чтобы клиенты не
сталкивались с потерей точности в JSON-числах.

Здесь нет расчётов доходности: значения берутся из материализованной
``issue_metrics`` (XIRR, спреды) и только форматируются.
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
from api.schemas.issues import (
    ExtractionNoteItem,
    IssueCardResponse,
    IssueCashFlowItem,
    IssueListItem,
    IssueMetricsSchema,
    LegalClauseItem,
)
from db.models.issuer import IssuerFinancial
from db.models.metrics import IssueMetrics
from db.models.moex import MoexBond
from domain.money import ZERO, safe_divide
from domain.returns import classify_premium
from services.issuers import IssuerCardData
from services.issues import IssueRow


def issue_list_item(row: IssueRow) -> IssueListItem:
    """Строка скринера из выпуска и его материализованных метрик."""
    issue = row.issue
    metrics = row.metrics
    issuer = issue.issuer
    issuer_name = (
        (issuer.short_name or issuer.name) if issuer is not None else issue.issuer_name
    ) or issue.external_id
    return IssueListItem(
        id=issue.id,
        ois_name=issue.ois_name,
        external_id=issue.external_id,
        title=issue.title,
        issuer_inn=issue.issuer_inn,
        issuer_name=issuer_name,
        issuer_credit_rating=issuer.credit_rating if issuer is not None else None,
        risk_level=issuer.risk_level if issuer is not None else None,
        coupon_type=issue.coupon_type,
        nominal=money_to_str(issue.nominal),
        issue_volume=money_to_str(issue.issue_volume),
        placement_price_percent=percent_to_str(issue.placement_price_percent) or "100.0000",
        coupon_rate=percent_to_str(issue.coupon_rate),
        floater_spread=percent_to_str(issue.floater_spread),
        placement_date=issue.placement_date,
        maturity_date=issue.maturity_date,
        is_qualified_only=issue.is_qualified_only,
        has_call_option=issue.has_call_option,
        has_put_option=issue.has_put_option,
        has_collateral=issue.has_collateral,
        validation_status=issue.validation_status,
        extraction_status=issue.extraction_status,
        is_demo=issue.is_demo,
        source_url=issue.source_url,
        has_document=issue.document_raw_id is not None,
        yield_gross_percent=percent_to_str(metrics.gross_xirr) if metrics else None,
        yield_net_percent=percent_to_str(metrics.net_xirr_13) if metrics else None,
        yield_net_15_percent=percent_to_str(metrics.net_xirr_15) if metrics else None,
        days_to_maturity=metrics.days_to_maturity if metrics else None,
        benchmark_secid=metrics.moex_benchmark_secid if metrics else None,
        benchmark_ytm_percent=percent_to_str(metrics.moex_benchmark_ytm) if metrics else None,
        spread_to_benchmark_bps=bps_to_str(metrics.spread_to_moex_bps) if metrics else None,
        ofz_benchmark_ytm=percent_to_str(metrics.ofz_benchmark_ytm) if metrics else None,
        spread_to_ofz_bps=bps_to_str(metrics.spread_to_ofz_bps) if metrics else None,
        premium_class=classify_premium(metrics.spread_to_moex_bps) if metrics else None,
    )


def issue_metrics_schema(metrics: IssueMetrics | None) -> IssueMetricsSchema | None:
    """Материализованные метрики выпуска → схема API (Decimal → строки)."""
    if metrics is None:
        return None
    return IssueMetricsSchema(
        gross_xirr=percent_to_str(metrics.gross_xirr),
        net_xirr_13=percent_to_str(metrics.net_xirr_13),
        net_xirr_15=percent_to_str(metrics.net_xirr_15),
        days_to_maturity=metrics.days_to_maturity,
        cbr_key_rate_used=percent_to_str(metrics.cbr_key_rate_used),
        benchmark_secid=metrics.moex_benchmark_secid,
        benchmark_ytm=percent_to_str(metrics.moex_benchmark_ytm),
        spread_to_moex_bps=bps_to_str(metrics.spread_to_moex_bps),
        ofz_benchmark_ytm=percent_to_str(metrics.ofz_benchmark_ytm),
        spread_to_ofz_bps=bps_to_str(metrics.spread_to_ofz_bps),
        premium_class=classify_premium(metrics.spread_to_moex_bps),
        computed_at=metrics.computed_at,
    )


def _legal_terms(issue_row: IssueRow) -> list[LegalClauseItem]:
    """Юридические оговорки из JSONB (с защитой от мусора в данных)."""
    items: list[LegalClauseItem] = []
    for raw in issue_row.issue.legal_terms or []:
        if not isinstance(raw, dict) or not raw.get("code"):
            continue
        page = raw.get("page")
        items.append(
            LegalClauseItem(
                code=str(raw["code"]),
                title=str(raw.get("title") or raw["code"]),
                detected=raw.get("detected") if isinstance(raw.get("detected"), bool) else None,
                quote=str(raw["quote"]) if raw.get("quote") else None,
                page=page if isinstance(page, int) else None,
            )
        )
    return items


def _extraction_notes(issue_row: IssueRow) -> list[ExtractionNoteItem]:
    """Замечания валидатора из JSONB."""
    items: list[ExtractionNoteItem] = []
    for raw in issue_row.issue.extraction_notes or []:
        if not isinstance(raw, dict) or not raw.get("code"):
            continue
        items.append(
            ExtractionNoteItem(
                code=str(raw["code"]),
                message=str(raw.get("message") or ""),
            )
        )
    return items


def issue_card_response(row: IssueRow) -> IssueCardResponse:
    """Полная карточка выпуска: параметры, метрики, график, оговорки."""
    issue = row.issue
    issuer = issue.issuer
    issuer_name = (
        (issuer.short_name or issuer.name) if issuer is not None else issue.issuer_name
    ) or issue.external_id
    has_document = issue.document_raw_id is not None
    return IssueCardResponse(
        id=issue.id,
        ois_name=issue.ois_name,
        external_id=issue.external_id,
        title=issue.title,
        issuer_inn=issue.issuer_inn,
        issuer_name=issuer_name,
        issuer_credit_rating=issuer.credit_rating if issuer is not None else None,
        risk_level=issuer.risk_level if issuer is not None else None,
        coupon_type=issue.coupon_type,
        nominal=money_to_str(issue.nominal),
        issue_volume=money_to_str(issue.issue_volume),
        placement_price_percent=percent_to_str(issue.placement_price_percent) or "100.0000",
        coupon_rate=percent_to_str(issue.coupon_rate),
        floater_spread=percent_to_str(issue.floater_spread),
        placement_date=issue.placement_date,
        maturity_date=issue.maturity_date,
        is_qualified_only=issue.is_qualified_only,
        has_call_option=issue.has_call_option,
        has_put_option=issue.has_put_option,
        has_collateral=issue.has_collateral,
        validation_status=issue.validation_status,
        extraction_status=issue.extraction_status,
        extraction_notes=_extraction_notes(row),
        legal_terms=_legal_terms(row),
        is_demo=issue.is_demo,
        source_url=issue.source_url,
        has_document=has_document,
        document_url=f"/api/v1/issues/{issue.id}/document" if has_document else None,
        extracted_at=issue.extracted_at,
        cashflows=[
            IssueCashFlowItem(
                payment_date=record.payment_date,
                amount=money_to_str(record.amount) or "0.00",
                flow_type=record.flow_type,
            )
            for record in sorted(issue.cashflows, key=lambda item: item.payment_date)
        ],
        metrics=issue_metrics_schema(row.metrics),
        generated_at=utc_now(),
    )


def financial_item(financials: IssuerFinancial) -> IssuerFinancialItem:
    """Строка финансовой отчётности с производными коэффициентами.

    Строка отчётности может отсутствовать в форме ГИР БО (упрощённая отчётность,
    кредитные организации) — тогда в UI уходит ``"0.00"``, а коэффициент не
    считается, чтобы не выдавать «ноль» за факт.
    """
    total_debt = financials.total_debt if financials.total_debt is not None else ZERO
    equity = financials.equity if financials.equity is not None else ZERO
    net_profit = financials.net_profit if financials.net_profit is not None else ZERO
    revenue = financials.revenue if financials.revenue is not None else ZERO
    debt_to_equity = safe_divide(total_debt, equity)
    net_margin = safe_divide(net_profit, revenue)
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


def moex_bond_item(bond: MoexBond, benchmarks: dict[str, tuple[str, ...]]) -> MoexBondItem:
    """Строка таблицы облигаций эмитента с отметкой выбранного бенчмарка."""
    return MoexBondItem(
        secid=bond.secid,
        short_name=bond.short_name,
        ytm_percent=percent_to_str(bond.ytm) or "0.0000",
        maturity_date=bond.maturity_date,
        liquidity_tier=bond.liquidity_tier,
        is_traded=bond.is_traded,
        turnover_rub=money_to_str(bond.turnover_rub),
        num_trades=bond.num_trades,
        updated_at=bond.updated_at,
        benchmark_for=list(benchmarks.get(bond.secid, ())),
    )


def issuer_card_response(data: IssuerCardData) -> IssuerCardResponse:
    """Полная карточка эмитента."""
    issuer = data.issuer
    risk_factors = [
        RiskFactor(text=str(item.get("text", "")), points=item.get("points"))
        for item in (issuer.risk_reasons or [])
        if isinstance(item, dict)
    ]
    benchmarks = data.benchmark_map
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
            moex_bond_item(bond, benchmarks)
            for bond in sorted(issuer.moex_bonds, key=lambda item: item.maturity_date)
        ],
        generated_at=utc_now(),
    )
