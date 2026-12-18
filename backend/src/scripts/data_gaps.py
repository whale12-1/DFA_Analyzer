"""CLI-аудит пробелов данных: кто из эмитентов и выпусков обделён обогащением.

Запуск: ``uv run python -m scripts.data_gaps`` (только чтение, ничего не пишет).

Отчёт отвечает на вопрос «что ещё не подтянуто» до и после добора:

* сколько живых эмитентов без годовой БФО ГИР БО — с разбивкой по типу
  эмитента (`bank` / `spv` / `leasing` / `corporate`: банк и SPV не сдают БФО в
  ГИР БО, это не пробел конвейера);
* сколько эмитентов без кредитного рейтинга (хотя бы одного агентства);
* сколько выпусков без ИНН (всего и добранных из агрегатора `цфа.рф`), какие
  наименования эмитентов чаще всего остаются без пары;
* распределение ``issue_metrics.metrics_skip_reason`` (``needs_extraction`` /
  ``needs_review`` / ``missing_benchmark`` / ``matured``);
* полнота по площадкам ОИС: выпуски без ИНН, без разбора PDF и без метрик.

Модуль ничего не меняет в БД: это срез состояния для планирования добора.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import date

import structlog
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import get_settings
from core.logging import configure_logging
from core.time import moscow_today
from db.models.issue import DfaIssue
from db.models.issuer import Issuer, IssuerFinancial
from db.models.metrics import IssueMetrics
from db.models.rating import IssuerRating
from db.session import create_engine, create_session_factory, session_scope
from domain.issuer_kind import IssuerKind, classify_issuer
from domain.types import ExtractionStatus, InstrumentKind
from ingestion.issuer_linking import load_unlinked_issuer_names

logger = structlog.get_logger(__name__)

#: Префикс выпусков, добранных из агрегатора `цфа.рф` (не из официального ОИС).
CFARF_EXTERNAL_ID_PREFIX = "CFARF-"
#: Причина «пропуска», когда метрики рассчитаны (строка есть, ``skip = NULL``).
METRICS_COMPUTED = "computed"
#: Сколько наименований без ИНН печатать в консольном отчёте по умолчанию.
DEFAULT_TOP = 10


@dataclass(frozen=True, slots=True)
class IssuerGap:
    """Эмитент без годовой БФО ГИР БО."""

    inn: str
    name: str
    kind: IssuerKind
    issues: int
    ratings: int

    def as_line(self) -> str:
        """Строка отчёта: ИНН, тип эмитента, имя, число выпусков и рейтингов."""
        return (
            f"{self.inn} [{self.kind.value:<9}] {self.name[:60]:<60} "
            f"выпусков {self.issues:>4}, рейтингов {self.ratings}"
        )


@dataclass(frozen=True, slots=True)
class UnlinkedNameGap:
    """Наименование эмитента в выпусках без ИНН и число таких выпусков."""

    issuer_name: str
    issues: int


@dataclass(frozen=True, slots=True)
class OisGap:
    """Полнота обогащения по одной площадке ОИС."""

    ois_name: str
    issues: int
    without_inn: int
    needs_extraction: int
    needs_review: int
    with_metrics: int
    missing_benchmark: int
    matured: int

    def as_line(self) -> str:
        """Строка таблицы по площадке."""
        return (
            f"{self.ois_name:<24} | {self.issues:>5} | {self.without_inn:>5} | "
            f"{self.needs_extraction:>5} | {self.needs_review:>4} | "
            f"{self.with_metrics:>5} | {self.missing_benchmark:>5} | {self.matured:>5}"
        )


@dataclass(frozen=True, slots=True)
class DataGapsReport:
    """Срез пробелов данных на дату ``as_of`` (только чтение)."""

    as_of: date
    live_issuers: int
    issuers_with_financials: int
    issuers_with_ratings: int
    issuers_without_financials: tuple[IssuerGap, ...]
    issues_total: int
    issues_without_inn: int
    issues_without_inn_cfarf: int
    unlinked_names: tuple[UnlinkedNameGap, ...]
    skip_reasons: tuple[tuple[str, int], ...]
    ois_gaps: tuple[OisGap, ...]
    unavailable_by_reason: tuple[tuple[str, int], ...] = ()
    non_debt_by_kind: tuple[tuple[str, int], ...] = ()
    actionable_needs_extraction: int = 0
    actionable_needs_review: int = 0

    @property
    def financials_by_kind(self) -> dict[str, int]:
        """Эмитенты без БФО по типу эмитента (``kind`` → количество)."""
        return dict(Counter(gap.kind.value for gap in self.issuers_without_financials))

    @property
    def skip_reason_map(self) -> dict[str, int]:
        """Распределение ``metrics_skip_reason`` в виде словаря."""
        return dict(self.skip_reasons)

    def as_lines(self, *, top: int = DEFAULT_TOP) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        computed = self.skip_reason_map.get(METRICS_COMPUTED, 0)
        by_kind = ", ".join(
            f"{kind} {count}" for kind, count in sorted(self.financials_by_kind.items())
        )
        skipped = ", ".join(
            f"{reason} {count}" for reason, count in self.skip_reasons if reason != METRICS_COMPUTED
        )
        lines = [
            f"Аудит пробелов данных DFA Analyzer на {self.as_of}",
            (
                f"эмитенты: живых {self.live_issuers}, с БФО ГИР БО "
                f"{self.issuers_with_financials}, без БФО "
                f"{len(self.issuers_without_financials)} ({by_kind or 'нет'}), "
                f"с рейтингом {self.issuers_with_ratings}"
            ),
            (
                f"выпуски: всего {self.issues_total}, без ИНН {self.issues_without_inn} "
                f"(из них цфа.рф {self.issues_without_inn_cfarf})"
            ),
            f"метрики: рассчитаны {computed}, пропуски: {skipped or 'нет'}",
        ]
        if (
            self.actionable_needs_extraction
            or self.actionable_needs_review
            or self.unavailable_by_reason
            or self.non_debt_by_kind
        ):
            lines.append(
                f"реальные пробелы парсера: needs_extraction {self.actionable_needs_extraction}, "
                f"needs_review {self.actionable_needs_review}"
            )
        if self.unavailable_by_reason:
            unavail_total = sum(count for _, count in self.unavailable_by_reason)
            unavail_parts = ", ".join(
                f"{reason} {count}" for reason, count in self.unavailable_by_reason
            )
            lines.append(f"недоступные документы ({unavail_total}): {unavail_parts}")
        if self.non_debt_by_kind:
            non_debt_total = sum(count for _, count in self.non_debt_by_kind)
            non_debt_parts = ", ".join(f"{kind} {count}" for kind, count in self.non_debt_by_kind)
            lines.append(f"недолговые/нестандартные ({non_debt_total}): {non_debt_parts}")
        if self.issuers_without_financials:
            lines.append("")
            lines.append("Эмитенты без годовой БФО ГИР БО:")
            lines.extend(f"  {gap.as_line()}" for gap in self.issuers_without_financials)
        if self.unlinked_names:
            lines.append("")
            lines.append(f"Топ-{top} наименований эмитентов без ИНН:")
            lines.extend(
                f"  {gap.issues:>5} выпусков — {gap.issuer_name}"
                for gap in self.unlinked_names[: max(0, top)]
            )
        if self.ois_gaps:
            lines.append("")
            lines.append(
                f"{'площадка':<24} | {'всего':>5} | {'безИНН':>5} | "
                f"{'needsPdf':>8} | {'needsRev':>8} | {'метрики':>7} | "
                f"{'нетБенчм':>8} | {'погаш':>5}"
            )
            lines.append("-" * 100)
            lines.extend(gap.as_line() for gap in self.ois_gaps)
        return lines


def skip_reason_label(value: object) -> str:
    """Нормализовать ``metrics_skip_reason``: enum → строка, ``NULL`` → «computed»."""
    if value is None:
        return METRICS_COMPUTED
    return str(getattr(value, "value", value))


def _status_label(value: object) -> str:
    """Нормализовать ``extraction_status`` выпуска в строковый код."""
    return str(getattr(value, "value", value))


async def collect_data_gaps(session: AsyncSession, *, as_of: date | None = None) -> DataGapsReport:
    """Снять срез пробелов данных по эмитентам, выпускам и метрикам (только чтение)."""
    live_issuers = int(
        await session.scalar(
            select(func.count()).select_from(Issuer).where(Issuer.is_demo.is_(False))
        )
        or 0
    )
    issuers_with_financials = int(
        await session.scalar(
            select(func.count(func.distinct(IssuerFinancial.issuer_inn)))
            .join(Issuer, Issuer.inn == IssuerFinancial.issuer_inn)
            .where(Issuer.is_demo.is_(False))
        )
        or 0
    )
    issuers_with_ratings = int(
        await session.scalar(
            select(func.count(func.distinct(IssuerRating.issuer_inn)))
            .join(Issuer, Issuer.inn == IssuerRating.issuer_inn)
            .where(Issuer.is_demo.is_(False))
        )
        or 0
    )

    issues_count = (
        select(func.count()).select_from(DfaIssue).where(DfaIssue.issuer_inn == Issuer.inn)
    ).scalar_subquery()
    ratings_count = (
        select(func.count()).select_from(IssuerRating).where(IssuerRating.issuer_inn == Issuer.inn)
    ).scalar_subquery()
    gap_rows = (
        await session.execute(
            select(Issuer.inn, Issuer.name, Issuer.short_name, issues_count, ratings_count)
            .where(Issuer.is_demo.is_(False))
            .where(~Issuer.financials.any())
            .order_by(issues_count.desc(), Issuer.name)
        )
    ).all()
    issuer_gaps = tuple(
        IssuerGap(
            inn=str(row.inn),
            name=row.short_name or str(row.name),
            kind=classify_issuer(
                inn=str(row.inn), name=str(row.name), short_name=row.short_name
            ).kind,
            issues=int(row[3] or 0),
            ratings=int(row[4] or 0),
        )
        for row in gap_rows
    )

    issues_total = int(await session.scalar(select(func.count()).select_from(DfaIssue)) or 0)
    issues_without_inn = int(
        await session.scalar(
            select(func.count()).select_from(DfaIssue).where(DfaIssue.issuer_inn.is_(None))
        )
        or 0
    )
    issues_without_inn_cfarf = int(
        await session.scalar(
            select(func.count())
            .select_from(DfaIssue)
            .where(DfaIssue.issuer_inn.is_(None))
            .where(DfaIssue.external_id.like(f"{CFARF_EXTERNAL_ID_PREFIX}%"))
        )
        or 0
    )
    unlinked_names = tuple(
        UnlinkedNameGap(issuer_name=name, issues=count)
        for name, count in await load_unlinked_issuer_names(session)
    )

    unavailable_rows = (
        await session.execute(
            select(DfaIssue.document_unavailable_reason, func.count())
            .where(DfaIssue.document_unavailable_reason.is_not(None))
            .group_by(DfaIssue.document_unavailable_reason)
        )
    ).all()
    unavailable_by_reason = tuple(
        sorted(
            ((_status_label(reason), int(count)) for reason, count in unavailable_rows),
            key=lambda item: (-item[1], item[0]),
        )
    )
    non_debt_rows = (
        await session.execute(
            select(DfaIssue.instrument_kind, func.count())
            .where(DfaIssue.instrument_kind.is_not(None))
            .where(DfaIssue.instrument_kind != InstrumentKind.DEBT)
            .group_by(DfaIssue.instrument_kind)
        )
    ).all()
    non_debt_by_kind = tuple(
        sorted(
            ((_status_label(kind), int(count)) for kind, count in non_debt_rows),
            key=lambda item: (-item[1], item[0]),
        )
    )
    actionable_needs_extraction = int(
        await session.scalar(
            select(func.count())
            .select_from(DfaIssue)
            .where(DfaIssue.extraction_status == ExtractionStatus.NEEDS_EXTRACTION)
            .where(DfaIssue.document_unavailable_reason.is_(None))
            .where(
                DfaIssue.instrument_kind.is_(None)
                | (DfaIssue.instrument_kind == InstrumentKind.DEBT)
            )
        )
        or 0
    )
    actionable_needs_review = int(
        await session.scalar(
            select(func.count())
            .select_from(DfaIssue)
            .where(DfaIssue.extraction_status == ExtractionStatus.NEEDS_REVIEW)
            .where(DfaIssue.document_unavailable_reason.is_(None))
        )
        or 0
    )

    return DataGapsReport(
        as_of=as_of or moscow_today(),
        live_issuers=live_issuers,
        issuers_with_financials=issuers_with_financials,
        issuers_with_ratings=issuers_with_ratings,
        issuers_without_financials=issuer_gaps,
        issues_total=issues_total,
        issues_without_inn=issues_without_inn,
        issues_without_inn_cfarf=issues_without_inn_cfarf,
        unlinked_names=unlinked_names,
        skip_reasons=await _load_skip_reasons(session),
        ois_gaps=await _load_ois_gaps(session),
        unavailable_by_reason=unavailable_by_reason,
        non_debt_by_kind=non_debt_by_kind,
        actionable_needs_extraction=actionable_needs_extraction,
        actionable_needs_review=actionable_needs_review,
    )


async def _load_skip_reasons(session: AsyncSession) -> tuple[tuple[str, int], ...]:
    """Распределение причин пропуска метрик (``NULL`` — метрики рассчитаны)."""
    rows = (
        await session.execute(
            select(IssueMetrics.metrics_skip_reason, func.count())
            .select_from(IssueMetrics)
            .group_by(IssueMetrics.metrics_skip_reason)
        )
    ).all()
    counts: Counter[str] = Counter()
    for reason, count in rows:
        counts[skip_reason_label(reason)] += int(count)
    return tuple(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


async def _load_ois_gaps(session: AsyncSession) -> tuple[OisGap, ...]:
    """Полнота обогащения по площадкам: выпуски, ИНН, разбор PDF и метрики."""
    totals_rows = (
        await session.execute(select(DfaIssue.ois_name, func.count()).group_by(DfaIssue.ois_name))
    ).all()
    no_inn_rows = (
        await session.execute(
            select(DfaIssue.ois_name, func.count())
            .where(DfaIssue.issuer_inn.is_(None))
            .group_by(DfaIssue.ois_name)
        )
    ).all()
    extraction_rows = (
        await session.execute(
            select(DfaIssue.ois_name, DfaIssue.extraction_status, func.count()).group_by(
                DfaIssue.ois_name, DfaIssue.extraction_status
            )
        )
    ).all()
    metrics_rows = (
        await session.execute(
            select(DfaIssue.ois_name, IssueMetrics.metrics_skip_reason, func.count())
            .select_from(DfaIssue)
            .join(IssueMetrics, IssueMetrics.issue_id == DfaIssue.id, isouter=True)
            .group_by(DfaIssue.ois_name, IssueMetrics.metrics_skip_reason)
        )
    ).all()

    no_inn = {str(name): int(count) for name, count in no_inn_rows}
    statuses: dict[str, Counter[str]] = {}
    for name, status, count in extraction_rows:
        statuses.setdefault(str(name), Counter())[_status_label(status)] += int(count)
    reasons: dict[str, Counter[str]] = {}
    for name, reason, count in metrics_rows:
        reasons.setdefault(str(name), Counter())[skip_reason_label(reason)] += int(count)

    gaps: list[OisGap] = []
    for name, total in totals_rows:
        ois_name = str(name)
        by_status = statuses.get(ois_name, Counter())
        by_reason = reasons.get(ois_name, Counter())
        gaps.append(
            OisGap(
                ois_name=ois_name,
                issues=int(total or 0),
                without_inn=no_inn.get(ois_name, 0),
                needs_extraction=by_status.get("needs_extraction", 0),
                needs_review=by_status.get("needs_review", 0),
                with_metrics=by_reason.get(METRICS_COMPUTED, 0),
                missing_benchmark=by_reason.get("missing_benchmark", 0),
                matured=by_reason.get("matured", 0),
            )
        )
    gaps.sort(key=lambda gap: (-gap.issues, gap.ois_name))
    return tuple(gaps)


async def run_data_gaps(*, as_of: date | None = None) -> DataGapsReport:
    """Открыть сессию, снять срез пробелов и закрыть соединение."""
    settings = get_settings()
    configure_logging(settings)
    engine = create_engine(settings)
    try:
        async with session_scope(create_session_factory(engine)) as session:
            report = await collect_data_gaps(session, as_of=as_of)
    finally:
        await engine.dispose()
    logger.info(
        "data_gaps_collected",
        issues_without_inn=report.issues_without_inn,
        issuers_without_financials=len(report.issuers_without_financials),
    )
    return report


def main() -> None:
    """CLI: печать среза пробелов данных (только чтение)."""
    parser = argparse.ArgumentParser(
        description="Аудит пробелов данных DFA Analyzer (только чтение)"
    )
    parser.add_argument(
        "--top",
        type=int,
        default=DEFAULT_TOP,
        help=f"Сколько наименований без ИНН показать (по умолчанию {DEFAULT_TOP})",
    )
    args = parser.parse_args()
    top = max(0, args.top)
    report = asyncio.run(run_data_gaps())
    print("Аудит пробелов данных DFA Analyzer:")
    for line in report.as_lines(top=top):
        print(f"  {line}")


if __name__ == "__main__":
    main()
