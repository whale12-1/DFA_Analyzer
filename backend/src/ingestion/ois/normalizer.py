"""Нормализатор Raw → `dfa_issues`/`cashflows` (детерминированный, без домыслов).

Правило этапа 2Б: **если в каталоге ОИС не хватает параметра для графика выплат
(номинал, ставка, календарь, даты), выпуск сохраняется со статусом
``needs_extraction`` и пустыми `cashflows`** — числа из PDF не выдумываются,
их извлечёт отдельный шаг (этап 2В). ИНН никогда не генерируется: если источник
его не сообщил, `issuer_inn` остаётся ``NULL``.

Модуль разделён на две части:

* :func:`normalize_raw_issue` — **чистая** функция: Raw DTO → нормализованные
  поля + график выплат (тестируется без БД);
* :func:`normalize_and_upsert` — идемпотентная запись в БД по естественным
  ключам (`issuers.inn`, (`ois_name`, `external_id`), (`issue_id`,
  `payment_date`, `flow_type`)).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.cashflow import CashFlowRecord
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from domain.cashflow import CashFlow, CashFlowError
from domain.inn import InvalidInnError, validate_inn
from domain.money import HUNDRED, ZERO
from domain.schedule import (
    ScheduleError,
    build_coupon_schedule_from_dates,
    build_discount_schedule,
    floater_rate_percent,
)
from domain.types import CouponType, ExtractionStatus, FlowType, ValidationStatus
from ingestion.ois.base import RawOisIssue

logger = structlog.get_logger(__name__)

#: Префикс полей, которых не хватило для расчёта графика (диагностика в логах).
MISSING_NOMINAL = "nominal"
MISSING_DATES = "dates"
MISSING_COUPON = "coupon"
MISSING_SCHEDULE = "payment_schedule"
MISSING_AMORTIZATION = "amortization"


@dataclass(frozen=True, slots=True)
class NormalizedIssue:
    """Результат нормализации одного выпуска (до записи в БД)."""

    raw: RawOisIssue
    extraction_status: ExtractionStatus
    coupon_type: CouponType | None
    nominal: Decimal | None
    issue_volume: Decimal | None
    placement_price_percent: Decimal
    coupon_rate: Decimal | None
    floater_spread: Decimal | None
    assumed_key_rate: Decimal | None
    placement_date: date | None
    maturity_date: date | None
    subscription_end_date: datetime | None
    is_qualified_only: bool
    has_call_option: bool
    cashflows: tuple[CashFlow, ...]
    missing_fields: tuple[str, ...] = ()

    @property
    def is_complete(self) -> bool:
        """Данных достаточно для расчёта доходности."""
        return self.extraction_status is ExtractionStatus.COMPLETE


@dataclass
class NormalizeReport:
    """Счётчики идемпотентной нормализации."""

    issues_created: int = 0
    issues_updated: int = 0
    issuers_created: int = 0
    cashflows_written: int = 0
    cashflows_deleted: int = 0
    complete: int = 0
    needs_extraction: int = 0
    documents_linked: int = 0

    @property
    def issues_total(self) -> int:
        """Сколько выпусков обработано всего."""
        return self.issues_created + self.issues_updated

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        return [
            (
                f"выпуски: новых {self.issues_created}, обновлено {self.issues_updated} "
                f"(complete {self.complete}, needs_extraction {self.needs_extraction})"
            ),
            f"эмитенты: новых {self.issuers_created}",
            f"выплаты: записано {self.cashflows_written}, удалено {self.cashflows_deleted}",
            f"PDF «Решений о выпуске» привязано: {self.documents_linked}",
        ]


def _resolve_coupon_type(raw: RawOisIssue) -> CouponType | None:
    """Определить тип купона по доступным полям (без догадок о размере выплат)."""
    if raw.coupon_type is not None:
        return raw.coupon_type
    if raw.coupon_rate is not None:
        return CouponType.FIXED
    if raw.floater_spread is not None:
        return CouponType.FLOATER
    if (
        raw.placement_price_percent is not None
        and ZERO < raw.placement_price_percent < HUNDRED
        and len(raw.payment_dates) <= 1
    ):
        return CouponType.DISCOUNT
    return None


def normalize_raw_issue(
    raw: RawOisIssue,
    *,
    assumed_key_rate_percent: Decimal,
) -> NormalizedIssue:
    """Собрать нормализованные поля и график выплат из сырого выпуска ОИС.

    Функция чистая: никакого I/O, только домен. Если параметров не хватает,
    возвращается ``extraction_status = needs_extraction`` и пустой график —
    вызывающий код сохранит выпуск, но не станет считать его доходность.
    """
    missing: list[str] = []
    coupon_type = _resolve_coupon_type(raw)

    nominal = raw.nominal
    if nominal is None or nominal <= ZERO:
        nominal = None
        missing.append(MISSING_NOMINAL)

    placement_date = raw.placement_date
    maturity_date = raw.maturity_date
    if placement_date is None or maturity_date is None or maturity_date <= placement_date:
        missing.append(MISSING_DATES)

    placement_price = raw.placement_price_percent
    if coupon_type is CouponType.FIXED or coupon_type is CouponType.FLOATER:
        # Разная цена размещения и погашения = амортизация/частичные выкупы:
        # распределить их по датам без PDF нельзя, поэтому не угадываем.
        if placement_price is not None and placement_price != HUNDRED:
            missing.append(MISSING_AMORTIZATION)
        if coupon_type is CouponType.FIXED and raw.coupon_rate is None:
            missing.append(MISSING_COUPON)
        if coupon_type is CouponType.FLOATER and raw.floater_spread is None:
            missing.append(MISSING_COUPON)
    elif coupon_type is CouponType.DISCOUNT:
        if placement_price is None or placement_price <= ZERO or placement_price > HUNDRED:
            missing.append(MISSING_COUPON)
    else:
        missing.append(MISSING_COUPON)

    annual_rate: Decimal | None = None
    assumed_key_rate: Decimal | None = None
    if coupon_type is CouponType.FIXED:
        annual_rate = raw.coupon_rate
    elif coupon_type is CouponType.FLOATER and raw.floater_spread is not None:
        assumed_key_rate = assumed_key_rate_percent
        annual_rate = floater_rate_percent(
            key_rate_percent=assumed_key_rate_percent,
            spread_percent=raw.floater_spread,
        )
    if coupon_type in (CouponType.FIXED, CouponType.FLOATER) and not raw.payment_dates:
        missing.append(MISSING_SCHEDULE)

    cashflows: tuple[CashFlow, ...] = ()
    status = ExtractionStatus.NEEDS_EXTRACTION
    if (
        not missing
        and coupon_type is not None
        and nominal is not None
        and placement_date is not None
        and maturity_date is not None
    ):
        try:
            if coupon_type is CouponType.DISCOUNT:
                cashflows = build_discount_schedule(
                    nominal=nominal,
                    placement_date=placement_date,
                    maturity_date=maturity_date,
                )
            else:
                cashflows = build_coupon_schedule_from_dates(
                    nominal=nominal,
                    annual_rate_percent=annual_rate if annual_rate is not None else ZERO,
                    acquisition_date=placement_date,
                    payment_dates=raw.payment_dates,
                )
            status = ExtractionStatus.COMPLETE
        except (ScheduleError, CashFlowError) as exc:
            logger.warning(
                "ois_normalize_schedule_failed",
                ois_name=raw.ois_name,
                external_id=raw.external_id,
                error=type(exc).__name__,
                detail=str(exc),
            )
            missing.append(MISSING_SCHEDULE)

    return NormalizedIssue(
        raw=raw,
        extraction_status=status,
        coupon_type=coupon_type,
        nominal=nominal,
        issue_volume=raw.issue_volume,
        # Цена размещения в схеме обязательна: без данных источника считаем
        # размещение по номиналу (метрики для needs_extraction всё равно не считаются).
        placement_price_percent=placement_price if placement_price is not None else HUNDRED,
        coupon_rate=raw.coupon_rate,
        floater_spread=raw.floater_spread,
        assumed_key_rate=assumed_key_rate,
        placement_date=placement_date,
        maturity_date=maturity_date,
        subscription_end_date=raw.subscription_end_date,
        is_qualified_only=raw.is_qualified_only,
        has_call_option=raw.has_call_option,
        cashflows=cashflows if status is ExtractionStatus.COMPLETE else (),
        missing_fields=tuple(dict.fromkeys(missing)),
    )


async def upsert_issuer(session: AsyncSession, *, inn: str, name: str) -> tuple[Issuer, bool]:
    """Идемпотентно создать эмитента по ИНН.

    :returns: ``(issuer, created)``.
    """
    issuer = await session.scalar(select(Issuer).where(Issuer.inn == inn))
    if issuer is not None:
        return issuer, False
    issuer = Issuer(inn=inn, name=name[:512], short_name=None, is_demo=False)
    session.add(issuer)
    await session.flush()
    return issuer, True


async def _sync_cashflows(
    session: AsyncSession,
    issue: DfaIssue,
    flows: Sequence[CashFlow],
    report: NormalizeReport,
) -> None:
    """Идемпотентно привести `cashflows` выпуска к рассчитанному графику."""
    existing_rows = list(
        await session.scalars(select(CashFlowRecord).where(CashFlowRecord.issue_id == issue.id))
    )
    existing: dict[tuple[date, FlowType], CashFlowRecord] = {
        (row.payment_date, row.flow_type): row for row in existing_rows
    }
    desired: set[tuple[date, FlowType]] = set()
    for flow in flows:
        key = (flow.payment_date, flow.flow_type)
        desired.add(key)
        row = existing.get(key)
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
        report.cashflows_written += 1

    for key, stale in existing.items():
        if key not in desired:
            await session.delete(stale)
            report.cashflows_deleted += 1


def _validation_status(item: NormalizedIssue) -> ValidationStatus:
    """Статус валидации: полные данные — `validated`, остальное — `requires_review`."""
    return ValidationStatus.VALIDATED if item.is_complete else ValidationStatus.REQUIRES_REVIEW


async def normalize_and_upsert(
    session: AsyncSession,
    *,
    ois_name: str,
    normalized: Sequence[NormalizedIssue],
    document_ids: Mapping[str, int],
) -> NormalizeReport:
    """Идемпотентно записать нормализованные выпуски в аналитические таблицы.

    :param document_ids: `external_id` выпуска → id строки `raw_documents` с PDF.
    """
    report = NormalizeReport()

    for item in normalized:
        raw = item.raw
        issuer_inn: str | None = None
        if raw.issuer_inn:
            try:
                issuer_inn = validate_inn(raw.issuer_inn)
            except InvalidInnError as exc:
                logger.warning(
                    "ois_invalid_issuer_inn",
                    ois_name=ois_name,
                    external_id=raw.external_id,
                    inn=raw.issuer_inn,
                    detail=str(exc),
                )
        if issuer_inn is not None and raw.issuer_name:
            _, created = await upsert_issuer(session, inn=issuer_inn, name=raw.issuer_name)
            report.issuers_created += int(created)

        issue = await session.scalar(
            select(DfaIssue).where(
                DfaIssue.ois_name == ois_name,
                DfaIssue.external_id == raw.external_id,
            )
        )
        document_id = document_ids.get(raw.external_id)
        status = _validation_status(item)
        if issue is None:
            issue = DfaIssue(
                ois_name=ois_name,
                external_id=raw.external_id,
                issuer_inn=issuer_inn,
                issuer_name=raw.issuer_name,
                title=raw.title,
                coupon_type=item.coupon_type,
                nominal=item.nominal,
                issue_volume=item.issue_volume,
                placement_price_percent=item.placement_price_percent,
                coupon_rate=item.coupon_rate,
                floater_spread=item.floater_spread,
                assumed_key_rate=item.assumed_key_rate,
                placement_date=item.placement_date,
                maturity_date=item.maturity_date,
                subscription_end_date=item.subscription_end_date,
                is_qualified_only=item.is_qualified_only,
                has_call_option=item.has_call_option,
                validation_status=status,
                extraction_status=item.extraction_status,
                status=raw.status,
                source_url=raw.source_url,
                document_raw_id=document_id,
                is_demo=False,
            )
            session.add(issue)
            await session.flush()
            report.issues_created += 1
        else:
            issue.issuer_inn = issuer_inn
            issue.issuer_name = raw.issuer_name
            issue.title = raw.title
            issue.coupon_type = item.coupon_type
            issue.nominal = item.nominal
            issue.issue_volume = item.issue_volume
            issue.placement_price_percent = item.placement_price_percent
            issue.coupon_rate = item.coupon_rate
            issue.floater_spread = item.floater_spread
            issue.assumed_key_rate = item.assumed_key_rate
            issue.placement_date = item.placement_date
            issue.maturity_date = item.maturity_date
            issue.subscription_end_date = item.subscription_end_date or issue.subscription_end_date
            issue.is_qualified_only = item.is_qualified_only
            issue.has_call_option = item.has_call_option
            issue.validation_status = status
            issue.extraction_status = item.extraction_status
            issue.status = raw.status or issue.status
            issue.source_url = raw.source_url
            issue.is_demo = False
            if document_id is not None:
                issue.document_raw_id = document_id
                issue.document_unavailable_reason = None
            await session.flush()
            report.issues_updated += 1

        await _sync_cashflows(session, issue, item.cashflows, report)
        if item.is_complete:
            report.complete += 1
        else:
            report.needs_extraction += 1
        if document_id is not None:
            report.documents_linked += 1

    await session.flush()
    return report
