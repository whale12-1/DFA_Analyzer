"""Презентация: преобразование доменных/ORM-структур в схемы API.

Все Decimal-величины конвертируются в канонические строки
(`api.schemas.common.money_to_str` / `percent_to_str`), чтобы клиенты не
сталкивались с потерей точности в JSON-числах.

Здесь нет расчётов доходности: значения берутся из материализованной
``issue_metrics`` (XIRR, спреды) и только форматируются.
"""

from __future__ import annotations

from decimal import Decimal

from api.schemas.audit import (
    IssuerAuditDetails,
    IssuerAuditFlagItem,
    IssuerAuditFragmentItem,
    IssuerAuditResponse,
    IssuerAuditSourceItem,
    IssuerDisclosureStatusItem,
)
from api.schemas.common import bps_to_str, decimal_to_str, money_to_str, percent_to_str, utc_now
from api.schemas.dossier import (
    DossierAuditItem,
    DossierCompanyProfileItem,
    DossierFactItem,
    DossierFinancialYearItem,
    DossierIssueItem,
    DossierLegalTermItem,
    DossierMoexBondItem,
    DossierRatingItem,
    IssuerDossierResponse,
)
from api.schemas.issuers import (
    DebtSpiralSchema,
    DebtSpiralSignalSchema,
    IssuerBankMetricsSchema,
    IssuerCardResponse,
    IssuerFinancialItem,
    IssuerFinancialRatiosSchema,
    IssuerLitigationSnapshotSchema,
    IssuerRatingItem,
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
    IssueReportDetails,
    IssueReportResponse,
    IssueSimulationResponse,
    LegalClauseItem,
    SimulationDriverItem,
    SimulationHistogramBinItem,
)
from api.schemas.upcoming import (
    UpcomingAnnouncementLink,
    UpcomingCountsSchema,
    UpcomingIssuerSchema,
    UpcomingItem,
    UpcomingResponse,
    UpcomingSourceStatusSchema,
)
from core.time import moscow_today
from db.models.bank_metrics import IssuerBankMetrics
from db.models.issuer import Issuer, IssuerFinancial
from db.models.litigation import IssuerLitigationSnapshot
from db.models.metrics import IssueMetrics
from db.models.moex import MoexBond
from db.models.rating import IssuerRating
from domain.audit import SECTION_TITLES, AuditFragmentSummary
from domain.calendar import is_matured
from domain.debt_spiral import DebtSpiralAssessment
from domain.dossier import IssuerDossier
from domain.money import HUNDRED
from domain.ratings import best_active_rating, rating_quality
from domain.ratios import FinancialRatios, single_year_ratios
from domain.returns import classify_premium
from domain.scoring import RiskFactor as DomainRiskFactor
from services.analyst import IssueReportView
from services.audit import IssuerAuditView
from services.issuers import IssuerCardData
from services.issues import IssueRow
from services.risks import financial_year, rating_snapshot
from services.simulation import IssueSimulation
from services.upcoming import UpcomingFeed, UpcomingIssuerInfo
from services.upcoming import UpcomingItem as UpcomingItemData

#: Точность процентов в ответе симуляции: модель считает до 0.01 п.п.
SIMULATION_PRECISION = Decimal("0.01")


def _pct2(value: Decimal) -> str:
    """Процент симуляции канонической строкой с 2 знаками (``"18.42"``)."""
    return decimal_to_str(value, SIMULATION_PRECISION)


def issuer_rating_item(rating: IssuerRating) -> IssuerRatingItem:
    """Строка `issuer_ratings` → схема API (группа качества считается доменом)."""
    return IssuerRatingItem(
        agency=rating.agency,
        rating=rating.rating,
        outlook=rating.outlook,
        rating_date=rating.rating_date,
        is_withdrawn=rating.is_withdrawn,
        source_url=rating.source_url,
        fetched_at=rating.fetched_at,
        quality=None if rating.is_withdrawn else rating_quality(rating.rating),
    )


