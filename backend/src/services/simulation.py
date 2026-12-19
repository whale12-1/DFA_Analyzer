"""Сервис симуляции Монте-Карло для конкретного выпуска ЦФА.

Сервис — «сборщик входа», а не вычислитель: он читает нормализованные данные
(`dfa_issues`, `issue_metrics`, `issuers`, `issuer_ratings`, `issuer_financials`,
`legal_terms`, `cbr_key_rates`), проверяет достаточность данных и передаёт их в
чистый домен :func:`domain.monte_carlo.run_monte_carlo`. Финансовой математики
здесь нет — она живёт в домене.

Если данных для честной симуляции не хватает (выпуск не разобран, нет даты
погашения, он уже погашен, нет материализованного XIRR, нет ключевой ставки),
сервис **не выдумывает** значения, а бросает :class:`SimulationUnavailableError` с
машинным кодом причины — API превращает её в HTTP 422.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, raiseload, selectinload

from core.time import moscow_today
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.metrics import IssueMetrics
from db.models.rates import CbrKeyRate
from domain.monte_carlo import (
    DEFAULT_SIMULATIONS,
    SimulationInput,
    SimulationResult,
    run_monte_carlo,
)
from domain.ratings import IssuerRatingSnapshot, active_ratings
from domain.ratios import compute_financial_ratios
from domain.types import CouponType, ExtractionStatus
from services.risks import financial_year, rating_snapshot

__all__ = ["IssueSimulation", "SimulationUnavailableError", "simulate_issue"]

#: Номинал по умолчанию: результат симуляции относительный, номинал — только база.
DEFAULT_NOMINAL: Final = Decimal("1000")
#: Дней в году для перевода горизонта в годы.
DAYS_IN_YEAR: Final = 365.0
#: Код оговорки PDF «залог/поручительство».
COLLATERAL_CLAUSE: Final = "collateral_or_guarantee"
#: Код оговорки PDF «call-опцион».
CALL_CLAUSE: Final = "call_option"


class SimulationUnavailableError(ValueError):
    """Симуляция невозможна: данных выпуска недостаточно (HTTP 422).

    ``code`` — машинный код причины для клиента, ``message`` — человекочитаемое
    пояснение: что именно отсутствует и что нужно сделать (например, разобрать
    PDF «Решение о выпуске»).
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class IssueSimulation:
    """Результат симуляции вместе с контекстом выпуска (для презентации)."""

    issue: DfaIssue
    result: SimulationResult
    key_rate_pct: Decimal
    rating_label: str | None
    rating_grade: int | None
    key_rate_shift_bps: int
    revenue_shock_pct: float
    has_collateral: bool
    has_call_option: bool


async def _fetch_issue(
    session: AsyncSession, issue_id: int
) -> tuple[DfaIssue, IssueMetrics | None] | None:
    """Загрузить выпуск, его метрики и эмитента с рейтингами и отчётностью."""
    statement = (
        select(DfaIssue, IssueMetrics)
        .outerjoin(IssueMetrics, IssueMetrics.issue_id == DfaIssue.id)
        .where(DfaIssue.id == issue_id)
        .options(
            joinedload(DfaIssue.issuer).options(
                selectinload(Issuer.ratings),
                selectinload(Issuer.financials),
                raiseload(Issuer.issues),
                raiseload(Issuer.moex_bonds),
            ),
        )
        # Симуляция всегда отражает БД, даже если объект уже в identity map сессии.
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(statement)).unique().first()
    if row is None:
        return None
    issue, metrics = row
    return issue, metrics


async def _current_key_rate(session: AsyncSession) -> CbrKeyRate | None:
    """Последняя действующая ключевая ставка ЦБ РФ (не позднее сегодняшней даты)."""
    return await session.scalar(
        select(CbrKeyRate)
        .where(CbrKeyRate.effective_date <= moscow_today())
        .order_by(CbrKeyRate.effective_date.desc())
        .limit(1)
    )


def _clause_detected(issue: DfaIssue, code: str) -> bool | None:
    """Признак юридической оговорки из JSONB `legal_terms` (``None`` — не указана)."""
    for raw in issue.legal_terms or []:
        if not isinstance(raw, dict) or raw.get("code") != code:
            continue
        detected = raw.get("detected")
        return detected if isinstance(detected, bool) else None
    return None


def _has_collateral(issue: DfaIssue) -> bool:
    """Обеспечение есть: флаг нормализатора или подтверждённая оговорка PDF."""
    return issue.has_collateral is True or _clause_detected(issue, COLLATERAL_CLAUSE) is True


def _has_call_option(issue: DfaIssue) -> bool:
    """Call-опцион есть: флаг нормализатора или подтверждённая оговорка PDF."""
    return issue.has_call_option or _clause_detected(issue, CALL_CLAUSE) is True


def _conservative_rating(issue: DfaIssue) -> tuple[IssuerRatingSnapshot | None, bool]:
    """Консервативный действующий рейтинг эмитента и признак негативного прогноза.

    Берётся худший из действующих рейтингов (агентства могут расходиться на
    ступень), а негативный прогноз — по любому действующему рейтингу: так же
    оценивает риск «светофор» (:func:`domain.scoring.score_issuer`).
    """
    if issue.issuer is None:
        return None, False
    snapshots = tuple(rating_snapshot(item) for item in issue.issuer.ratings)
    active = active_ratings(snapshots)
    if not active:
        return None, False
    conservative = max(active, key=lambda item: item.grade if item.grade is not None else -1)
    return conservative, any(item.has_negative_outlook for item in active)


