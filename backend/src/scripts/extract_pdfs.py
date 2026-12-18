"""CLI-разбор PDF «Решений о выпуске» (локально, без сети и LLM).

Запуск: ``uv run python -m scripts.extract_pdfs --limit 0``
(или ``./scripts/dev.ps1 extract-pdfs -Limit 0``);
``--source spbexchange,vtb`` ограничивает прогон конкретными площадками.

Порядок шагов (каждый — отдельная транзакция и строка ``sync_runs``):

1. **pdf_extraction** — детерминированный экстрактор PyMuPDF по каждому
   выпуску с сохранённым документом: параметры, ИНН эмитента, юридические
   оговорки с цитатами → ``dfa_issues``/``issuers``/``cashflows``;
2. **metrics** — пересчёт материализованных метрик (после разбора PDF
   выпуски ``complete`` получают доходность и спреды).

Сетевых запросов нет: MOEX-бенчмарки берутся из уже загруженных ``moex_bonds``
по ИНН эмитента, поэтому ``extract-pdfs`` можно запускать офлайн.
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
from db.session import create_engine, create_session_factory
from domain.types import ExtractionStatus, MarketSource
from extraction.service import ExtractionReport, extract_pending_documents
from extraction.templates import ois_names_for_slugs
from ingestion.runs import SyncStepResult, run_sync_step
from services.metrics import recompute_metrics

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ExtractPdfsReport:
    """Итог прогона разбора PDF."""

    steps: tuple[SyncStepResult, ...]
    extraction: ExtractionReport
    metrics_written: int

    @property
    def ok(self) -> bool:
        """Все шаги завершились успешно."""
        return all(step.ok for step in self.steps)

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines = list(self.extraction.as_lines())
        lines.append(f"метрики выпусков пересчитаны: {self.metrics_written}")
        for step in self.steps:
            status = "ok" if step.ok else "FAILED"
            detail = f" - {step.error_message}" if step.error_message else ""
            lines.append(f"  [{status}] {step.source}: записей {step.records_processed}{detail}")
        return lines


def parse_status_filter(value: str | None) -> tuple[ExtractionStatus, ...] | None:
    """Разобрать ``--status needs_review,needs_extraction`` в кортеж статусов."""
    if value is None or not value.strip():
        return None
    allowed = {status.value: status for status in ExtractionStatus}
    parsed: list[ExtractionStatus] = []
    for raw in value.split(","):
        token = raw.strip().lower()
        if not token:
            continue
        status = allowed.get(token)
        if status is None:
            valid = ", ".join(sorted(allowed))
            msg = f"неизвестный статус {token!r}; допустимы: {valid}"
            raise ValueError(msg)
        if status not in parsed:
            parsed.append(status)
    return tuple(parsed) or None


async def run_extract_pdfs(
    settings: Settings | None = None,
    *,
    limit: int = 0,
    force: bool = False,
    sources: str | None = None,
    statuses: str | None = None,
) -> ExtractPdfsReport:
    """Разобрать PDF выпусков и пересчитать метрики.

    :param sources: слаги площадок через запятую (``spbexchange,vtb``) —
        точечный прогон только по ним.
    :param statuses: статусы извлечения через запятую (``needs_review``) —
        точечный переразбор (например вместе с ``force=True`` в Фазе 2).
    """
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    ois_names = ois_names_for_slugs(sources) if sources else None
    parsed_statuses = parse_status_filter(statuses)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    storage: FileStorage = get_file_storage(app_settings)
    reports: list[ExtractionReport] = []
    details: dict[str, int] = {"metrics_written": 0}
    steps: list[SyncStepResult] = []

    async def extract(session: AsyncSession) -> int:
        """Шаг разбора PDF: все выпуски с документом, которым нужен разбор."""
        report = await extract_pending_documents(
            session,
            storage,
            assumed_key_rate_percent=app_settings.assumed_key_rate_percent,
            limit=limit,
            force=force,
            ois_names=ois_names,
            statuses=parsed_statuses,
        )
        reports.append(report)
        return report.processed

    async def recompute(session: AsyncSession) -> int:
        """Шаг пересчёта материализованных метрик."""
        metrics = await recompute_metrics(session)
        details["metrics_written"] = metrics.metrics_written
        return metrics.metrics_written

    try:
        steps.append(
            await run_sync_step(factory, source=MarketSource.PDF_EXTRACTION, action=extract)
        )
        steps.append(await run_sync_step(factory, source=MarketSource.METRICS, action=recompute))
    finally:
        await engine.dispose()

    report = ExtractPdfsReport(
        steps=tuple(steps),
        extraction=reports[0] if reports else ExtractionReport(),
        metrics_written=details["metrics_written"],
    )
    logger.info("extract_pdfs_finished", ok=report.ok, limit=limit, force=force)
    return report


def main() -> None:
    """CLI: разбор PDF с печатью отчёта."""
    parser = argparse.ArgumentParser(description="Разбор PDF «Решений о выпуске» (DFA Analyzer)")
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Сколько выпусков разобрать за прогон (0 — без ограничения)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help=(
            "Принудительно разбирать выпуски с документом вне зависимости от "
            "extracted_document_sha256 и extractor_version (можно сочетать с --status/--source)"
        ),
    )
    parser.add_argument(
        "--status",
        default=None,
        help=(
            "Фильтр по статусу извлечения через запятую "
            "(complete, needs_extraction, needs_review, failed)"
        ),
    )
    parser.add_argument(
        "--source",
        default=None,
        help=(
            "Слаги площадок через запятую (tokeon, cfahub, spbexchange, vtb, atomyze, "
            "uralsib, vtbcapital, lighthouse, mrz, madrigal, sber, atoken, gazprombank, "
            "rostatus, masterchain, efbank, sputnik); по умолчанию — все выпуски с документом"
        ),
    )
    args = parser.parse_args()
    try:
        report = asyncio.run(
            run_extract_pdfs(
                limit=max(0, args.limit),
                force=args.force,
                sources=args.source,
                statuses=args.status,
            )
        )
    except ValueError as exc:
        raise SystemExit(f"Ошибка аргументов: {exc}") from exc
    print("Разбор PDF «Решений о выпуске» DFA Analyzer:")
    for line in report.as_lines():
        print(f"  - {line}")
    if not report.ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
