"""CLI: полное досье эмитента и (опционально) ИИ-отчёт по его выпуску.

Запуск (из `backend/`)::

    uv run python -m scripts.issuer_dossier --inn 7710140679,7703104630
    uv run python -m scripts.issuer_dossier --inn 7703104630 --report
    uv run python -m scripts.issuer_dossier --inn 7703104630 --report --force
    uv run python -m scripts.issuer_dossier --inn 7703104630 --no-public

Досье собирает справку/историю компании (PDF эмитента или публичный источник с
кэшем), выпуски ЦФА, финансы, аудит, рейтинги, облигации MOEX и наблюдаемые
факты. `--report` дополнительно генерирует отчёт `qwen2.5:14b` по первому
активному выпуску и печатает время генерации/признак кэша.
"""

from __future__ import annotations

import argparse
import asyncio
import time

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.storage import get_file_storage
from core.time import moscow_today
from db.models.issue import DfaIssue
from db.session import create_engine, create_session_factory, session_scope
from domain.dossier import IssuerDossier
from domain.types import ExtractionStatus
from services.analyst import generate_issue_report, read_issue_report
from services.dossier import build_issuer_dossier


def _print_dossier(dossier: IssuerDossier) -> None:
    """Напечатать досье компактными секциями."""
    print("=" * 80)
    print(f"{dossier.name} (ИНН {dossier.inn}, ОГРН {dossier.ogrn or 'н/д'})")
    print(f"риск: {dossier.risk_level.value} ({dossier.risk_score}/100)")
    profile = dossier.company_profile
    print(f"справка о компании: {profile.status} / источник {profile.source}")
    if profile.summary:
        print(f"  {profile.summary[:400]}")
    if profile.reason:
        print(f"  причина: {profile.reason}")
    ratings = ", ".join(
        f"{item.rating} ({item.agency}, {item.outlook or 'без прогноза'})"
        for item in dossier.ratings
    )
    print(f"рейтинги: {ratings or 'нет'}")
    years = ", ".join(str(item.year) for item in dossier.financials)
    print(f"финансовые годы: {years or 'нет'}")
    print(f"выпуски ЦФА: {len(dossier.issues)}")
    gspread = "н/д" if dossier.moex_gspread_bps is None else f"{dossier.moex_gspread_bps:.0f} б.п."
    print(f"облигации MOEX: {len(dossier.moex_bonds)}, G-spread: {gspread}")
    for bond in dossier.moex_bonds[:12]:
        spread = "н/д" if bond.spread_to_ofz_bps is None else f"{bond.spread_to_ofz_bps:.0f}"
        print(
            f"  - {bond.secid}: YTM {bond.ytm_percent:.2f}%, погашение {bond.maturity_date}, "
            f"ликвидность {bond.liquidity_tier.value}, спред {spread} б.п., "
            f"сделок {bond.num_trades or 0}"
        )
    print(f"факты: {len(dossier.facts)}")
    for fact in dossier.facts[:12]:
        print(f"  - [{fact.severity.value}] {fact.code}: {fact.detail}")
    if dossier.audit is not None:
        print(f"аудит: {dossier.audit.risk_level}, красных флагов {len(dossier.audit.red_flags)}")
        for flag in dossier.audit.red_flags[:5]:
            print(f"  - {flag}")
    if dossier.notes:
        print("пробелы в данных:")
        for note in dossier.notes:
            print(f"  - {note}")


async def _first_active_issue_id(session: AsyncSession, inn: str) -> int | None:
    """Ближайший действующий разобранный выпуск эмитента (для отчёта)."""
    today = moscow_today()
    statement = (
        select(DfaIssue.id)
        .where(
            DfaIssue.issuer_inn == inn,
            DfaIssue.extraction_status == ExtractionStatus.COMPLETE,
            DfaIssue.maturity_date.is_not(None),
            DfaIssue.maturity_date >= today,
        )
        .order_by(DfaIssue.maturity_date.asc(), DfaIssue.id.desc())
        .limit(1)
    )
    issue_id = await session.scalar(statement)
    if issue_id is not None:
        return issue_id
    fallback = (
        select(DfaIssue.id).where(DfaIssue.issuer_inn == inn).order_by(DfaIssue.id.desc()).limit(1)
    )
    return await session.scalar(fallback)


async def run(
    settings: Settings,
    *,
    inns: list[str],
    report: bool,
    force: bool,
    refresh_profile: bool,
    allow_public_fetch: bool,
) -> None:
    """Собрать досье (и при необходимости отчёт) для списка ИНН."""
    storage = get_file_storage(settings)
    engine = create_engine(settings)
    try:
        async with session_scope(create_session_factory(engine)) as session:
            for inn in inns:
                dossier = await build_issuer_dossier(
                    session,
                    inn=inn,
                    settings=settings,
                    storage=storage,
                    allow_public_fetch=allow_public_fetch,
                    refresh_profile=refresh_profile,
                )
                if dossier is None:
                    print(f"Эмитент с ИНН {inn} не найден")
                    continue
                _print_dossier(dossier)
                if not report:
                    continue
                issue_id = await _first_active_issue_id(session, inn)
                if issue_id is None:
                    print("нет выпусков для отчёта")
                    continue
                started = time.perf_counter()
                view = await generate_issue_report(
                    session,
                    settings,
                    issue_id,
                    force=force,
                    storage=storage,
                    refresh_profile=refresh_profile,
                )
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                if view is None or view.report is None:
                    print("отчёт не сформирован")
                    continue
                result = view.report
                content = result.content
                print("-" * 80)
                print(
                    f"ИИ-отчёт по выпуску {view.external_id}: {content.verdict} — "
                    f"{content.verdict_label}"
                )
                print(f"  {content.summary}")
                for item in content.pros:
                    print(f"  + {item}")
                for item in content.red_flags:
                    print(f"  ! {item}")
                print(
                    f"  источник={result.source}, модель={result.model_name}, "
                    f"prompt={result.prompt_version}, generation_ms={result.generation_ms}, "
                    f"cached={result.cached}, is_stale={view.is_stale}, "
                    f"wall_ms={elapsed_ms}, fallback={result.fallback_reason}"
                )
                cached = await read_issue_report(session, issue_id)
                if cached is not None and cached.report is not None:
                    print(
                        f"  кэш: cached={cached.report.cached}, is_stale={cached.is_stale}, "
                        f"input_hash={cached.input_hash[:12]}…"
                    )
    finally:
        await engine.dispose()


def main() -> None:
    """CLI-точка входа."""
    parser = argparse.ArgumentParser(description="Досье эмитента и ИИ-отчёт")
    parser.add_argument("--inn", required=True, help="ИНН через запятую")
    parser.add_argument("--report", action="store_true", help="Сгенерировать ИИ-отчёт")
    parser.add_argument("--force", action="store_true", help="Перегенерировать отчёт")
    parser.add_argument("--refresh-profile", action="store_true", help="Обновить справку")
    parser.add_argument("--no-public", action="store_true", help="Не обращаться в сеть")
    args = parser.parse_args()
    app_settings = get_settings()
    configure_logging(app_settings)
    inns = [item.strip() for item in args.inn.split(",") if item.strip()]
    asyncio.run(
        run(
            app_settings,
            inns=inns,
            report=args.report,
            force=args.force,
            refresh_profile=args.refresh_profile,
            allow_public_fetch=not args.no_public,
        )
    )


if __name__ == "__main__":
    main()
