"""CLI-синхронизация кредитных рейтингов эмитентов (АКРА, Эксперт РА).

Запуск: ``uv run python -m scripts.sync_ratings --limit 0``
(или ``./scripts/dev.ps1 sync-ratings -Limit 0``).

Что делает прогон:

1. берёт живых эмитентов (`issuers.is_demo = false`) с валидным ИНН;
2. по каждому ИНН ищет рейтинг в реестрах АКРА и Эксперт РА (поиск, разбор,
   снимок ответа в контур Raw);
3. идемпотентно пишет результат в `issuer_ratings` по ключу
   `(issuer_inn, agency)`;
4. каждое агентство — отдельный шаг `sync_runs` (`ratings_acra`,
   `ratings_raexpert`): падение одного источника не откатывает данные другого.

Ошибка по одному эмитенту не валит прогон — она попадает в отчёт, остальные
эмитенты обрабатываются дальше.
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.storage import FileStorage, get_file_storage
from db.session import create_engine, create_session_factory, session_scope
from domain.types import MarketSource
from ingestion.http import MarketHttpClient
from ingestion.ratings.base import AGENCY_ACRA, AGENCY_RAEXPERT, ratings_http_settings
from ingestion.ratings.sync import (
    DEFAULT_SOURCES,
    RatingSyncReport,
    parse_sources,
    sync_acra,
    sync_raexpert,
)
from ingestion.runs import SyncStepResult, run_sync_step
from services.risks import RiskRecomputeReport, recompute_risks

logger = structlog.get_logger(__name__)

#: Сколько эмитентов обрабатывать за прогон (``0`` — все).
DEFAULT_LIMIT = 0


@dataclass(frozen=True, slots=True)
class SyncRatingsReport:
    """Итог прогона синхронизации рейтингов."""

    steps: tuple[SyncStepResult, ...]
    ratings: tuple[RatingSyncReport, ...]
    risks: RiskRecomputeReport | None = None

    @property
    def ok(self) -> bool:
        """Все шаги синхронизации успешны."""
        return all(step.ok for step in self.steps)

    @property
    def records_processed(self) -> int:
        """Сколько рейтингов записано за прогон."""
        return sum(report.records_processed for report in self.ratings)

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines: list[str] = []
        for report in self.ratings:
            lines.extend(report.as_lines())
        for step in self.steps:
            status = "ok" if step.ok else "FAILED"
            detail = f" - {step.error_message}" if step.error_message else ""
            lines.append(f"  [{status}] {step.source}: записей {step.records_processed}{detail}")
        if self.risks is not None:
            lines.extend(self.risks.as_lines())
        return lines


async def run_sync_ratings(
    settings: Settings | None = None,
    *,
    limit: int = DEFAULT_LIMIT,
    sources: tuple[str, ...] = DEFAULT_SOURCES,
) -> SyncRatingsReport:
    """Синхронизировать рейтинги живых эмитентов по выбранным агентствам."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    storage: FileStorage = get_file_storage(app_settings)
    client = MarketHttpClient(ratings_http_settings(app_settings))
    reports: list[RatingSyncReport] = []
    pause = app_settings.ratings_request_pause_seconds

    async def acra_step(session: AsyncSession) -> int:
        """Шаг АКРА: поиск по ИНН и запись рейтингов."""
        report = await sync_acra(
            session,
            storage,
            client=client,
            limit=limit,
            request_pause_seconds=pause,
        )
        reports.append(report)
        return report.records_processed

    async def raexpert_step(session: AsyncSession) -> int:
        """Шаг Эксперт РА: поиск по названию, принятие по ИНН из карточки."""
        report = await sync_raexpert(
            session,
            storage,
            client=client,
            limit=limit,
            request_pause_seconds=pause,
        )
        reports.append(report)
        return report.records_processed

    steps: list[SyncStepResult] = []
    risks: RiskRecomputeReport | None = None
    try:
        async with client:
            for agency in parse_sources(sources):
                if agency == AGENCY_ACRA:
                    steps.append(
                        await run_sync_step(
                            factory, source=MarketSource.RATINGS_ACRA, action=acra_step
                        )
                    )
                elif agency == AGENCY_RAEXPERT:
                    steps.append(
                        await run_sync_step(
                            factory, source=MarketSource.RATINGS_RAEXPERT, action=raexpert_step
                        )
                    )
        # Свежие рейтинги сразу влияют на «светофор»: пересчитываем риски,
        # чтобы `issuers.risk_level` не отставал от реестров агентств.
        if any(step.records_processed > 0 for step in steps):
            async with session_scope(factory) as session:
                risks = await recompute_risks(session)
    finally:
        await engine.dispose()

    report = SyncRatingsReport(steps=tuple(steps), ratings=tuple(reports), risks=risks)
    logger.info(
        "sync_ratings_finished",
        ok=report.ok,
        limit=limit,
        sources=list(sources),
        records=report.records_processed,
        risks_recomputed=risks is not None,
    )
    return report


def main() -> None:
    """CLI: синхронизация рейтингов с печатью отчёта."""
    parser = argparse.ArgumentParser(
        description="Синхронизация кредитных рейтингов эмитентов (АКРА, Эксперт РА)"
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"Сколько эмитентов обрабатывать (0 — все, по умолчанию {DEFAULT_LIMIT})",
    )
    parser.add_argument(
        "--source",
        default="",
        help="Агентства через запятую: acra,raexpert (по умолчанию оба)",
    )
    args = parser.parse_args()
    sources = parse_sources(args.source or None)
    report = asyncio.run(run_sync_ratings(limit=max(0, args.limit), sources=sources))
    print("Синхронизация кредитных рейтингов DFA Analyzer:")
    for line in report.as_lines():
        print(f"  - {line}")
    if not report.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
