"""Идемпотентный seed демонстрационных данных.

Запуск: `uv run python -m scripts.seed` (или `./scripts/dev.ps1 seed`).

Идемпотентность обеспечивается естественными ключами:

* эмитент — `issuers.inn`;
* финансы — (`issuer_inn`, `year`);
* выпуск — (`ois_name`, `external_id`);
* выплата — (`issue_id`, `payment_date`, `flow_type`);
* облигация — `moex_bonds.secid`;
* сырой документ — (`source`, `external_id`, `sha256`).

Повторный запуск не создаёт дубликатов: существующие записи обновляются,
лишние выплаты удаляются, файлы в хранилище адресуются по sha256.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from datetime import date

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.logging import configure_logging
from core.storage import FileStorage, dump_payload, get_file_storage, make_storage_key
from core.time import moscow_today, now_utc
from db.models import (
    CashFlowRecord,
    CbrKeyRate,
    DfaIssue,
    Issuer,
    IssuerFinancial,
    MoexBond,
    OfzYieldCurve,
    RawDocument,
)
from db.session import create_engine, create_session_factory, session_scope
from domain.cashflow import CashFlow
from domain.inn import validate_inn
from domain.schedule import build_coupon_schedule, build_discount_schedule, floater_rate_percent
from domain.scoring import IssuerRiskInput, assess_issuer_risk
from domain.types import CouponType, FlowType, RiskLevel
from scripts.seed_data import (
    FALLBACK_KEY_RATES,
    FALLBACK_OFZ_CURVE,
    ISSUERS,
    ISSUES,
    MOEX_BONDS,
    RAW_DOCUMENTS,
    IssuerSeed,
    IssueSeed,
    RawDocumentSeed,
)
from services.metrics import recompute_metrics

logger = structlog.get_logger(__name__)

CashFlowKey = tuple[date, FlowType]


@dataclass
class SeedReport:
    """Счётчики операций сидирования (для отчёта в консоли)."""

    issuers_created: int = 0
    issuers_updated: int = 0
    financials_upserted: int = 0
    issues_created: int = 0
    issues_updated: int = 0
    cashflows_upserted: int = 0
    cashflows_deleted: int = 0
    moex_bonds_upserted: int = 0
    raw_documents_created: int = 0
    raw_documents_skipped: int = 0
    key_rates_inserted: int = 0
    ofz_points_inserted: int = 0
    metrics_written: int = 0

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт."""
        return [
            f"эмитенты: создано {self.issuers_created}, обновлено {self.issuers_updated}",
            f"финансовые годы: {self.financials_upserted}",
            f"выпуски ЦФА: создано {self.issues_created}, обновлено {self.issues_updated}",
            (
                f"выплаты: записано {self.cashflows_upserted}, "
                f"удалено устаревших {self.cashflows_deleted}"
            ),
            f"облигации Мосбиржи: {self.moex_bonds_upserted}",
            (
                f"сырые документы: новых {self.raw_documents_created}, "
                f"уже было {self.raw_documents_skipped}"
            ),
            (
                "рыночный fallback: ключевых ставок "
                f"{self.key_rates_inserted}, точек кривой ОФЗ {self.ofz_points_inserted}"
            ),
            f"материализованные метрики: {self.metrics_written}",
        ]


def build_issue_cashflows(seed: IssueSeed) -> tuple[CashFlow, ...]:
    """Построить график выплат по параметрам выпуска (через домен)."""
    if seed.coupon_type is CouponType.DISCOUNT:
        return build_discount_schedule(
            nominal=seed.nominal,
            placement_date=seed.placement_date,
            maturity_date=seed.maturity_date,
        )

    if seed.coupon_type is CouponType.FLOATER:
        if seed.floater_spread is None or seed.assumed_key_rate is None:
            msg = f"Для флоатера {seed.external_id} нужны floater_spread и assumed_key_rate"
            raise ValueError(msg)
        annual_rate = floater_rate_percent(
            key_rate_percent=seed.assumed_key_rate,
            spread_percent=seed.floater_spread,
        )
    else:
        if seed.coupon_rate is None:
            msg = f"Для выпуска {seed.external_id} нужен coupon_rate"
            raise ValueError(msg)
        annual_rate = seed.coupon_rate

    # Выпуск с call-опционом моделируется как досрочное погашение в call_date.
    effective_maturity = seed.call_date or seed.maturity_date
    return build_coupon_schedule(
        nominal=seed.nominal,
        annual_rate_percent=annual_rate,
        placement_date=seed.placement_date,
        maturity_date=effective_maturity,
        payments_per_year=seed.payments_per_year,
    )


