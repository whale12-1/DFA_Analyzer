"""Сервис аналитических отчётов по выпускам ЦФА: факты → Ollama → кэш PostgreSQL.

Сценарий (шаг 3В-3):

1. :func:`build_issue_facts` собирает :class:`domain.analyst.AnalystFacts`
   из `dfa_issues`, `issue_metrics`, эмитента (`issuer_ratings`,
   `issuer_financials`), юридических оговорок PDF и базовой симуляции
   Монте-Карло (`services.simulation`). Финансовой математики здесь нет:
   сервис только читает БД и вызывает домен;
2. :func:`read_issue_report` — **быстрое чтение кэша** для карточки выпуска:
   последний `ollama`-отчёт из `issue_reports` без обращения к модели
   (``report=None`` — отчёта ещё нет, ``is_stale=True`` — факты изменились
   с момента генерации);
3. :func:`generate_issue_report` — явная генерация: совпадение
   `(issue_id, input_hash, prompt_version)` в `issue_reports` отдаёт кэш,
   иначе сообщения :func:`domain.analyst.build_ollama_messages` уходят в
   Ollama (`POST /api/chat`, `format="json"`), ответ строго валидируется
   (:func:`domain.analyst.parse_llm_report`) и сохраняется upsert-ом
   (`ON CONFLICT ... DO UPDATE`), поэтому ``force=True`` реально обновляет
   сохранённый отчёт;
4. **в `issue_reports` попадают только успешные ответы Ollama.** Любая
   проблема LLM (нет соединения, таймаут, битый JSON) или ``use_llm=False``
   возвращает детерминированный
   :func:`domain.analyst.build_fallback_report` с ``source="fallback"``,
   ``cached=False`` и заполненным ``fallback_reason`` — но **не пишется** в
   кэш, поэтому следующий запрос снова попробует модель.

HTTP-специфика (404/422) живёт в роутере: сервис возвращает ``None`` для
несуществующего выпуска и не импортирует FastAPI.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, raiseload, selectinload

from core.config import Settings
from core.storage import FileStorage
from core.time import now_utc
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.metrics import IssueMetrics
from db.models.report import IssueReport
from domain.analyst import (
    PROMPT_VERSION,
    AnalystAuditSummary,
    AnalystCompanyProfile,
    AnalystDossierFact,
    AnalystFacts,
    AnalystFinancials,
    AnalystFinancialYear,
    AnalystIssueBrief,
    AnalystIssuesAggregate,
    AnalystIssueShare,
    AnalystLegalTerms,
    AnalystMoexBond,
    AnalystRating,
    AnalystReportContent,
    AnalystReportError,
    AnalystSimulation,
    build_fallback_report,
    build_ollama_messages,
    compute_facts_hash,
    parse_llm_report,
    report_content_from_payload,
    select_issue_briefs,
)
from domain.dossier import IssuerDossier
from domain.ratings import active_ratings, worst_active_rating
from domain.ratios import compute_financial_ratios
from domain.types import RiskLevel, RiskSeverity
from services.dossier import CompanyProfileClient, build_issuer_dossier
from services.risks import financial_year, rating_snapshot
from services.simulation import SimulationUnavailableError, simulate_issue

logger = structlog.get_logger(__name__)

__all__ = [
    "FALLBACK_MODEL_NAME",
    "FALLBACK_SOURCE",
    "OLLAMA_SOURCE",
    "IssueReportResult",
    "IssueReportView",
    "OllamaClient",
    "OllamaUnavailableError",
    "build_issue_facts",
    "generate_issue_report",
    "read_issue_report",
]

#: Имя детерминированного генератора в `issue_reports.model_name`.
FALLBACK_MODEL_NAME: Final = "deterministic-rules-v1"
#: Источник отчёта: успешный ответ Ollama — единственное, что кэшируется.
OLLAMA_SOURCE: Final = "ollama"
#: Источник отчёта: детерминированные правила (в `issue_reports` не пишется).
FALLBACK_SOURCE: Final = "fallback"
#: Причина fallback-отчёта, когда LLM отключена вызывающей стороной.
LLM_DISABLED_REASON: Final = "Генерация через Ollama отключена (use_llm=false)"
#: Проблемы соединения/ответа Ollama — повод перейти на fallback-отчёт.
OLLAMA_ERRORS: Final = (httpx.HTTPError, ValueError)
#: Маркеры embedding-моделей: их нельзя использовать для chat-генерации.
EMBEDDING_MARKERS: Final = ("embed", "nomic-embed", "bge")


class OllamaUnavailableError(RuntimeError):
    """Ollama недоступна, не ответила или вернула пустой/битый ответ."""


@dataclass(frozen=True, slots=True)
class IssueReportResult:
    """Отчёт по выпуску вместе с метаданными генерации и кэша."""

    issue_id: int
    ois_name: str
    external_id: str
    title: str
    issuer_name: str
    issuer_inn: str | None
    content: AnalystReportContent
    source: str
    model_name: str
    input_hash: str
    prompt_version: str
    generation_ms: int
    created_at: datetime
    cached: bool
    #: Сохранённый отчёт описывает устаревшие факты (только чтение кэша).
    is_stale: bool = False
    #: Почему отдан детерминированный отчёт (`source="fallback"`), иначе `None`.
    fallback_reason: str | None = None


@dataclass(frozen=True, slots=True)
class IssueReportView:
    """Ответ «отчёт по выпуску»: состояние кэша и сам отчёт (``None`` — нет).

    ``input_hash`` — хэш фактов **на момент запроса**: по нему видно, что
    сохранённый отчёт (``report.input_hash``) устарел (``is_stale=True``).
    """

    issue_id: int
    ois_name: str
    external_id: str
    title: str
    issuer_name: str
    issuer_inn: str | None
    input_hash: str
    prompt_version: str
    report: IssueReportResult | None
    is_stale: bool


def _is_embedding_model(name: str) -> bool:
    """Модель предназначена для эмбеддингов, а не для chat-генерации."""
    lowered = name.casefold()
    return any(marker in lowered for marker in EMBEDDING_MARKERS)


def _model_names(payload: object) -> list[str]:
    """Имена моделей из ответа `GET /api/tags` (мусор в ответе игнорируется)."""
    if not isinstance(payload, dict):
        return []
    raw_models = payload.get("models")
    if not isinstance(raw_models, list):
        return []
    names: list[str] = []
    for item in raw_models:
        if isinstance(item, dict):
            name = item.get("name") or item.get("model")
            if isinstance(name, str) and name.strip():
                names.append(name.strip())
    return names


class OllamaClient:
    """Минимальный клиент Ollama: выбор модели и chat-генерация JSON."""

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = settings.ollama_base_url.rstrip("/")
        self._configured_model = settings.ollama_model.strip()
        self._timeout = settings.ollama_timeout_sec
        self._num_ctx = settings.ollama_num_ctx
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        """HTTP-клиент с таймаутом из настроек (и подменяемым транспортом в тестах)."""
        return httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout,
            transport=self._transport,
        )

    async def resolve_model(self) -> str:
        """Выбрать модель: настроенная или первая подходящая chat-модель.

        Автоопределение: пропускаем embedding-модели (`embed`, `nomic-embed`,
        `bge`), затем — `coder`-модели, если есть альтернатива; если остались
        только coder-модели, берём первую не-embedding (они тоже chat-модели).
        """
        if self._configured_model:
            return self._configured_model
        try:
            async with self._client() as client:
                response = await client.get("/api/tags")
                response.raise_for_status()
                payload: object = response.json()
        except OLLAMA_ERRORS as exc:
            raise OllamaUnavailableError(f"Ollama /api/tags недоступен: {exc}") from exc
        names = _model_names(payload)
        non_embedding = [name for name in names if not _is_embedding_model(name)]
        preferred = [name for name in non_embedding if "coder" not in name.casefold()]
        candidates = preferred or non_embedding
        if not candidates:
            raise OllamaUnavailableError(
                "В Ollama нет chat-моделей: выполните `ollama pull qwen2.5:3b` "
                f"(найдено: {', '.join(names) or 'ничего'})"
            )
        model = candidates[0]
        logger.info("ollama_model_autodetected", model=model, available=names)
        return model

    async def chat(self, messages: Sequence[dict[str, str]]) -> tuple[str, str]:
        """Отправить чат-запрос и вернуть ``(текст ответа, имя модели)``."""
        model = await self.resolve_model()
        body: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.2, "num_ctx": self._num_ctx},
        }
        try:
            async with self._client() as client:
                response = await client.post("/api/chat", json=body)
                response.raise_for_status()
                payload: object = response.json()
        except OLLAMA_ERRORS as exc:
            raise OllamaUnavailableError(f"Ollama /api/chat недоступен: {exc}") from exc
        message = payload.get("message") if isinstance(payload, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise OllamaUnavailableError("Ollama вернула пустой ответ")
        return content, model


#: Коды оговорок PDF, которые выносятся в отдельные поля фактов.
COLLATERAL_CLAUSE: Final = "collateral_or_guarantee"
CALL_CLAUSE: Final = "call_option"
PUT_CLAUSE: Final = "put_option"
#: Сколько рисков/оговорок максимум попадает в факты (компактный промпт).
MAX_FACT_REASONS: Final = 5


async def _load_issue(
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
        .execution_options(populate_existing=True)
    )
    row = (await session.execute(statement)).unique().first()
    if row is None:
        return None
    issue, metrics = row
    return issue, metrics


def _clause_detected(issue: DfaIssue, code: str) -> bool | None:
    """Признак юридической оговорки из JSONB `legal_terms` (``None`` — не указана)."""
    raw_items: list[object] = list(issue.legal_terms or [])
    for raw in raw_items:
        if not isinstance(raw, dict) or raw.get("code") != code:
            continue
        detected = raw.get("detected")
        return detected if isinstance(detected, bool) else None
    return None


def _rating_facts(issue: DfaIssue) -> AnalystRating | None:
    """Консервативный действующий рейтинг эмитента (худший из активных)."""
    if issue.issuer is None:
        return None
    snapshots = tuple(rating_snapshot(item) for item in issue.issuer.ratings)
    conservative = worst_active_rating(active_ratings(snapshots))
    if conservative is None:
        return None
    return AnalystRating(
        agency=conservative.agency,
        code=conservative.rating,
        outlook=conservative.outlook,
        grade=conservative.grade,
        has_negative_outlook=conservative.has_negative_outlook,
        rating_date=conservative.rating_date,
    )


def _financial_facts(issuer: Issuer | None) -> AnalystFinancials | None:
    """Мультипликаторы ГИР БО по последнему непустому году (``None`` — данных нет)."""
    if issuer is None or not issuer.financials:
        return None
    ratios = compute_financial_ratios(tuple(financial_year(item) for item in issuer.financials))
    latest = ratios.latest
    if latest is None:
        return None
    return AnalystFinancials(
        year=latest.year,
        revenue_rub=latest.revenue,
        net_margin=ratios.net_margin,
        debt_to_revenue=ratios.debt_to_revenue,
        debt_to_equity=ratios.debt_to_equity,
        cash_to_short_term_debt=ratios.cash_to_short_term_debt,
        negative_equity=ratios.negative_equity,
        revenue_yoy_percent=ratios.revenue_yoy_percent,
        interest_coverage=ratios.interest_coverage,
        short_term_debt_share=ratios.short_term_debt_share,
        receivables_to_revenue=ratios.receivables_to_revenue,
        receivables_yoy_percent=ratios.receivables_yoy_percent,
    )


def _company_profile_facts(dossier: IssuerDossier) -> AnalystCompanyProfile:
    """Справка/история компании из досье (с honest-статусом источника)."""
    profile = dossier.company_profile
    return AnalystCompanyProfile(
        summary=profile.summary,
        history=profile.history,
        source=profile.source,
        source_url=profile.source_url,
        status=profile.status,
        reason=profile.reason,
    )


def _ratings_all(dossier: IssuerDossier) -> tuple[AnalystRating, ...]:
    """Все рейтинги досье (действующие и отозванные) — история качества."""
    return tuple(
        AnalystRating(
            agency=item.agency,
            code=item.rating,
            outlook=item.outlook,
            grade=item.grade,
            has_negative_outlook=item.has_negative_outlook,
            rating_date=item.rating_date,
            is_withdrawn=item.is_withdrawn,
            quality=None if item.quality is None else item.quality.value,
        )
        for item in dossier.ratings
    )


def _financial_years(issuer: Issuer | None) -> tuple[AnalystFinancialYear, ...]:
    """Финансовая отчётность по годам (новые первыми, не более 5 лет)."""
    if issuer is None:
        return ()
    ordered = sorted(issuer.financials, key=lambda item: item.year, reverse=True)[:5]
    return tuple(
        AnalystFinancialYear(
            year=item.year,
            revenue_rub=item.revenue,
            net_profit_rub=item.net_profit,
            total_debt_rub=item.total_debt,
            equity_rub=item.equity,
            cash_rub=item.cash,
            interest_expense_rub=item.interest_expense,
        )
        for item in ordered
    )


def _current_issue_brief(issue: DfaIssue, metrics: IssueMetrics | None) -> AnalystIssueBrief:
    """Карточка целевого выпуска из ORM — гарантирует его наличие в промпте."""
    return AnalystIssueBrief(
        external_id=issue.external_id,
        ois_name=issue.ois_name,
        coupon_type=issue.coupon_type,
        coupon_rate=issue.coupon_rate,
        placement_date=issue.placement_date,
        maturity_date=issue.maturity_date,
        issue_volume=issue.issue_volume,
        has_collateral=issue.has_collateral,
        has_call_option=issue.has_call_option,
        promised_xirr_pct=None if metrics is None else metrics.gross_xirr,
    )


def _issues_aggregate(dossier: IssuerDossier) -> AnalystIssuesAggregate:
    """Сводка по всей программе выпусков эмитента (компактный контекст LLM)."""
    summary = dossier.issues_summary
    return AnalystIssuesAggregate(
        total=summary.total,
        active=summary.active,
        upcoming=summary.upcoming,
        matured=summary.matured,
        qualified_only=summary.qualified_only,
        total_volume=summary.total_volume,
        min_coupon_rate=summary.min_coupon_rate,
        max_coupon_rate=summary.max_coupon_rate,
        by_coupon_type=tuple(
            AnalystIssueShare(label=item.label, count=item.count) for item in summary.by_coupon_type
        ),
        by_ois=tuple(
            AnalystIssueShare(label=item.label, count=item.count) for item in summary.by_ois
        ),
    )


def _moex_bond_facts(dossier: IssuerDossier) -> tuple[AnalystMoexBond, ...]:
    """Облигации эмитента на Мосбирже (до 12) с ликвидностью и спредом к ОФЗ."""
    return tuple(
        AnalystMoexBond(
            secid=bond.secid,
            short_name=bond.short_name,
            ytm_percent=bond.ytm_percent,
            maturity_date=bond.maturity_date,
            liquidity_tier=bond.liquidity_tier.value,
            is_traded=bond.is_traded,
            turnover_rub=bond.turnover_rub,
            num_trades=bond.num_trades,
            spread_to_ofz_bps=bond.spread_to_ofz_bps,
        )
        for bond in dossier.moex_bonds[:12]
    )


def _dossier_fact_items(dossier: IssuerDossier) -> tuple[AnalystDossierFact, ...]:
    """Наблюдаемые факты досье (до 20) для промпта модели."""
    return tuple(
        AnalystDossierFact(
            code=fact.code,
            severity=fact.severity.value,
            title=fact.title,
            detail=fact.detail,
            source=fact.source,
            params=fact.params,
        )
        for fact in dossier.facts[:20]
    )


def _audit_summary(dossier: IssuerDossier) -> AnalystAuditSummary | None:
    """Сохранённый ИИ-аудит отчётности как компактный блок досье."""
    if dossier.audit is None:
        return None
    return AnalystAuditSummary(
        risk_level=dossier.audit.risk_level,
        summary=dossier.audit.summary,
        red_flags=dossier.audit.red_flags,
        source=dossier.audit.source,
        model_name=dossier.audit.model_name,
    )


def _risk_facts(issuer: Issuer | None) -> tuple[int | None, tuple[str, ...]]:
    """Балл скоринга и подтверждённые причины риска из `issuers.risk_reasons`."""
    if issuer is None:
        return None, ()
    score = 0
    reasons: list[str] = []
    raw_items: list[object] = list(issuer.risk_reasons or [])
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        points = raw.get("points")
        if isinstance(points, int) and not isinstance(points, bool):
            score += points
        severity = raw.get("severity")
        text = raw.get("title") or raw.get("text")
        if severity in ("medium", "high") and isinstance(text, str) and text.strip():
            reasons.append(text.strip())
    return min(score, 100), tuple(reasons[:MAX_FACT_REASONS])


def _legal_facts(issue: DfaIssue) -> AnalystLegalTerms:
    """Оговорки PDF: обеспечение, call/put-опционы и прочие подтверждённые пункты."""
    others: list[str] = []
    allowed = {COLLATERAL_CLAUSE, CALL_CLAUSE, PUT_CLAUSE}
    raw_items: list[object] = list(issue.legal_terms or [])
    for raw in raw_items:
        if not isinstance(raw, dict) or raw.get("detected") is not True:
            continue
        code = str(raw.get("code") or "")
        if code in allowed:
            continue
        title = raw.get("title") or code
        if isinstance(title, str) and title.strip():
            others.append(title.strip()[:200])
    has_collateral = issue.has_collateral
    if has_collateral is None:
        has_collateral = _clause_detected(issue, COLLATERAL_CLAUSE)
    return AnalystLegalTerms(
        has_collateral=has_collateral,
        has_call_option=bool(issue.has_call_option or _clause_detected(issue, CALL_CLAUSE) is True),
        has_put_option=issue.has_put_option,
        other_clauses=tuple(others[:MAX_FACT_REASONS]),
    )


async def _simulation_facts(
    session: AsyncSession, issue_id: int
) -> tuple[AnalystSimulation | None, str | None]:
    """Базовая симуляция Монте-Карло или машинная причина её недоступности."""
    try:
        simulation = await simulate_issue(session, issue_id)
    except SimulationUnavailableError as exc:
        return None, f"{exc.code}: {exc.message}"
    if simulation is None:  # pragma: no cover - simulate_issue уже проверил выпуск
        return None, "issue_not_found"
    result = simulation.result
    return (
        AnalystSimulation(
            expected_xirr_pct=result.expected_xirr_pct,
            var_95_xirr_pct=result.var_95_xirr_pct,
            default_probability_pct=result.default_probability_pct,
            pd_anchor_source=result.pd_anchor_source,
            assumed_recovery_rate_pct=result.assumed_recovery_rate_pct,
            drivers=tuple(item.label for item in result.drivers),
        ),
        None,
    )


async def build_issue_facts(
    session: AsyncSession,
    issue_id: int,
    *,
    settings: Settings | None = None,
    storage: FileStorage | None = None,
    company_client: CompanyProfileClient | None = None,
    refresh_profile: bool = False,
) -> AnalystFacts | None:
    """Собрать полное досье фактов выпуска (``None`` — выпуск не найден).

    ``settings`` разрешает один поход за публичной справкой о компании (и
    кэширует его в БД); без настроек досье читает только кэш и БД — так
    `GET /report` остаётся быстрым и офлайн-детерминированным. Недостающие
    данные остаются ``None`` и явно попадают в отчёт.
    """
    loaded = await _load_issue(session, issue_id)
    if loaded is None:
        return None
    issue, metrics = loaded
    issuer = issue.issuer
    issuer_name = (
        (issuer.short_name or issuer.name) if issuer is not None else issue.issuer_name
    ) or issue.external_id
    dossier: IssuerDossier | None = None
    if issuer is not None:
        dossier = await build_issuer_dossier(
            session,
            issuer_id=issuer.id,
            settings=settings,
            storage=storage,
            profile_client=company_client,
            allow_public_fetch=settings is not None,
            refresh_profile=refresh_profile,
        )
    risk_level: RiskLevel | None
    if dossier is not None:
        risk_level = dossier.risk_level
        risk_score: int | None = dossier.risk_score
        risk_reasons = tuple(
            factor.title
            for factor in dossier.risk_factors
            if factor.severity in (RiskSeverity.MEDIUM, RiskSeverity.HIGH)
        )[:MAX_FACT_REASONS]
        moex_gspread_bps = dossier.moex_gspread_bps
        moex_bond_count = dossier.moex_bond_count
    else:
        risk_level = issuer.risk_level if issuer is not None else None
        risk_score, risk_reasons = _risk_facts(issuer)
        moex_gspread_bps = issuer.moex_bond_gspread_bps if issuer is not None else None
        moex_bond_count = issuer.moex_bond_count if issuer is not None else None
    simulation, simulation_reason = await _simulation_facts(session, issue_id)
    return AnalystFacts(
        issue_id=issue.id,
        ois_name=issue.ois_name,
        external_id=issue.external_id,
        title=issue.title,
        issuer_name=issuer_name,
        issuer_inn=issue.issuer_inn,
        extraction_status=issue.extraction_status,
        nominal=issue.nominal,
        coupon_type=issue.coupon_type,
        maturity_date=issue.maturity_date,
        promised_xirr_pct=None if metrics is None else metrics.gross_xirr,
        risk_level=risk_level,
        risk_score=risk_score,
        risk_reasons=risk_reasons,
        rating=_rating_facts(issue),
        financials=_financial_facts(issuer),
        legal=_legal_facts(issue),
        simulation=simulation,
        simulation_unavailable_reason=simulation_reason,
        moex_bond_gspread_bps=moex_gspread_bps,
        moex_bond_count=moex_bond_count,
        company_profile=(
            AnalystCompanyProfile() if dossier is None else _company_profile_facts(dossier)
        ),
        ratings_all=() if dossier is None else _ratings_all(dossier),
        financial_years=_financial_years(issuer),
        issues_aggregate=(
            AnalystIssuesAggregate() if dossier is None else _issues_aggregate(dossier)
        ),
        issues_overview=(
            ()
            if dossier is None
            else select_issue_briefs(
                dossier.issues,
                current_issue_id=issue.id,
                current_brief=_current_issue_brief(issue, metrics),
            )
        ),
        moex_bonds=() if dossier is None else _moex_bond_facts(dossier),
        dossier_facts=() if dossier is None else _dossier_fact_items(dossier),
        audit=None if dossier is None else _audit_summary(dossier),
        dossier_notes=() if dossier is None else dossier.notes,
    )


async def _load_cached(
    session: AsyncSession,
    issue_id: int,
    input_hash: str,
    *,
    populate_existing: bool = False,
) -> IssueReport | None:
    """Сохранённый **Ollama**-отчёт по тем же фактам и версии промпта."""
    statement = (
        select(IssueReport)
        .where(
            IssueReport.issue_id == issue_id,
            IssueReport.input_hash == input_hash,
            IssueReport.prompt_version == PROMPT_VERSION,
            IssueReport.source == OLLAMA_SOURCE,
        )
        .order_by(IssueReport.created_at.desc(), IssueReport.id.desc())
        .limit(1)
    )
    if populate_existing:
        statement = statement.execution_options(populate_existing=True)
    return await session.scalar(statement)


async def _load_latest_report(session: AsyncSession, issue_id: int) -> IssueReport | None:
    """Последний Ollama-отчёт выпуска — только чтение кэша, без вызова модели."""
    statement = (
        select(IssueReport)
        .where(
            IssueReport.issue_id == issue_id,
            IssueReport.source == OLLAMA_SOURCE,
        )
        .order_by(IssueReport.created_at.desc(), IssueReport.id.desc())
        .limit(1)
    )
    return await session.scalar(statement)


def _validate_cached(row: IssueReport) -> AnalystReportContent | None:
    """Контент сохранённого отчёта; битая строка кэша логируется и игнорируется."""
    try:
        return report_content_from_payload(row.report_json)
    except AnalystReportError as exc:
        logger.warning(
            "issue_report_cache_invalid",
            issue_id=row.issue_id,
            report_id=row.id,
            error=str(exc),
        )
        return None


def _elapsed_ms(started: float) -> int:
    """Прошедшие миллисекунды (не меньше нуля)."""
    return max(0, int((time.perf_counter() - started) * 1000))


def _result_from_row(
    row: IssueReport,
    facts: AnalystFacts,
    *,
    content: AnalystReportContent,
    cached: bool,
    is_stale: bool = False,
) -> IssueReportResult:
    """ORM-строка кэша → результат сервиса (контент уже провалидирован)."""
    return IssueReportResult(
        issue_id=facts.issue_id,
        ois_name=facts.ois_name,
        external_id=facts.external_id,
        title=facts.title,
        issuer_name=facts.issuer_name,
        issuer_inn=facts.issuer_inn,
        content=content,
        source=row.source,
        model_name=row.model_name,
        input_hash=row.input_hash,
        prompt_version=row.prompt_version,
        generation_ms=row.generation_ms,
        created_at=row.created_at,
        cached=cached,
        is_stale=is_stale,
    )


def _fallback_result(
    facts: AnalystFacts,
    *,
    input_hash: str,
    content: AnalystReportContent,
    generation_ms: int,
    reason: str,
) -> IssueReportResult:
    """Детерминированный отчёт: возвращается клиенту, но **не** кэшируется."""
    return IssueReportResult(
        issue_id=facts.issue_id,
        ois_name=facts.ois_name,
        external_id=facts.external_id,
        title=facts.title,
        issuer_name=facts.issuer_name,
        issuer_inn=facts.issuer_inn,
        content=content,
        source=FALLBACK_SOURCE,
        model_name=FALLBACK_MODEL_NAME,
        input_hash=input_hash,
        prompt_version=PROMPT_VERSION,
        generation_ms=generation_ms,
        created_at=now_utc(),
        cached=False,
        is_stale=False,
        fallback_reason=reason,
    )


def _view(
    facts: AnalystFacts,
    *,
    input_hash: str,
    report: IssueReportResult | None,
    is_stale: bool,
) -> IssueReportView:
    """Собрать ответ сервиса (``report=None`` — отчёта в кэше нет)."""
    return IssueReportView(
        issue_id=facts.issue_id,
        ois_name=facts.ois_name,
        external_id=facts.external_id,
        title=facts.title,
        issuer_name=facts.issuer_name,
        issuer_inn=facts.issuer_inn,
        input_hash=input_hash,
        prompt_version=PROMPT_VERSION,
        report=report,
        is_stale=is_stale,
    )


async def _store_report(
    session: AsyncSession,
    facts: AnalystFacts,
    *,
    input_hash: str,
    content: AnalystReportContent,
    model_name: str,
    generation_ms: int,
) -> IssueReport:
    """Сохранить успешный Ollama-отчёт upsert-ом по ключу кэша.

    ``ON CONFLICT (issue_id, input_hash, prompt_version) DO UPDATE`` обновляет
    ``report_json``, ``model_name``, ``generation_ms`` и ``created_at``, поэтому
    явная перегенерация (``force=True``) реально заменяет сохранённый отчёт,
    а не молча оставляет старый. Строка перечитывается с
    ``populate_existing`` — иначе ORM вернула бы закэшированные атрибуты.
    """
    payload = content.to_payload()
    created_at = now_utc()
    statement = (
        pg_insert(IssueReport)
        .values(
            issue_id=facts.issue_id,
            input_hash=input_hash,
            prompt_version=PROMPT_VERSION,
            source=OLLAMA_SOURCE,
            model_name=model_name,
            report_json=payload,
            generation_ms=generation_ms,
            created_at=created_at,
        )
        .on_conflict_do_update(
            index_elements=["issue_id", "input_hash", "prompt_version"],
            set_={
                "source": OLLAMA_SOURCE,
                "model_name": model_name,
                "report_json": payload,
                "generation_ms": generation_ms,
                "created_at": created_at,
            },
        )
    )
    await session.execute(statement)
    row = await _load_cached(session, facts.issue_id, input_hash, populate_existing=True)
    if row is None:  # pragma: no cover - upsert всегда оставляет строку
        raise RuntimeError("Не удалось сохранить отчёт выпуска: строка не найдена")
    return row


async def read_issue_report(session: AsyncSession, issue_id: int) -> IssueReportView | None:
    """Отчёт по выпуску **только из кэша** — модель не вызывается.

    ``None`` — выпуск не найден (роутер отвечает 404). ``report=None`` в
    результате — в `issue_reports` ещё нет ни одного Ollama-отчёта
    (``status="missing"``), ``is_stale=True`` — сохранённый отчёт построен по
    другим фактам (или другой версии промпта).
    """
    facts = await build_issue_facts(session, issue_id)
    if facts is None:
        return None
    input_hash = compute_facts_hash(facts)
    row = await _load_latest_report(session, facts.issue_id)
    if row is None:
        return _view(facts, input_hash=input_hash, report=None, is_stale=False)
    is_stale = row.input_hash != input_hash or row.prompt_version != PROMPT_VERSION
    content = _validate_cached(row)
    if content is None:
        return _view(facts, input_hash=input_hash, report=None, is_stale=False)
    report = _result_from_row(row, facts, content=content, cached=True, is_stale=is_stale)
    return _view(facts, input_hash=input_hash, report=report, is_stale=is_stale)


async def generate_issue_report(
    session: AsyncSession,
    settings: Settings,
    issue_id: int,
    *,
    use_llm: bool = True,
    force: bool = False,
    client: OllamaClient | None = None,
    storage: FileStorage | None = None,
    company_client: CompanyProfileClient | None = None,
    refresh_profile: bool = False,
) -> IssueReportView | None:
    """Сгенерировать отчёт по выпуску (``None`` — выпуск не найден).

    ``force=False`` и ``use_llm=True``: актуальный Ollama-отчёт по тем же
    фактам отдаётся из кэша без вызова модели (``cached=True``).
    ``use_llm=False`` — сразу детерминированный отчёт без сети. ``force=True``
    игнорирует кэш и перезаписывает сохранённый отчёт (upsert). Fallback-отчёт
    в `issue_reports` не пишется: сбой модели не «залипает» в кэше.

    При ``use_llm=True`` досье может один раз сходить за публичной справкой о
    компании (``settings.public_profile_enabled``) и закэшировать её в БД; при
    ``use_llm=False`` сеть не используется вовсе.
    """
    facts = await build_issue_facts(
        session,
        issue_id,
        settings=settings if use_llm else None,
        storage=storage,
        company_client=company_client,
        refresh_profile=refresh_profile,
    )
    if facts is None:
        return None
    input_hash = compute_facts_hash(facts)
    if use_llm and not force:
        cached_row = await _load_cached(session, facts.issue_id, input_hash)
        if cached_row is not None:
            content = _validate_cached(cached_row)
            if content is not None:
                report = _result_from_row(cached_row, facts, content=content, cached=True)
                return _view(facts, input_hash=input_hash, report=report, is_stale=False)

    started = time.perf_counter()
    if not use_llm:
        report = _fallback_result(
            facts,
            input_hash=input_hash,
            content=build_fallback_report(facts),
            generation_ms=_elapsed_ms(started),
            reason=LLM_DISABLED_REASON,
        )
        logger.info(
            "issue_report_fallback",
            issue_id=facts.issue_id,
            reason=LLM_DISABLED_REASON,
            generation_ms=report.generation_ms,
        )
        return _view(facts, input_hash=input_hash, report=report, is_stale=False)

    ollama = client or OllamaClient(settings)
    try:
        raw, resolved_model = await ollama.chat(build_ollama_messages(facts))
        content = parse_llm_report(raw)
    except (OllamaUnavailableError, AnalystReportError) as exc:
        logger.warning(
            "issue_report_llm_fallback",
            issue_id=facts.issue_id,
            error=str(exc),
        )
        report = _fallback_result(
            facts,
            input_hash=input_hash,
            content=build_fallback_report(facts),
            generation_ms=_elapsed_ms(started),
            reason=str(exc) or exc.__class__.__name__,
        )
        return _view(facts, input_hash=input_hash, report=report, is_stale=False)

    generation_ms = _elapsed_ms(started)
    row = await _store_report(
        session,
        facts,
        input_hash=input_hash,
        content=content,
        model_name=resolved_model,
        generation_ms=generation_ms,
    )
    await session.commit()
    logger.info(
        "issue_report_generated",
        issue_id=facts.issue_id,
        source=row.source,
        model=row.model_name,
        generation_ms=row.generation_ms,
        cached=False,
    )
    report = _result_from_row(row, facts, content=content, cached=False)
    return _view(facts, input_hash=input_hash, report=report, is_stale=False)
