"""CLI-пересчёт материализованных метрик без сетевых запросов.

Запуск: ``uv run python -m scripts.recompute`` (или
``./scripts/dev.ps1 recompute``).

Используется, когда данные в БД изменились (правка графиков, ручная
нормализация), а внешние источники трогать не нужно.
"""

from __future__ import annotations

import asyncio

import structlog

from core.config import Settings, get_settings
from core.logging import configure_logging
from db.session import create_engine, create_session_factory, session_scope
from services.metrics import MetricsRecomputeReport, recompute_metrics

logger = structlog.get_logger(__name__)


async def run_recompute(settings: Settings | None = None) -> MetricsRecomputeReport:
    """Пересчитать `issue_metrics` по текущим данным БД."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    try:
        async with session_scope(create_session_factory(engine)) as session:
            report = await recompute_metrics(session)
    finally:
        await engine.dispose()
    return report


def main() -> None:
    """CLI: пересчёт метрик с печатью отчёта."""
    report = asyncio.run(run_recompute())
    print("Пересчёт метрик DFA Analyzer завершён:")
    print(f"  - дата расчёта: {report.as_of}")
    print(f"  - ключевая ставка ЦБ: {report.key_rate_percent}%")
    print(f"  - кривая ОФЗ: {report.curve_date}, точек {report.curve_points}")
    print(
        f"  - выпусков: {report.issues_total}, метрик записано {report.metrics_written}, "
        f"пропущено {report.issues_skipped}"
    )


if __name__ == "__main__":
    main()