def _risk_payload(seed: IssuerSeed) -> tuple[RiskLevel, list[dict[str, object]]]:
    """Посчитать риск эмитента доменом и подготовить JSONB-представление причин."""
    latest = seed.latest_financials
    assessment = assess_issuer_risk(
        IssuerRiskInput(
            inn=seed.inn,
            name=seed.short_name,
            credit_rating=seed.credit_rating,
            revenue=latest.revenue,
            net_profit=latest.net_profit,
            total_debt=latest.total_debt,
            equity=latest.equity,
            active_lawsuits_sum=latest.active_lawsuits_sum,
        )
    )
    payload: list[dict[str, object]] = [
        {"text": reason.text, "points": reason.points} for reason in assessment.reasons
    ]
    return assessment.level, payload


async def _upsert_issuer(session: AsyncSession, seed: IssuerSeed, report: SeedReport) -> Issuer:
    risk_level, risk_reasons = _risk_payload(seed)
    issuer = await session.scalar(select(Issuer).where(Issuer.inn == seed.inn))
    if issuer is None:
        issuer = Issuer(
            inn=seed.inn,
            name=seed.name,
            short_name=seed.short_name,
            ogrn=seed.ogrn,
            credit_rating=seed.credit_rating,
            risk_level=risk_level,
            risk_reasons=risk_reasons,
            is_demo=True,
        )
        session.add(issuer)
        await session.flush()
        report.issuers_created += 1
        return issuer

    issuer.name = seed.name
    issuer.short_name = seed.short_name
    issuer.ogrn = seed.ogrn
    issuer.credit_rating = seed.credit_rating
    issuer.risk_level = risk_level
    issuer.risk_reasons = risk_reasons
    # Повторный seed всегда возвращает демо-эмитента в демо-контур.
    issuer.is_demo = True
    report.issuers_updated += 1
    return issuer


async def _upsert_financials(session: AsyncSession, seed: IssuerSeed, report: SeedReport) -> None:
    for financial in seed.financials:
        existing = await session.scalar(
            select(IssuerFinancial).where(
                IssuerFinancial.issuer_inn == seed.inn,
                IssuerFinancial.year == financial.year,
            )
        )
        if existing is None:
            session.add(
                IssuerFinancial(
                    issuer_inn=seed.inn,
                    year=financial.year,
                    revenue=financial.revenue,
                    net_profit=financial.net_profit,
                    total_debt=financial.total_debt,
                    equity=financial.equity,
                    active_lawsuits_sum=financial.active_lawsuits_sum,
                )
            )
        else:
            existing.revenue = financial.revenue
            existing.net_profit = financial.net_profit
            existing.total_debt = financial.total_debt
            existing.equity = financial.equity
            existing.active_lawsuits_sum = financial.active_lawsuits_sum
        report.financials_upserted += 1


async def _sync_cashflows(
    session: AsyncSession, issue: DfaIssue, flows: tuple[CashFlow, ...], report: SeedReport
) -> None:
    existing_rows = list(
        await session.scalars(select(CashFlowRecord).where(CashFlowRecord.issue_id == issue.id))
    )
    existing: dict[CashFlowKey, CashFlowRecord] = {
        (row.payment_date, row.flow_type): row for row in existing_rows
    }
    desired_keys: set[CashFlowKey] = set()
    for flow in flows:
        flow_key: CashFlowKey = (flow.payment_date, flow.flow_type)
        desired_keys.add(flow_key)
        row = existing.get(flow_key)
        if row is None:
            session.add(
                CashFlowRecord(
                    issue_id=issue.id,
                    payment_date=flow.payment_date,
                    amount=flow.amount,
                    flow_type=flow.flow_type,
                )
            )
        elif row.amount != flow.amount:
            row.amount = flow.amount
        report.cashflows_upserted += 1

    for stale_key, stale_row in existing.items():
        if stale_key not in desired_keys:
            await session.delete(stale_row)
            report.cashflows_deleted += 1