async def simulate_issue(
    session: AsyncSession,
    issue_id: int,
    *,
    key_rate_shift_bps: int = 0,
    revenue_shock_pct: float = 0.0,
    n_simulations: int = DEFAULT_SIMULATIONS,
) -> IssueSimulation | None:
    """Смоделировать риск-скорректированную доходность выпуска.

    ``None`` — выпуск не найден (API отвечает 404). Недостаточные данные —
    :class:`SimulationUnavailableError` (API отвечает 422 с машинным кодом причины).
    """
    loaded = await _fetch_issue(session, issue_id)
    if loaded is None:
        return None
    issue, metrics = loaded

    if issue.extraction_status is not ExtractionStatus.COMPLETE:
        raise SimulationUnavailableError(
            "extraction_incomplete",
            (
                "Выпуск не разобран: параметров недостаточно для симуляции "
                f"(extraction_status = {issue.extraction_status})"
            ),
        )
    if issue.maturity_date is None:
        raise SimulationUnavailableError(
            "maturity_date_missing",
            "У выпуска нет даты погашения — горизонт симуляции не определить",
        )

    days_to_maturity = (issue.maturity_date - moscow_today()).days
    if days_to_maturity <= 0:
        raise SimulationUnavailableError(
            "issue_matured",
            f"Выпуск уже погашен ({issue.maturity_date:%d.%m.%Y}) — симулировать нечего",
        )
    if metrics is None or metrics.gross_xirr is None:
        raise SimulationUnavailableError(
            "promised_yield_missing",
            (
                "У выпуска нет материализованной доходности: параметры ещё не "
                "рассчитаны или требуют проверки данных"
            ),
        )
    if metrics.gross_xirr < Decimal("0"):
        raise SimulationUnavailableError(
            "invalid_promised_yield",
            (
                f"Отрицательная расчётная доходность ({metrics.gross_xirr:.2f}%) — "
                "требуется проверка номинала, цены размещения и графика выплат"
            ),
        )
    if issue.nominal is not None and issue.nominal <= Decimal("0"):
        raise SimulationUnavailableError(
            "invalid_nominal",
            "Некорректный номинал выпуска (<= 0 ₽) — симуляция недоступна",
        )

    key_rate = await _current_key_rate(session)
    key_rate_pct: Decimal | None = None if key_rate is None else key_rate.rate
    if key_rate_pct is None:
        # Реальные сохранённые допущения (а не выдуманное значение).
        key_rate_pct = issue.assumed_key_rate or metrics.cbr_key_rate_used
    if key_rate_pct is None:
        raise SimulationUnavailableError(
            "key_rate_unavailable",
            ("В БД нет ключевой ставки ЦБ РФ и допущения по ставке: выполните dev.ps1 sync-market"),
        )

    conservative, negative_outlook = _conservative_rating(issue)
    issuer_financials = issue.issuer.financials if issue.issuer is not None else ()
    ratios = compute_financial_ratios(tuple(financial_year(item) for item in issuer_financials))
    has_collateral = _has_collateral(issue)
    has_call_option = _has_call_option(issue)
    coupon_type = issue.coupon_type or CouponType.FIXED

    try:
        result = run_monte_carlo(
            SimulationInput(
                promised_xirr_pct=metrics.gross_xirr,
                nominal=issue.nominal or DEFAULT_NOMINAL,
                maturity_years=days_to_maturity / DAYS_IN_YEAR,
                coupon_type=coupon_type,
                floater_spread_pct=(
                    issue.floater_spread if coupon_type is CouponType.FLOATER else None
                ),
                key_rate_pct=key_rate_pct,
                rating_grade=None if conservative is None else conservative.grade,
                rating_label=None if conservative is None else conservative.rating,
                has_negative_outlook=negative_outlook,
                debt_to_equity=ratios.debt_to_equity,
                debt_to_revenue=ratios.debt_to_revenue,
                cash_to_short_term_debt=ratios.cash_to_short_term_debt,
                net_margin=ratios.net_margin,
                negative_equity=ratios.negative_equity,
                revenue_yoy_pct=ratios.revenue_yoy_percent,
                market_gspread_bps=(
                    issue.issuer.moex_bond_gspread_bps if issue.issuer is not None else None
                ),
                has_collateral=has_collateral,
                has_call_option=has_call_option,
                key_rate_shift_bps=key_rate_shift_bps,
                revenue_shock_pct=revenue_shock_pct,
                n_simulations=n_simulations,
            )
        )
    except ValueError as exc:
        raise SimulationUnavailableError(
            "invalid_simulation_input",
            f"Параметры выпуска некорректны для симуляции: {exc}",
        ) from exc

    return IssueSimulation(
        issue=issue,
        result=result,
        key_rate_pct=key_rate_pct,
        rating_label=None if conservative is None else conservative.rating,
        rating_grade=None if conservative is None else conservative.grade,
        key_rate_shift_bps=key_rate_shift_bps,
        revenue_shock_pct=revenue_shock_pct,
        has_collateral=has_collateral,
        has_call_option=has_call_option,
    )