def issuer_rating_code(issuer: Issuer | None) -> str | None:
    """Действующий рейтинг эмитента для бейджа скринера и карточки.

    Приоритет — реестры АКРА / Эксперт РА (лучший из действующих), затем
    legacy-колонка `issuers.credit_rating` (демо-данные seed). Отозванный
    рейтинг не показывается как действующий.
    """
    if issuer is None:
        return None
    best = best_active_rating(tuple(rating_snapshot(item) for item in issuer.ratings))
    return best.rating if best is not None else issuer.credit_rating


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
        issuer_rating=issuer_rating_code(issuer),
        risk_level=issuer.risk_level if issuer is not None else None,
        risk_data_status=row.risk_data_status,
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
        document_unavailable_reason=issue.document_unavailable_reason,
        instrument_kind=issue.instrument_kind,
        is_demo=issue.is_demo,
        is_matured=is_matured(issue.maturity_date, moscow_today()),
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
        ofz_curve_clamped=metrics.ofz_curve_clamped if metrics else None,
        metrics_skip_reason=metrics.metrics_skip_reason if metrics else None,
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
        key_rate_source=metrics.key_rate_source,
        benchmark_secid=metrics.moex_benchmark_secid,
        benchmark_ytm=percent_to_str(metrics.moex_benchmark_ytm),
        spread_to_moex_bps=bps_to_str(metrics.spread_to_moex_bps),
        ofz_benchmark_ytm=percent_to_str(metrics.ofz_benchmark_ytm),
        spread_to_ofz_bps=bps_to_str(metrics.spread_to_ofz_bps),
        ofz_curve_clamped=metrics.ofz_curve_clamped,
        ofz_curve_date=metrics.ofz_curve_date,
        rates_as_of=metrics.rates_as_of,
        metrics_skip_reason=metrics.metrics_skip_reason,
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
        issuer_rating=issuer_rating_code(issuer),
        risk_level=issuer.risk_level if issuer is not None else None,
        risk_data_status=row.risk_data_status,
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
        document_unavailable_reason=issue.document_unavailable_reason,
        instrument_kind=issue.instrument_kind,
        extraction_notes=_extraction_notes(row),
        legal_terms=_legal_terms(row),
        is_demo=issue.is_demo,
        is_matured=is_matured(issue.maturity_date, moscow_today()),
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

    Отсутствующая в форме ГИР БО строка (упрощённая отчётность, кредитные
    организации) отдаётся как ``null`` — ``"0.00"`` выдавал бы «ноль» за факт.
    Коэффициенты строки считаются доменом и тоже остаются ``null``, если
    показателей для них нет.
    """
    ratios = single_year_ratios(financial_year(financials))
    return IssuerFinancialItem(
        year=financials.year,
        revenue=money_to_str(financials.revenue),
        net_profit=money_to_str(financials.net_profit),
        total_debt=money_to_str(financials.total_debt),
        short_term_debt=money_to_str(financials.short_term_debt),
        long_term_debt=money_to_str(financials.long_term_debt),
        equity=money_to_str(financials.equity),
        cash=money_to_str(financials.cash),
        current_assets=money_to_str(financials.current_assets),
        total_assets=money_to_str(financials.total_assets),
        interest_expense=money_to_str(financials.interest_expense),
        profit_before_tax=money_to_str(financials.profit_before_tax),
        receivables=money_to_str(financials.receivables),
        active_lawsuits_sum=money_to_str(financials.active_lawsuits_sum) or "0.00",
        source=financials.source,
        fetched_at=financials.fetched_at,
        debt_to_equity=_percent_from_fraction(ratios.debt_to_equity),
        net_margin_percent=_percent_from_fraction(ratios.net_margin),
    )


def _percent_from_fraction(value: Decimal | None) -> str | None:
    """Доля (``0.0566``) → процентная строка (``"5.6600"``); ``None`` остаётся ``null``."""
    return None if value is None else percent_to_str(value * HUNDRED)


def financial_ratios_schema(ratios: FinancialRatios) -> IssuerFinancialRatiosSchema | None:
    """Коэффициенты эмитента → схема API (``None``, если отчётности нет)."""
    if not ratios.has_data:
        return None
    return IssuerFinancialRatiosSchema(
        year=ratios.year,
        debt_to_equity=percent_to_str(ratios.debt_to_equity),
        debt_to_revenue=percent_to_str(ratios.debt_to_revenue),
        short_term_debt_share=percent_to_str(ratios.short_term_debt_share),
        cash_to_short_term_debt=percent_to_str(ratios.cash_to_short_term_debt),
        net_margin_percent=_percent_from_fraction(ratios.net_margin),
        revenue_yoy_percent=percent_to_str(ratios.revenue_yoy_percent),
        net_profit_yoy_percent=percent_to_str(ratios.net_profit_yoy_percent),
        interest_coverage=percent_to_str(ratios.interest_coverage),
        receivables_to_revenue=percent_to_str(ratios.receivables_to_revenue),
        receivables_yoy_percent=percent_to_str(ratios.receivables_yoy_percent),
        negative_equity=ratios.negative_equity,
        years_available=ratios.years_available,
    )


def risk_factor_item(factor: DomainRiskFactor) -> RiskFactor:
    """Доменный фактор риска → схема API (сохраняем ``text``/``points``)."""
    return RiskFactor(
        text=factor.text,
        points=factor.points,
        code=factor.code,
        severity=factor.severity,
        title=factor.title,
        detail=factor.detail,
        params=dict(factor.params) if factor.params else None,
    )


def debt_spiral_schema(assessment: DebtSpiralAssessment) -> DebtSpiralSchema:
    """Результат детектора долговой спирали → схема API."""
    return DebtSpiralSchema(
        has_signals=assessment.has_signals,
        signals=[
            DebtSpiralSignalSchema(
                code=signal.code,
                severity=signal.severity,
                title=signal.title,
                detail=signal.detail,
            )
            for signal in assessment.signals
        ],
        active_dfa_volume=money_to_str(assessment.active_dfa_volume),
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


def bank_metrics_item(row: IssuerBankMetrics) -> IssuerBankMetricsSchema:
    """ORM-строка банковских форм ЦБ РФ → схема API (Decimal → строки)."""
    return IssuerBankMetricsSchema(
        report_date=row.report_date,
        reg_number=row.reg_number,
        capital_f123=money_to_str(row.capital_f123),
        total_assets_f806=money_to_str(row.total_assets_f806),
        total_liabilities_f806=money_to_str(row.total_liabilities_f806),
        equity_f806=money_to_str(row.equity_f806),
        net_profit_f807=money_to_str(row.net_profit_f807),
        n1_0=percent_to_str(row.n1_0),
        n1_1=percent_to_str(row.n1_1),
        n1_2=percent_to_str(row.n1_2),
        source=row.source,
        fetched_at=row.fetched_at,
    )


def litigation_snapshot_schema(
    row: IssuerLitigationSnapshot | None,
) -> IssuerLitigationSnapshotSchema | None:
    """ORM-строка снимка арбитража/Федресурса → схема API."""
    if row is None:
        return None
    return IssuerLitigationSnapshotSchema(
        as_of_date=row.as_of_date,
        fetched_at=row.fetched_at,
        source=row.source,
        def_count_90d=row.def_count_90d,
        def_sum_90d=money_to_str(row.def_sum_90d),
        def_count_180d=row.def_count_180d,
        def_sum_180d=money_to_str(row.def_sum_180d),
        def_count_prev_365d=row.def_count_prev_365d,
        def_sum_prev_365d=money_to_str(row.def_sum_prev_365d),
        def_active_count=row.def_active_count,
        def_active_sum=money_to_str(row.def_active_sum),
        material_threshold_used=money_to_str(row.material_threshold_used),
        bankruptcy_cases_active=row.bankruptcy_cases_active,
        fedresurs_status_code=row.fedresurs_status_code,
        fedresurs_is_bankrupt=row.fedresurs_is_bankrupt,
        fedresurs_debtor_intentions_90d=row.fedresurs_debtor_intentions_90d,
        fedresurs_last_debtor_intention_date=row.fedresurs_last_debtor_intention_date,
    )


def issuer_card_response(data: IssuerCardData) -> IssuerCardResponse:
    """Полная карточка эмитента с объяснимым риском, коэффициентами и спиралью."""
    issuer = data.issuer
    scoring = data.scoring
    benchmarks = data.benchmark_map
    reason_texts = list(scoring.reason_texts)
    return IssuerCardResponse(
        issuer_id=issuer.id,
        inn=issuer.inn,
        name=issuer.name,
        short_name=issuer.short_name,
        ogrn=issuer.ogrn,
        credit_rating=issuer.credit_rating,
        ratings=[issuer_rating_item(item) for item in issuer.ratings],
        best_rating=issuer_rating_code(issuer),
        risk_level=scoring.level,
        issuer_kind=scoring.issuer_kind,
        risk_data_status=data.risk_data_status,
        bank_metrics=[bank_metrics_item(row) for row in data.bank_metrics],
        litigation_snapshot=litigation_snapshot_schema(data.litigation_snapshot),
        risk_factors=[risk_factor_item(factor) for factor in scoring.factors],
        risk_reasons=reason_texts,
        risk_assessment=RiskAssessmentSchema(
            level=scoring.level,
            score=scoring.score,
            reasons=reason_texts,
        ),
        financials=[financial_item(item) for item in issuer.financials],
        financial_ratios=financial_ratios_schema(scoring.ratios),
        debt_spiral=debt_spiral_schema(scoring.debt_spiral),
        moex_bond_gspread_bps=bps_to_str(issuer.moex_bond_gspread_bps),
        moex_bond_count=issuer.moex_bond_count,
        moex_bond_gspread_clamped=issuer.moex_bond_gspread_clamped,
        moex_bond_updated_at=issuer.moex_bond_updated_at,
        issues=[issue_list_item(row) for row in data.issue_rows],
        moex_bonds=[
            moex_bond_item(bond, benchmarks)
            for bond in sorted(issuer.moex_bonds, key=lambda item: item.maturity_date)
        ],
        generated_at=utc_now(),
    )


def issue_simulation_response(data: IssueSimulation) -> IssueSimulationResponse:
    """Результат симуляции Монте-Карло → схема API (все проценты — строки, 2 знака)."""
    issue = data.issue
    issuer = issue.issuer
    result = data.result
    issuer_name = (
        (issuer.short_name or issuer.name) if issuer is not None else issue.issuer_name
    ) or issue.external_id
    return IssueSimulationResponse(
        issue_id=issue.id,
        ois_name=issue.ois_name,
        external_id=issue.external_id,
        title=issue.title,
        issuer_inn=issue.issuer_inn,
        issuer_name=issuer_name,
        issuer_rating=data.rating_label,
        rating_grade=data.rating_grade,
        risk_level=issuer.risk_level if issuer is not None else None,
        coupon_type=issue.coupon_type,
        nominal=money_to_str(issue.nominal),
        maturity_date=issue.maturity_date,
        maturity_years=round(result.maturity_years, 4),
        key_rate_pct=percent_to_str(data.key_rate_pct) or "0.0000",
        key_rate_shift_bps=data.key_rate_shift_bps,
        revenue_shock_pct=_pct2(Decimal(str(data.revenue_shock_pct))),
        n_simulations=result.n_simulations,
        seed=result.seed,
        promised_xirr_pct=_pct2(result.promised_xirr_pct),
        expected_xirr_pct=_pct2(result.expected_xirr_pct),
        median_xirr_pct=_pct2(result.median_xirr_pct),
        var_95_xirr_pct=_pct2(result.var_95_xirr_pct),
        p10_xirr_pct=_pct2(result.p10_xirr_pct),
        p90_xirr_pct=_pct2(result.p90_xirr_pct),
        default_probability_pct=_pct2(result.default_probability_pct),
        call_probability_pct=_pct2(result.call_probability_pct),
        assumed_annual_pd_pct=_pct2(result.assumed_annual_pd_pct),
        assumed_recovery_rate_pct=_pct2(result.assumed_recovery_rate_pct),
        pd_anchor_source=result.pd_anchor_source,
        has_collateral=data.has_collateral,
        has_call_option=data.has_call_option,
        drivers=[
            SimulationDriverItem(code=item.code, label=item.label, impact=item.impact)
            for item in result.drivers
        ],
        histogram=[
            SimulationHistogramBinItem(
                bin_start_pct=_pct2(bin_item.bin_start_pct),
                bin_end_pct=_pct2(bin_item.bin_end_pct),
                count=bin_item.count,
                share_pct=_pct2(bin_item.share_pct),
            )
            for bin_item in result.histogram
        ],
        generated_at=utc_now(),
    )


#: Дисклеймер отчёта: отчёт автоматический, а не индивидуальная рекомендация.
REPORT_DISCLAIMER = (
    "Отчёт сформирован автоматически (локальная LLM или детерминированные правила) "
    "на основе данных карточки выпуска и не является индивидуальной инвестиционной "
    "рекомендацией."
)


def issue_report_response(data: IssueReportView) -> IssueReportResponse:
    """Ответ сервиса отчёта → схема API (``report=None`` — отчёта в кэше нет)."""
    report = data.report
    details: IssueReportDetails | None = None
    if report is not None:
        content = report.content
        details = IssueReportDetails(
            verdict=content.verdict,
            verdict_label=content.verdict_label,
            summary=content.summary,
            pros=list(content.pros),
            red_flags=list(content.red_flags),
            checklist=list(content.checklist),
            source=report.source,
            model_name=report.model_name,
            prompt_version=report.prompt_version,
            generation_ms=report.generation_ms,
            generated_at=report.created_at,
        )
    return IssueReportResponse(
        issue_id=data.issue_id,
        ois_name=data.ois_name,
        external_id=data.external_id,
        title=data.title,
        issuer_inn=data.issuer_inn,
        issuer_name=data.issuer_name,
        status="missing" if details is None else "ready",
        input_hash=data.input_hash,
        prompt_version=data.prompt_version,
        is_stale=data.is_stale,
        cached=False if report is None else report.cached,
        fallback_reason=None if report is None else report.fallback_reason,
        report=details,
        disclaimer=REPORT_DISCLAIMER,
        generated_at=utc_now(),
    )


#: Дисклеймер ИИ-аудита эмитента.
AUDIT_DISCLAIMER = (
    "ИИ-аудит сформирован автоматически по вырезке разделов загруженного отчёта "
    "(локальная LLM или детерминированные правила) и не является индивидуальной "
    "инвестиционной рекомендацией."
)


def _audit_fragments(
    fragments: tuple[AuditFragmentSummary, ...],
) -> list[IssuerAuditFragmentItem]:
    """Сгруппировать фрагменты по разделу (страницы и суммарная длина)."""
    grouped: dict[str, list[AuditFragmentSummary]] = {}
    for item in fragments:
        grouped.setdefault(item.kind, []).append(item)
    return [
        IssuerAuditFragmentItem(
            section=kind,
            title=SECTION_TITLES.get(kind, kind),
            pages=sorted({item.page for item in group}),
            chars=sum(item.chars for item in group),
        )
        for kind, group in grouped.items()
    ]


def issuer_audit_response(data: IssuerAuditView) -> IssuerAuditResponse:
    """Ответ сервиса ИИ-аудита → схема API (``report=None`` — аудита нет)."""
    report = data.report
    details: IssuerAuditDetails | None = None
    if report is not None:
        content = report.content
        details = IssuerAuditDetails(
            risk_level=content.risk_level,
            summary=content.summary,
            red_flags=[
                IssuerAuditFlagItem(
                    text=flag.text,
                    quote=flag.quote,
                    source_section=flag.source_section,
                    page=flag.page,
                    quote_verified=flag.quote_verified,
                    note=flag.note,
                )
                for flag in content.red_flags
            ],
            related_party_notes=list(content.related_party_notes),
            contingent_liabilities_notes=list(content.contingent_liabilities_notes),
            audit_opinion_notes=list(content.audit_opinion_notes),
            fragments=_audit_fragments(report.fragments),
            source="ollama" if report.source == "ollama" else "fallback",
            model_name=report.model_name,
            prompt_version=report.prompt_version,
            generation_ms=report.generation_ms,
            generated_at=report.created_at,
        )
    disclosure = data.disclosure
    return IssuerAuditResponse(
        issuer_id=data.issuer_id,
        issuer_inn=data.issuer_inn,
        issuer_name=data.issuer_name,
        status="missing" if details is None else "ready",
        prompt_version=data.prompt_version,
        source_doc_hash=data.source_doc_hash,
        is_stale=data.is_stale,
        cached=False if report is None else report.cached,
        fallback_reason=None if report is None else report.fallback_reason,
        report=details,
        sources=[
            IssuerAuditSourceItem(
                raw_document_id=source.raw_document_id,
                kind=source.kind,
                name=source.name,
                period_key=source.period_key,
                doc_hash=source.doc_hash,
                media_type=source.media_type,
                fetched_at=source.fetched_at,
            )
            for source in data.sources
        ],
        disclosure=None
        if disclosure is None
        else IssuerDisclosureStatusItem(
            checked=disclosure.checked,
            available=disclosure.available,
            reason=disclosure.reason,
            companies_found=disclosure.companies_found,
            checked_at=disclosure.checked_at,
            source_url=disclosure.source_url,
        ),
        disclaimer=AUDIT_DISCLAIMER,
        generated_at=utc_now(),
    )


def issuer_dossier_response(dossier: IssuerDossier) -> IssuerDossierResponse:
    """Полное досье эмитента → схема API (Decimal — каноническими строками)."""
    profile = dossier.company_profile
    audit = dossier.audit
    return IssuerDossierResponse(
        issuer_id=dossier.issuer_id,
        inn=dossier.inn,
        name=dossier.name,
        short_name=dossier.short_name,
        ogrn=dossier.ogrn,
        company_profile=DossierCompanyProfileItem(
            status=profile.status,
            summary=profile.summary,
            history=list(profile.history),
            source=profile.source,
            source_url=profile.source_url,
            reason=profile.reason,
            fetched_at=profile.fetched_at,
        ),
        ratings=[
            DossierRatingItem(
                agency=item.agency,
                rating=item.rating,
                outlook=item.outlook,
                grade=item.grade,
                quality=item.quality,
                rating_date=item.rating_date,
                is_withdrawn=item.is_withdrawn,
                source_url=item.source_url,
            )
            for item in dossier.ratings
        ],
        financials=[
            DossierFinancialYearItem(
                year=item.year,
                revenue=money_to_str(item.revenue),
                net_profit=money_to_str(item.net_profit),
                total_debt=money_to_str(item.total_debt),
                equity=money_to_str(item.equity),
                cash=money_to_str(item.cash),
                interest_expense=money_to_str(item.interest_expense),
            )
            for item in sorted(dossier.financials, key=lambda row: row.year, reverse=True)
        ],
        financial_ratios=financial_ratios_schema(dossier.ratios),
        issues=[
            DossierIssueItem(
                issue_id=issue.issue_id,
                ois_name=issue.ois_name,
                external_id=issue.external_id,
                title=issue.title,
                coupon_type=issue.coupon_type,
                coupon_rate=percent_to_str(issue.coupon_rate),
                floater_spread=percent_to_str(issue.floater_spread),
                placement_date=issue.placement_date,
                maturity_date=issue.maturity_date,
                issue_volume=money_to_str(issue.issue_volume),
                is_qualified_only=issue.is_qualified_only,
                has_collateral=issue.has_collateral,
                has_call_option=issue.has_call_option,
                has_put_option=issue.has_put_option,
                extraction_status=issue.extraction_status,
                promised_xirr_pct=percent_to_str(issue.promised_xirr_pct),
                legal_terms=[
                    DossierLegalTermItem(
                        code=term.code,
                        title=term.title,
                        detected=term.detected,
                        quote=term.quote,
                        page=term.page,
                    )
                    for term in issue.legal_terms
                ],
            )
            for issue in dossier.issues
        ],
        moex_bonds=[
            DossierMoexBondItem(
                secid=bond.secid,
                short_name=bond.short_name,
                ytm_percent=percent_to_str(bond.ytm_percent) or "0.0000",
                maturity_date=bond.maturity_date,
                liquidity_tier=bond.liquidity_tier,
                is_traded=bond.is_traded,
                turnover_rub=money_to_str(bond.turnover_rub),
                num_trades=bond.num_trades,
                spread_to_ofz_bps=bps_to_str(bond.spread_to_ofz_bps),
                updated_at=bond.updated_at,
            )
            for bond in dossier.moex_bonds
        ],
        moex_gspread_bps=bps_to_str(dossier.moex_gspread_bps),
        moex_bond_count=dossier.moex_bond_count,
        facts=[
            DossierFactItem(
                code=fact.code,
                severity=fact.severity.value,
                title=fact.title,
                detail=fact.detail,
                source=fact.source,
                params=dict(fact.params),
            )
            for fact in dossier.facts
        ],
        risk_level=dossier.risk_level,
        risk_score=dossier.risk_score,
        risk_factors=[risk_factor_item(factor) for factor in dossier.risk_factors],
        audit=None
        if audit is None
        else DossierAuditItem(
            risk_level=audit.risk_level,
            summary=audit.summary,
            red_flags=list(audit.red_flags),
            source=audit.source,
            model_name=audit.model_name,
            generated_at=audit.generated_at,
        ),
        notes=list(dossier.notes),
        generated_at=dossier.generated_at or utc_now(),
    )


def _upcoming_issuer(info: UpcomingIssuerInfo) -> UpcomingIssuerSchema:
    """Эмитент карточки радара → схема API (Decimal — строками)."""
    return UpcomingIssuerSchema(
        issuer_id=info.issuer_id,
        issuer_inn=info.issuer_inn,
        issuer_name=info.issuer_name,
        credit_rating=info.credit_rating,
        risk_level=info.risk_level,
        risk_score=info.risk_score,
        moex_bond_gspread_bps=bps_to_str(info.moex_bond_gspread_bps),
        has_cached_audit=info.has_cached_audit,
    )


def upcoming_item(item: UpcomingItemData) -> UpcomingItem:
    """Карточка радара (выпуск ОИС или ранний анонс) → схема API."""
    return UpcomingItem(
        stage=item.stage,
        source_kind=item.source_kind,
        source_name=item.source_name,
        source_url=item.source_url,
        title=item.title,
        issuer=_upcoming_issuer(item.issuer),
        ois_slug=item.ois_slug,
        ois_name=item.ois_name,
        issue_id=item.issue_id,
        announcement_id=item.announcement_id,
        external_id=item.external_id,
        coupon_type=item.coupon_kind,
        rate_text=item.rate_text,
        expected_rate_pct=percent_to_str(item.expected_rate_pct),
        coupon_rate=percent_to_str(item.coupon_rate),
        volume_rub=money_to_str(item.volume_rub),
        qualified_only=item.qualified_only,
        book_start_at=item.book_start_at,
        book_end_at=item.book_end_at,
        maturity_date=item.maturity_date,
        term_days=item.term_days,
        published_at=item.published_at,
        match_confidence=None
        if item.match_confidence is None
        else decimal_to_str(item.match_confidence, Decimal("0.001")),
        days_left=item.days_left,
        hours_left=item.hours_left,
        announcement_links=[
            UpcomingAnnouncementLink(
                source_kind=link.source_kind,
                source_name=link.source_name,
                source_url=link.source_url,
                published_at=link.published_at,
                stage=link.stage,
            )
            for link in item.announcement_links
        ],
    )


def upcoming_response(feed: UpcomingFeed, *, limit: int, offset: int) -> UpcomingResponse:
    """Лента радара целиком: карточки, счётчики и статус источников."""
    return UpcomingResponse(
        items=[upcoming_item(item) for item in feed.items],
        counts=UpcomingCountsSchema(
            total=feed.counts.total,
            open_book=feed.counts.open_book,
            scheduled=feed.counts.scheduled,
            early_announcement=feed.counts.early_announcement,
        ),
        sources_status=[
            UpcomingSourceStatusSchema(
                source_kind=status.source_kind,
                source_name=status.source_name,
                status=status.status,
                last_run_at=status.last_run_at,
                records_processed=status.records_processed,
                error_message=status.error_message,
            )
            for status in feed.sources_status
        ],
        limit=limit,
        offset=offset,
        generated_at=feed.generated_at,
    )
