"""Сборка полного досье эмитента из БД, PDF, рынка и публичного источника.

Сценарий:

1. **БД и PDF** — эмитент (ИНН/ОГРН), выпуски ЦФА с извлечёнными из «Решения о
   выпуске» условиями, финансовая отчётность и коэффициенты, кредитные рейтинги,
   облигации Мосбиржи со спредом к ОФЗ;
2. **аудит** — последний сохранённый `issuer_audits` (резюме и красные флаги);
3. **справка о компании** — сначала из загруженных отчётов эмитента
   (`raw_documents.source = issuer_report`), затем из публичного источника
   (`ingestion.company_profile`, Wikipedia REST API) через общий
   `MarketHttpClient`. Любая попытка кэшируется в `issuer_profiles`, включая
   неудачу (`missing` / `unavailable`), поэтому сеть не «долбится» повторно;
4. **факты** — сигналы детектора (серийные займы, рефинансирование встык, рост
   стоимости фондирования, объём ЦФА) с параметрами, рыночный G-spread и
   отдельные облигации-выбросы/низколиквидные бумаги, красные флаги аудита.

Досье не считает доходность заново: она берётся из материализованных
`issue_metrics`. Сервис не импортирует FastAPI и не ходит в сеть без явного
разрешения (`allow_public_fetch` + `Settings.public_profile_enabled`).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final, Protocol, cast

import structlog
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.config import Settings
from core.storage import FileStorage, StorageError
from core.time import moscow_today, now_utc
from db.models.audit import IssuerAudit
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.metrics import IssueMetrics
from db.models.moex import MoexBond
from db.models.profile import IssuerProfileRecord
from db.models.raw import RawDocument
from domain.audit import AuditReportError, audit_content_from_payload
from domain.benchmark import is_plausible_bond_ytm
from domain.dossier import (
    CompanyProfileSection,
    CompanyProfileStatus,
    DossierAudit,
    DossierFact,
    DossierIssue,
    DossierLegalTerm,
    DossierMoexBond,
    DossierRating,
    IssuerDossier,
    extract_company_summary,
    merge_facts,
    summarize_issues,
)
from domain.market_risk import compute_issuer_gspread
from domain.money import HUNDRED, ZERO, ensure_decimal, format_rub, quantize_bps
from domain.ofz import YieldCurvePoint, interpolate_ofz_yield, years_to_maturity
from domain.ratings import rating_grade, rating_quality
from domain.scoring import score_issuer
from domain.types import LiquidityTier, RiskSeverity
from extraction.reader import PdfReader, PdfReaderError
from ingestion.company_profile import PublicCompanyProfile, WikipediaCompanyProfileClient
from services.market_risk import bond_candidate
from services.metrics import load_market_context
from services.risks import (
    financial_year,
    issuer_profile,
    load_issuer_bank_metrics,
    load_issuer_latest_litigation,
)

logger = structlog.get_logger(__name__)

__all__ = ["build_issuer_dossier", "fetch_issuer_dossier"]

#: Источник снимка отчёта эмитента в `raw_documents.source`.
ISSUER_REPORT_SOURCE: Final = "issuer_report"
#: Источник публичной справки в `issuer_profiles.source`.
WIKIPEDIA_SOURCE: Final = "wikipedia"
#: Источник справки из загруженного отчёта в `issuer_profiles.source`.
DOCUMENT_SOURCE: Final = "issuer_report"
PDF_MEDIA_TYPE: Final = "application/pdf"
#: Сколько выпусков/облигаций/фактов максимум попадает в досье и промпт.
MAX_DOSSIER_ISSUES: Final = 60
MAX_DOSSIER_BONDS: Final = 30
MAX_DOSSIER_FACTS: Final = 40
#: Сколько страниц отчёта читать для справки (PDF бывает очень большим).
MAX_PROFILE_PAGES: Final = 25
#: Минимум предложений, чтобы считать справку из PDF достаточной.
MIN_DOCUMENT_SENTENCES: Final = 2
#: Спред облигации к медиане, после которого бумага помечается как выброс, б.п.
BOND_OUTLIER_BPS: Final = Decimal("300")


@dataclass(frozen=True, slots=True)
class _ProfileDecision:
    """Выбранная справка и пояснения для `notes` досье."""

    section: CompanyProfileSection
    notes: tuple[str, ...] = ()


async def _load_issuer(
    session: AsyncSession, *, inn: str | None, issuer_id: int | None
) -> Issuer | None:
    """Загрузить эмитента со всеми зависимостями досье (``None`` — не найден)."""
    statement = select(Issuer).options(
        selectinload(Issuer.financials),
        selectinload(Issuer.issues),
        selectinload(Issuer.moex_bonds),
        selectinload(Issuer.ratings),
    )
    if issuer_id is not None:
        statement = statement.where(Issuer.id == issuer_id)
    elif inn is not None:
        statement = statement.where(Issuer.inn == inn)
    else:
        msg = "Нужен ИНН или идентификатор эмитента"
        raise ValueError(msg)
    return await session.scalar(statement)


async def _load_metrics(session: AsyncSession, issue_ids: Sequence[int]) -> dict[int, IssueMetrics]:
    """Прочитать материализованные метрики выпусков одним запросом."""
    if not issue_ids:
        return {}
    rows = await session.scalars(select(IssueMetrics).where(IssueMetrics.issue_id.in_(issue_ids)))
    return {row.issue_id: row for row in rows}


def _legal_terms(issue: DfaIssue) -> tuple[DossierLegalTerm, ...]:
    """Юридические оговорки PDF с защитой от мусора в JSONB (не более 8 на выпуск)."""
    terms: list[DossierLegalTerm] = []
    for raw in issue.legal_terms or []:
        if not isinstance(raw, dict) or not raw.get("code"):
            continue
        detected = raw.get("detected")
        page = raw.get("page")
        quote = raw.get("quote")
        terms.append(
            DossierLegalTerm(
                code=str(raw["code"]),
                title=str(raw.get("title") or raw["code"]),
                detected=detected if isinstance(detected, bool) else None,
                quote=str(quote)[:400] if isinstance(quote, str) and quote.strip() else None,
                page=page if isinstance(page, int) and page > 0 else None,
            )
        )
        if len(terms) >= 8:
            break
    return tuple(terms)


def _dossier_issue(issue: DfaIssue, metrics: IssueMetrics | None) -> DossierIssue:
    """ORM-выпуск и метрики → элемент досье."""
    return DossierIssue(
        issue_id=issue.id,
        ois_name=issue.ois_name,
        external_id=issue.external_id,
        title=issue.title,
        coupon_type=issue.coupon_type,
        coupon_rate=issue.coupon_rate,
        floater_spread=issue.floater_spread,
        placement_date=issue.placement_date,
        maturity_date=issue.maturity_date,
        issue_volume=issue.issue_volume,
        is_qualified_only=issue.is_qualified_only,
        has_collateral=issue.has_collateral,
        has_call_option=issue.has_call_option,
        has_put_option=issue.has_put_option,
        extraction_status=issue.extraction_status,
        promised_xirr_pct=None if metrics is None else metrics.gross_xirr,
        legal_terms=_legal_terms(issue),
    )


def _dossier_ratings(issuer: Issuer) -> tuple[DossierRating, ...]:
    """Строки `issuer_ratings` → элементы досье (с грейдом и группой качества)."""
    return tuple(
        DossierRating(
            agency=item.agency,
            rating=item.rating,
            outlook=item.outlook,
            grade=rating_grade(item.rating),
            quality=rating_quality(item.rating),
            rating_date=item.rating_date,
            is_withdrawn=item.is_withdrawn,
            source_url=item.source_url,
        )
        for item in sorted(issuer.ratings, key=lambda row: row.agency)
    )


def _bond_spread(
    bond: MoexBond, curve: Sequence[YieldCurvePoint], *, as_of: date
) -> Decimal | None:
    """G-spread одной облигации к кривой ОФЗ, б.п. (``None`` — нет данных)."""
    if (
        not bond.is_traded
        or bond.ytm <= ZERO
        or bond.maturity_date <= as_of
        or not curve
        or not is_plausible_bond_ytm(bond.ytm)
    ):
        return None
    tenor = years_to_maturity(as_of=as_of, maturity_date=bond.maturity_date)
    ofz_yield = interpolate_ofz_yield(curve, tenor)
    if ofz_yield is None:
        return None
    return quantize_bps((ensure_decimal(bond.ytm, field="ytm") - ofz_yield) * HUNDRED)


def _dossier_bonds(
    bonds: Sequence[MoexBond], curve: Sequence[YieldCurvePoint], *, as_of: date
) -> tuple[DossierMoexBond, ...]:
    """Список облигаций эмитента с доходностью, ликвидностью и спредом к ОФЗ."""
    items = [
        DossierMoexBond(
            secid=bond.secid,
            short_name=bond.short_name,
            ytm_percent=bond.ytm,
            maturity_date=bond.maturity_date,
            liquidity_tier=bond.liquidity_tier,
            is_traded=bond.is_traded,
            turnover_rub=bond.turnover_rub,
            num_trades=bond.num_trades,
            spread_to_ofz_bps=_bond_spread(bond, curve, as_of=as_of),
            updated_at=bond.updated_at,
        )
        for bond in bonds[:MAX_DOSSIER_BONDS]
    ]
    return tuple(sorted(items, key=lambda item: (not item.is_traded, item.maturity_date)))


def _median(values: Sequence[Decimal]) -> Decimal | None:
    """Медиана значений (``None`` для пустого списка)."""
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / Decimal(2)


def _market_facts(
    *,
    moex_gspread_bps: Decimal | None,
    moex_bond_count: int | None,
    bonds: Sequence[DossierMoexBond],
    secids: Sequence[str] = (),
) -> tuple[DossierFact, ...]:
    """Факты рынка: медианный G-spread и отдельные выбросы/низкая ликвидность.

    Одно агрегированное число остаётся в факте, но рядом — параметры и список
    бумаг, по которым оно посчитано. Низколиквидная бумага или выброс спреда не
    меняет уровень сама по себе, но видна в досье и объясняет расхождение.
    """
    facts: list[DossierFact] = []
    if moex_gspread_bps is not None:
        spread = ensure_decimal(moex_gspread_bps, field="moex_gspread_bps")
        if spread >= Decimal("1000"):
            severity = RiskSeverity.HIGH
            title = "Рыночный стресс: большой спред облигаций к ОФЗ"
        elif spread >= Decimal("600"):
            severity = RiskSeverity.MEDIUM
            title = "Повышенный рыночный спред облигаций"
        else:
            severity = RiskSeverity.INFO
            title = "Рыночный спред облигаций к ОФЗ"
        facts.append(
            DossierFact(
                code="moex_gspread",
                severity=severity,
                title=title,
                detail=(
                    f"медианный G-spread {spread:.0f} б.п. к кривой ОФЗ"
                    + (f" по {moex_bond_count} облигациям" if moex_bond_count else "")
                ),
                source="moex",
                params={
                    "gspread_bps": str(spread),
                    "bond_count": moex_bond_count or 0,
                    "secids": list(secids),
                },
            )
        )

    spreads = [bond.spread_to_ofz_bps for bond in bonds if bond.spread_to_ofz_bps is not None]
    median_spread = _median(spreads)
    if median_spread is not None:
        for bond in bonds:
            if bond.spread_to_ofz_bps is None:
                continue
            if bond.spread_to_ofz_bps - median_spread >= BOND_OUTLIER_BPS:
                facts.append(
                    DossierFact(
                        code="moex_bond_spread_outlier",
                        severity=RiskSeverity.INFO,
                        title="Выброс спреда облигации к ОФЗ",
                        detail=(
                            f"{bond.secid}: G-spread {bond.spread_to_ofz_bps:.0f} б.п. "
                            f"против медианы {median_spread:.0f} б.п."
                        ),
                        source="moex",
                        params={
                            "secid": bond.secid,
                            "spread_to_ofz_bps": str(bond.spread_to_ofz_bps),
                            "median_spread_bps": str(median_spread),
                            "liquidity_tier": bond.liquidity_tier.value,
                        },
                    )
                )
            elif bond.liquidity_tier is LiquidityTier.LOW:
                facts.append(
                    DossierFact(
                        code="moex_bond_low_liquidity",
                        severity=RiskSeverity.INFO,
                        title="Низкая ликвидность облигации",
                        detail=(
                            f"{bond.secid}: низкая ликвидность, "
                            f"сделок {bond.num_trades or 0}, "
                            f"оборот {format_rub(bond.turnover_rub or ZERO)}"
                        ),
                        source="moex",
                        params={
                            "secid": bond.secid,
                            "num_trades": bond.num_trades or 0,
                            "spread_to_ofz_bps": (
                                None
                                if bond.spread_to_ofz_bps is None
                                else str(bond.spread_to_ofz_bps)
                            ),
                        },
                    )
                )
    return tuple(facts[:MAX_DOSSIER_FACTS])


async def _load_audit(
    session: AsyncSession, issuer_id: int
) -> tuple[DossierAudit | None, str | None]:
    """Последний сохранённый ИИ-аудит эмитента (``None`` — аудита нет)."""
    statement = (
        select(IssuerAudit)
        .where(IssuerAudit.issuer_id == issuer_id)
        .order_by(IssuerAudit.created_at.desc(), IssuerAudit.id.desc())
        .limit(1)
    )
    row = await session.scalar(statement)
    if row is None:
        return None, None
    payload: dict[str, Any] = row.audit_json if isinstance(row.audit_json, dict) else {}
    report_payload = payload.get("report")
    if not isinstance(report_payload, dict):
        return None, "сохранённый аудит повреждён"
    try:
        content = audit_content_from_payload(report_payload)
    except AuditReportError:
        return None, "сохранённый аудит не прошёл валидацию"
    return (
        DossierAudit(
            risk_level=content.risk_level,
            summary=content.summary,
            red_flags=tuple(flag.text for flag in content.red_flags),
            source=row.source,
            model_name=row.model_name,
            generated_at=row.created_at,
        ),
        None,
    )


def _audit_facts(audit: DossierAudit | None) -> tuple[DossierFact, ...]:
    """Красные флаги аудита как наблюдаемые факты досье (не более 5)."""
    if audit is None or not audit.red_flags:
        return ()
    severity = {
        "high": RiskSeverity.HIGH,
        "medium": RiskSeverity.MEDIUM,
        "low": RiskSeverity.LOW,
    }.get(audit.risk_level, RiskSeverity.INFO)
    return tuple(
        DossierFact(
            code="audit_red_flag",
            severity=severity,
            title="Красный флаг ИИ-аудита отчётности",
            detail=flag,
            source="audit",
            params={"risk_level": audit.risk_level, "model": audit.model_name},
        )
        for flag in audit.red_flags[:5]
    )


def _document_text(content: bytes, media_type: str) -> str | None:
    """Текст отчёта эмитента: PDF через `extraction.reader` или UTF-8."""
    if media_type == PDF_MEDIA_TYPE or content.startswith(b"%PDF-"):
        try:
            document = PdfReader().read(content)
        except PdfReaderError:
            return None
        if document.is_scanned:
            return None
        pages = sorted(document.pages, key=lambda page: page.page_number)[:MAX_PROFILE_PAGES]
        return "\n".join(page.text for page in pages)
    try:
        return content.decode("utf-8", errors="replace")
    except UnicodeDecodeError:  # pragma: no cover - errors="replace" не бросает
        return None


def _profile_from_row(row: IssuerProfileRecord) -> CompanyProfileSection:
    """ORM-строка кэша → секция справки досье."""
    history: list[str] = []
    for item in row.facts or []:
        if isinstance(item, dict):
            text = item.get("text")
            if isinstance(text, str) and text.strip():
                history.append(text.strip())
    status = row.status if row.status in {"ok", "missing", "unavailable"} else "missing"
    return CompanyProfileSection(
        summary=row.summary,
        history=tuple(history),
        source=row.source,
        source_url=row.source_url,
        status=cast(CompanyProfileStatus, status),
        reason=row.reason,
        fetched_at=row.fetched_at,
    )


async def _load_profile_row(
    session: AsyncSession,
    issuer_inn: str,
    source: str,
    *,
    populate_existing: bool = False,
) -> IssuerProfileRecord | None:
    """Сохранённая справка по источнику (``None`` — не запрашивали)."""
    statement = select(IssuerProfileRecord).where(
        IssuerProfileRecord.issuer_inn == issuer_inn,
        IssuerProfileRecord.source == source,
    )
    if populate_existing:
        statement = statement.execution_options(populate_existing=True)
    return await session.scalar(statement)


async def _store_profile(
    session: AsyncSession,
    issuer_inn: str,
    *,
    source: str,
    status: str,
    title: str | None,
    summary: str | None,
    history: Sequence[str],
    source_url: str | None,
    reason: str | None,
    content_hash: str | None,
) -> IssuerProfileRecord:
    """Upsert справки в `issuer_profiles` (включая неудачные попытки)."""
    fetched_at = now_utc()
    payload = [{"text": item, "source": source} for item in history]
    statement = (
        pg_insert(IssuerProfileRecord)
        .values(
            issuer_inn=issuer_inn,
            source=source,
            status=status,
            title=title,
            summary=summary,
            facts=payload,
            source_url=source_url,
            content_hash=content_hash,
            reason=reason,
            fetched_at=fetched_at,
            updated_at=fetched_at,
        )
        .on_conflict_do_update(
            index_elements=["issuer_inn", "source"],
            set_={
                "status": status,
                "title": title,
                "summary": summary,
                "facts": payload,
                "source_url": source_url,
                "content_hash": content_hash,
                "reason": reason,
                "fetched_at": fetched_at,
                "updated_at": fetched_at,
            },
        )
    )
    await session.execute(statement)
    row = await _load_profile_row(session, issuer_inn, source, populate_existing=True)
    if row is None:  # pragma: no cover - upsert всегда оставляет строку
        raise RuntimeError("Не удалось сохранить справку о компании")
    return row


class CompanyProfileClient(Protocol):
    """Контракт клиента публичной справки (подменяется в тестах)."""

    async def lookup(
        self, queries: Sequence[str], *, inn: str | None = None
    ) -> PublicCompanyProfile:
        """Найти справку по названиям компании."""
        ...


def _profile_is_fresh(row: IssuerProfileRecord, settings: Settings | None) -> bool:
    """Сохранённая справка ещё не устарела по TTL из настроек."""
    if settings is None:
        return True
    ttl = timedelta(days=max(1, settings.company_profile_cache_days))
    return now_utc() - row.fetched_at <= ttl


async def _ensure_document_profile(
    session: AsyncSession, issuer: Issuer, storage: FileStorage | None
) -> CompanyProfileSection | None:
    """Справка из последнего загруженного отчёта эмитента (PDF/текст)."""
    if storage is None:
        return None
    document = await session.scalar(
        select(RawDocument)
        .where(
            RawDocument.source == ISSUER_REPORT_SOURCE,
            RawDocument.external_id.like(f"inn:{issuer.inn}:%"),
        )
        .order_by(RawDocument.id.desc())
        .limit(1)
    )
    if document is None:
        return None
    raw_payload: dict[str, Any] = (
        document.raw_payload if isinstance(document.raw_payload, dict) else {}
    )
    # Выписка ГИР БО — источник аудита, а не история компании: не выдаём её за справку.
    if raw_payload.get("report_kind") == "girbo_excerpt":
        return None
    cached = await _load_profile_row(session, issuer.inn, DOCUMENT_SOURCE)
    if cached is not None and cached.status == "ok" and cached.content_hash == document.sha256:
        return _profile_from_row(cached)
    try:
        content = await storage.read(document.storage_path)
    except StorageError:
        logger.warning(
            "issuer_profile_document_unreadable",
            inn=issuer.inn,
            path=document.storage_path,
        )
        return None
    text = _document_text(content, document.content_type)
    if text is None or text.lstrip().casefold().startswith("выписка из бухгалтерской"):
        return None
    sentences = extract_company_summary(text)
    if len(sentences) < MIN_DOCUMENT_SENTENCES:
        return None
    summary = " ".join(sentences)
    row = await _store_profile(
        session,
        issuer.inn,
        source=DOCUMENT_SOURCE,
        status="ok",
        title=document.external_id,
        summary=summary,
        history=sentences,
        source_url=None,
        reason=None,
        content_hash=document.sha256,
    )
    return _profile_from_row(row)


async def _ensure_public_profile(
    session: AsyncSession,
    issuer: Issuer,
    *,
    settings: Settings | None,
    client: CompanyProfileClient | None,
    allow_public_fetch: bool,
    refresh: bool,
) -> _ProfileDecision:
    """Публичная справка: кэш в БД, при необходимости — один поход в сеть."""
    cached = await _load_profile_row(session, issuer.inn, WIKIPEDIA_SOURCE)
    if cached is not None and not refresh and _profile_is_fresh(cached, settings):
        return _ProfileDecision(_profile_from_row(cached))

    fetch_allowed = allow_public_fetch and settings is not None and settings.public_profile_enabled
    if not fetch_allowed:
        if cached is not None:
            return _ProfileDecision(_profile_from_row(cached))
        return _ProfileDecision(
            CompanyProfileSection(
                status="missing",
                reason="публичная справка не запрашивалась",
            )
        )

    assert settings is not None  # fetch_allowed гарантирует
    profile_client: CompanyProfileClient = client or WikipediaCompanyProfileClient(
        settings,
        timeout_seconds=settings.company_profile_timeout_seconds,
    )
    queries = [name for name in (issuer.short_name, issuer.name) if name and name.strip()]
    result = await profile_client.lookup(queries, inn=issuer.inn)
    digest = (
        None if not result.summary else hashlib.sha256(result.summary.encode("utf-8")).hexdigest()
    )
    row = await _store_profile(
        session,
        issuer.inn,
        source=WIKIPEDIA_SOURCE,
        status=result.status,
        title=result.title,
        summary=result.summary,
        history=(),
        source_url=result.source_url,
        reason=result.reason,
        content_hash=digest,
    )
    return _ProfileDecision(_profile_from_row(row))


async def _ensure_company_profile(
    session: AsyncSession,
    issuer: Issuer,
    *,
    settings: Settings | None,
    storage: FileStorage | None,
    client: CompanyProfileClient | None,
    allow_public_fetch: bool,
    refresh: bool,
) -> _ProfileDecision:
    """Сначала отчёт эмитента, затем публичный источник; результат — с пояснениями."""
    document = await _ensure_document_profile(session, issuer, storage)
    if document is not None and document.has_content:
        return _ProfileDecision(document)
    return await _ensure_public_profile(
        session,
        issuer,
        settings=settings,
        client=client,
        allow_public_fetch=allow_public_fetch,
        refresh=refresh,
    )


def _dossier_notes(
    issuer: Issuer,
    *,
    company_profile: CompanyProfileSection,
    audit: DossierAudit | None,
    audit_note: str | None,
    extra: Sequence[str] = (),
) -> tuple[str, ...]:
    """Честно перечислить, каких данных в досье нет (без домыслов)."""
    notes: list[str] = list(extra)
    if not issuer.financials:
        notes.append("отчётность ГИР БО не загружена: коэффициенты долговой нагрузки не рассчитаны")
    if not issuer.ratings:
        notes.append("действующий кредитный рейтинг АКРА / Эксперт РА отсутствует")
    if not issuer.moex_bonds:
        notes.append("облигации эмитента на Мосбирже не найдены")
    if not issuer.issues:
        notes.append("выпуски ЦФА эмитента не найдены")
    if audit is None:
        notes.append(audit_note or "ИИ-аудит финансового отчёта не сформирован")
    if company_profile.status == "missing" and company_profile.reason:
        notes.append(f"справка о компании отсутствует: {company_profile.reason}")
    elif company_profile.status == "unavailable" and company_profile.reason:
        notes.append(f"справка о компании недоступна: {company_profile.reason}")
    return tuple(notes)


async def build_issuer_dossier(
    session: AsyncSession,
    *,
    inn: str | None = None,
    issuer_id: int | None = None,
    settings: Settings | None = None,
    storage: FileStorage | None = None,
    profile_client: CompanyProfileClient | None = None,
    allow_public_fetch: bool = True,
    refresh_profile: bool = False,
    as_of: date | None = None,
) -> IssuerDossier | None:
    """Собрать полное досье эмитента (``None`` — эмитент не найден).

    ``allow_public_fetch`` разрешает один поход в публичный источник, если
    справки нет в загруженных отчётах и кэше. В CI сеть отключена настройками.
    """
    issuer = await _load_issuer(session, inn=inn, issuer_id=issuer_id)
    if issuer is None:
        return None
    today = as_of or moscow_today()
    bank_metrics = await load_issuer_bank_metrics(session, issuer.inn)
    litigation = await load_issuer_latest_litigation(session, issuer.inn)
    scoring = score_issuer(
        issuer_profile(
            issuer,
            reference_date=today,
            bank_metrics=bank_metrics[0] if bank_metrics else None,
            litigation=litigation,
        )
    )

    issues_sorted = sorted(
        issuer.issues, key=lambda item: (item.maturity_date is None, item.maturity_date or date.min)
    )
    metrics = await _load_metrics(session, [issue.id for issue in issues_sorted])
    all_dossier_issues = tuple(
        _dossier_issue(issue, metrics.get(issue.id)) for issue in issues_sorted
    )
    # Сводка считается по **всем** выпускам (до лимита детального списка):
    # LLM должна видеть масштаб программы, а не только первые 60 карточек.
    issues_summary = summarize_issues(all_dossier_issues, as_of=today)
    dossier_issues = all_dossier_issues[:MAX_DOSSIER_ISSUES]
    context = await load_market_context(session, as_of=today)
    dossier_bonds = _dossier_bonds(issuer.moex_bonds, context.ofz_curve, as_of=today)
    gspread = compute_issuer_gspread(
        [bond_candidate(bond) for bond in issuer.moex_bonds],
        context.ofz_curve,
        as_of=today,
        key_rate_percent=context.key_rate_percent,
    )
    moex_gspread_bps = gspread.gspread_bps if gspread is not None else issuer.moex_bond_gspread_bps
    moex_bond_count = gspread.bond_count if gspread is not None else issuer.moex_bond_count

    profile_decision = await _ensure_company_profile(
        session,
        issuer,
        settings=settings,
        storage=storage,
        client=profile_client,
        allow_public_fetch=allow_public_fetch,
        refresh=refresh_profile,
    )
    audit, audit_note = await _load_audit(session, issuer.id)

    spiral_codes = {signal.code for signal in scoring.debt_spiral.signals}
    spiral_codes.update({"debt_spiral_combination", "debt_spiral_routine_funding"})
    signal_facts = tuple(
        DossierFact(
            code=factor.code,
            severity=factor.severity,
            title=factor.title,
            detail=factor.detail,
            source="detector",
            params=factor.params or {},
        )
        for factor in scoring.factors
        if factor.code in spiral_codes
    )
    market_facts = _market_facts(
        moex_gspread_bps=moex_gspread_bps,
        moex_bond_count=moex_bond_count,
        bonds=dossier_bonds,
        secids=() if gspread is None else gspread.secids,
    )
    facts = merge_facts(signal_facts, market_facts, _audit_facts(audit))[:MAX_DOSSIER_FACTS]
    extra_notes = list(profile_decision.notes)
    if len(issuer.issues) > MAX_DOSSIER_ISSUES:
        extra_notes.append(
            f"в досье включены первые {MAX_DOSSIER_ISSUES} из {len(issuer.issues)} выпусков"
        )
    if len(issuer.moex_bonds) > MAX_DOSSIER_BONDS:
        extra_notes.append(
            f"в досье включены первые {MAX_DOSSIER_BONDS} из "
            f"{len(issuer.moex_bonds)} облигаций MOEX"
        )
    notes = _dossier_notes(
        issuer,
        company_profile=profile_decision.section,
        audit=audit,
        audit_note=audit_note,
        extra=tuple(extra_notes),
    )
    return IssuerDossier(
        issuer_id=issuer.id,
        inn=issuer.inn,
        name=issuer.name,
        short_name=issuer.short_name,
        ogrn=issuer.ogrn,
        company_profile=profile_decision.section,
        ratings=_dossier_ratings(issuer),
        financials=tuple(financial_year(item) for item in issuer.financials),
        ratios=scoring.ratios,
        issues=dossier_issues,
        issues_summary=issues_summary,
        moex_bonds=dossier_bonds,
        moex_gspread_bps=moex_gspread_bps,
        moex_bond_count=moex_bond_count,
        facts=facts,
        risk_level=scoring.level,
        risk_score=scoring.score,
        risk_factors=scoring.factors,
        audit=audit,
        notes=notes,
        generated_at=now_utc(),
    )


async def fetch_issuer_dossier(
    session: AsyncSession,
    inn: str,
    *,
    settings: Settings | None = None,
    storage: FileStorage | None = None,
    profile_client: CompanyProfileClient | None = None,
    refresh_profile: bool = False,
    allow_public_fetch: bool = False,
    as_of: date | None = None,
) -> IssuerDossier | None:
    """Прочитать досье по ИНН (по умолчанию — без сети, только кэш справки)."""
    return await build_issuer_dossier(
        session,
        inn=inn,
        settings=settings,
        storage=storage,
        profile_client=profile_client,
        allow_public_fetch=allow_public_fetch,
        refresh_profile=refresh_profile,
        as_of=as_of,
    )