async def _upsert_issue(
    session: AsyncSession,
    seed: IssueSeed,
    report: SeedReport,
    *,
    issuer_name: str | None,
) -> DfaIssue:
    issue = await session.scalar(
        select(DfaIssue).where(
            DfaIssue.ois_name == seed.ois_name,
            DfaIssue.external_id == seed.external_id,
        )
    )
    if issue is None:
        issue = DfaIssue(
            ois_name=seed.ois_name,
            external_id=seed.external_id,
            issuer_inn=seed.issuer_inn,
            issuer_name=issuer_name,
            title=seed.title,
            coupon_type=seed.coupon_type,
            nominal=seed.nominal,
            issue_volume=seed.issue_volume,
            placement_price_percent=seed.placement_price_percent,
            coupon_rate=seed.coupon_rate,
            floater_spread=seed.floater_spread,
            assumed_key_rate=seed.assumed_key_rate,
            placement_date=seed.placement_date,
            maturity_date=seed.maturity_date,
            is_qualified_only=seed.is_qualified_only,
            has_call_option=seed.has_call_option,
            has_put_option=seed.has_put_option,
            has_collateral=seed.has_collateral,
            legal_terms=list(seed.legal_terms) or None,
            extraction_notes=list(seed.extraction_notes) or None,
            validation_status=seed.validation_status,
            extraction_status=seed.extraction_status,
            is_demo=True,
        )
        session.add(issue)
        await session.flush()
        report.issues_created += 1
    else:
        issue.issuer_inn = seed.issuer_inn
        issue.issuer_name = issuer_name
        issue.title = seed.title
        issue.coupon_type = seed.coupon_type
        issue.nominal = seed.nominal
        issue.issue_volume = seed.issue_volume
        issue.placement_price_percent = seed.placement_price_percent
        issue.coupon_rate = seed.coupon_rate
        issue.floater_spread = seed.floater_spread
        issue.assumed_key_rate = seed.assumed_key_rate
        issue.placement_date = seed.placement_date
        issue.maturity_date = seed.maturity_date
        issue.is_qualified_only = seed.is_qualified_only
        issue.has_call_option = seed.has_call_option
        issue.has_put_option = seed.has_put_option
        issue.has_collateral = seed.has_collateral
        issue.legal_terms = list(seed.legal_terms) or None
        issue.extraction_notes = list(seed.extraction_notes) or None
        issue.validation_status = seed.validation_status
        issue.extraction_status = seed.extraction_status
        issue.is_demo = True
        await session.flush()
        report.issues_updated += 1

    flows = build_issue_cashflows(seed) if seed.build_cashflows else ()
    await _sync_cashflows(session, issue, flows, report)
    return issue


async def _upsert_moex_bonds(session: AsyncSession, report: SeedReport) -> None:
    for bond in MOEX_BONDS:
        existing = await session.scalar(select(MoexBond).where(MoexBond.secid == bond.secid))
        if existing is None:
            session.add(
                MoexBond(
                    secid=bond.secid,
                    issuer_inn=bond.issuer_inn,
                    short_name=bond.short_name,
                    ytm=bond.ytm,
                    maturity_date=bond.maturity_date,
                    liquidity_tier=bond.liquidity_tier,
                    is_traded=True,
                    turnover_rub=bond.turnover_rub,
                    num_trades=bond.num_trades,
                )
            )
        else:
            existing.issuer_inn = bond.issuer_inn
            existing.short_name = bond.short_name
            existing.ytm = bond.ytm
            existing.maturity_date = bond.maturity_date
            existing.liquidity_tier = bond.liquidity_tier
            existing.is_traded = True
            existing.turnover_rub = bond.turnover_rub
            existing.num_trades = bond.num_trades
        report.moex_bonds_upserted += 1


