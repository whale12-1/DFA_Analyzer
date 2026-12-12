"""CLI: пакетная генерация аналитических отчётов по выпускам ЦФА (Ollama / fallback).

Запуск (из `backend/`):

``uv run python -m scripts.issue_reports --limit 10``
``uv run python -m scripts.issue_reports --limit 0 --force --no-llm``

В `issue_reports` пишутся только успешные ответы Ollama: повторный прогон по
неизменным фактам читает кэш и модель не вызывает, а fallback-отчёты (нет
Ollama, битый JSON, ``--no-llm``) каждый раз считаются заново и не кэшируются.
``--force`` — перегенерация с перезаписью сохранённого отчёта (upsert).
"""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass

import structlog
from sqlalchemy import select

from core.config import Settings, get_settings
from core.logging import configure_logging
from db.models.issue import DfaIssue
from db.session import create_engine, create_session_factory, session_scope
from domain.types import ExtractionStatus
from services.analyst import generate_issue_report

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ReportBatchResult:
    """Итог пакетной генерации отчётов (для консоли и логов)."""

    issues_total: int
    generated: int
    cached: int
    failed: int

    def as_lines(self) -> list[str]:
        """Человекочитаемая строка отчёта для консоли."""
        return [
            f"выпусков: {self.issues_total}, сгенерировано: {self.generated}, "
            f"из кэша: {self.cached}, ошибок: {self.failed}"
        ]


async def run_reports(
    settings: Settings | None = None,
    *,
    limit: int = 15,
    force: bool = False,
    use_llm: bool = True,
    only_complete: bool = True,
) -> ReportBatchResult:
    """Сгенерировать отчёты для выпусков (``limit=0`` — все подходящие)."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    issue_ids: list[int] = []
    generated = 0
    cached = 0
    failed = 0
    try:
        async with session_scope(create_session_factory(engine)) as session:
            statement = select(DfaIssue.id).order_by(DfaIssue.id)
            if only_complete:
                statement = statement.where(DfaIssue.extraction_status == ExtractionStatus.COMPLETE)
            if limit > 0:
                statement = statement.limit(limit)
            issue_ids = list((await session.scalars(statement)).all())
            for issue_id in issue_ids:
                try:
                    report = await generate_issue_report(
                        session,
                        app_settings,
                        issue_id,
                        use_llm=use_llm,
                        force=force,
                    )
                except Exception:
                    failed += 1
                    logger.exception("issue_report_failed", issue_id=issue_id)
                    await session.rollback()
                    continue
                if report is None or report.report is None:
                    failed += 1
                elif report.report.cached:
                    cached += 1
                else:
                    generated += 1
    finally:
        await engine.dispose()
    return ReportBatchResult(
        issues_total=len(issue_ids),
        generated=generated,
        cached=cached,
        failed=failed,
    )


def main() -> None:
    """CLI: пакетная генерация отчётов с печатью итога."""
    parser = argparse.ArgumentParser(
        description="Генерация аналитических отчётов по выпускам ЦФА (Ollama / fallback)"
    )
    parser.add_argument("--limit", type=int, default=15, help="Выпусков за прогон (0 — все)")
    parser.add_argument("--force", action="store_true", help="Перегенерировать, игнорируя кэш")
    parser.add_argument(
        "--no-llm", action="store_true", help="Только детерминированные отчёты без Ollama"
    )
    parser.add_argument(
        "--all-statuses",
        action="store_true",
        help="Включая выпуски без полного разбора PDF (needs_extraction и др.)",
    )
    args = parser.parse_args()
    report = asyncio.run(
        run_reports(
            limit=args.limit,
            force=args.force,
            use_llm=not args.no_llm,
            only_complete=not args.all_statuses,
        )
    )
    print("Генерация аналитических отчётов завершена:")
    for line in report.as_lines():
        print(f"  - {line}")


if __name__ == "__main__":
    main()
