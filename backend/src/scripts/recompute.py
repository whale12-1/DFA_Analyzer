"""CLI-пересчёт материализованных метрик и рисков эмитентов без сетевых запросов.

Запуск: ``uv run python -m scripts.recompute`` (или
``./scripts/dev.ps1 recompute``).

Пересчитываются три материализованные величины:

1. ``issuers.moex_bond_gspread_bps`` — медианный G-spread биржевых облигаций
   эмитента к кривой ОФЗ (`services.market_risk.recompute_issuer_gspreads`);
2. ``issue_metrics`` — XIRR, G-spread к ОФЗ и премия к MOEX по актуальным
   рыночным данным (`services.metrics.recompute_metrics`);
3. ``issuers.risk_level`` / ``issuers.risk_reasons`` — объяснимый «светофор» по
   БФО ГИР БО, выпускам ЦФА и рыночному G-spread (`services.risks.recompute_risks`).

Используется, когда данные в БД изменились (правка графиков, ручная
нормализация), а внешние источники трогать не нужно.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

import structlog

from core.config import Settings, get_settings
from core.logging import configure_logging
from db.session import create_engine, create_session_factory, session_scope
from services.market_risk import IssuerGSpreadReport, recompute_issuer_gspreads
from services.metrics import MetricsRecomputeReport, recompute_metrics
from services.risks import RiskRecomputeReport, recompute_risks

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RecomputeReport:
    """Итог полного пересчёта без сети: G-spread, метрики выпусков, риски."""

    gspreads: IssuerGSpreadReport
    metrics: MetricsRecomputeReport
    risks: RiskRecomputeReport


async def run_recompute(settings: Settings | None = None) -> RecomputeReport:
    """Пересчитать рыночные спреды, `issue_metrics` и риски по данным БД."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    try:
        async with session_scope(create_session_factory(engine)) as session:
            gspreads = await recompute_issuer_gspreads(session)
            metrics = await recompute_metrics(session)
            risks = await recompute_risks(session)
    finally:
        await engine.dispose()
    return RecomputeReport(gspreads=gspreads, metrics=metrics, risks=risks)


def main() -> None:
    """CLI: пересчёт спредов, метрик и рисков с печатью отчёта."""
    report = asyncio.run(run_recompute())
    metrics = report.metrics
    print("Пересчёт DFA Analyzer завершён:")
    print(f"  - дата расчёта: {metrics.as_of}")
    for line in report.gspreads.as_lines():
        print(f"  - {line}")
    print(f"  - ключевая ставка ЦБ: {metrics.key_rate_percent}%")
    print(f"  - кривая ОФЗ: {metrics.curve_date}, точек {metrics.curve_points}")
    print(
        f"  - выпусков: {metrics.issues_total}, метрик записано {metrics.metrics_written}, "
        f"пропущено {metrics.issues_skipped}"
    )
    for line in report.risks.as_lines():
        print(f"  - {line}")


if __name__ == "__main__":
    main()