async def _ensure_market_fallback(session: AsyncSession, report: SeedReport) -> None:
    """Заполнить ключевую ставку и кривую ОФЗ, если таблицы пусты.

    Нужно, чтобы локальный запуск без интернета работал «из коробки»: метрики
    считаются от этих значений, а `./scripts/dev.ps1 sync-market` позже заменит
    их живыми данными ЦБ РФ и MOEX ISS.
    """
    fetched_at = now_utc()
    has_key_rates = await session.scalar(select(CbrKeyRate.effective_date).limit(1))
    if has_key_rates is None:
        for point in FALLBACK_KEY_RATES:
            session.add(
                CbrKeyRate(
                    effective_date=point.effective_date,
                    rate=point.rate,
                    fetched_at=fetched_at,
                )
            )
            report.key_rates_inserted += 1

    has_curve = await session.scalar(select(OfzYieldCurve.curve_date).limit(1))
    if has_curve is None:
        for curve_point in FALLBACK_OFZ_CURVE:
            session.add(
                OfzYieldCurve(
                    curve_date=curve_point.curve_date,
                    tenor_years=curve_point.tenor_years,
                    ytm=curve_point.ytm,
                    fetched_at=fetched_at,
                )
            )
            report.ofz_points_inserted += 1
    await session.flush()


async def _upsert_raw_document(
    session: AsyncSession, storage: FileStorage, seed: RawDocumentSeed, report: SeedReport
) -> None:
    payload_bytes = dump_payload(seed.payload)
    digest = hashlib.sha256(payload_bytes).hexdigest()
    key = make_storage_key(source=seed.source, external_id=seed.external_id, payload=payload_bytes)
    if not await storage.exists(key):
        await storage.save(key, payload_bytes)

    existing = await session.scalar(
        select(RawDocument).where(
            RawDocument.source == seed.source,
            RawDocument.external_id == seed.external_id,
            RawDocument.sha256 == digest,
        )
    )
    if existing is not None:
        report.raw_documents_skipped += 1
        return

    session.add(
        RawDocument(
            source=seed.source,
            external_id=seed.external_id,
            sha256=digest,
            storage_path=key,
            content_type=seed.content_type,
            raw_payload=seed.payload,
            fetched_at=seed.fetched_at,
        )
    )
    report.raw_documents_created += 1


async def seed_all(session: AsyncSession, storage: FileStorage) -> SeedReport:
    """Записать все демо-данные в рамках одной транзакции."""
    report = SeedReport()
    issuer_names = {issuer_seed.inn: issuer_seed.short_name for issuer_seed in ISSUERS}

    for issuer_seed in ISSUERS:
        validate_inn(issuer_seed.inn)
        await _upsert_issuer(session, issuer_seed, report)
        await _upsert_financials(session, issuer_seed, report)

    for issue_seed in ISSUES:
        validate_inn(issue_seed.issuer_inn)
        await _upsert_issue(
            session,
            issue_seed,
            report,
            issuer_name=issuer_names.get(issue_seed.issuer_inn),
        )

    await _upsert_moex_bonds(session, report)

    for document_seed in RAW_DOCUMENTS:
        await _upsert_raw_document(session, storage, document_seed, report)

    await _ensure_market_fallback(session, report)

    metrics_report = await recompute_metrics(session, as_of=moscow_today())
    report.metrics_written = metrics_report.metrics_written

    return report


async def run_seed() -> SeedReport:
    """Точка входа: открыть ресурсы, выполнить сидирование, закрыть ресурсы."""
    settings = get_settings()
    configure_logging(settings)
    engine = create_engine(settings)
    storage = get_file_storage(settings)
    try:
        async with session_scope(create_session_factory(engine)) as session:
            report = await seed_all(session, storage)
    finally:
        await engine.dispose()
    logger.info("seed_finished", issuers_created=report.issuers_created)
    return report


def main() -> None:
    """CLI: сидирование с печатью отчёта."""
    report = asyncio.run(run_seed())
    print("Seed DFA Analyzer завершён:")
    for line in report.as_lines():
        print(f"  - {line}")


if __name__ == "__main__":
    main()
