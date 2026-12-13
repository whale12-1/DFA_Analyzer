"""CLI: ИИ-аудит свежих финансовых отчётов эмитентов (этап 5.2).

Запуск (из `backend/`):

``uv run python -m scripts.audit_issuers --all --limit 100``
``uv run python -m scripts.audit_issuers --all --skip-cached``
``uv run python -m scripts.audit_issuers --issuer 9704168849 --pdf report.pdf --period 2025``
``uv run python -m scripts.audit_issuers --limit 5 --disclosure --force``

Что делает прогон:

1. **источник** — локальный PDF/текст (`--pdf`), выписка из уже загруженной БФО
   ГИР БО (строится автоматически, если по эмитенту есть `issuer_financials`)
   или PDF-ссылки из снимка ГИР БО (`--girbo-pdf`, если источник их отдаёт);
2. `--disclosure` — толерантная проверка `e-disclosure.ru` по ИНН: снимок
   доступности/причины (JS-челлендж, капча, отказ) пишется в `raw_documents`;
3. аудит через `services.audit.generate_issuer_audit`: вырезка целевых разделов,
   Ollama `qwen2.5:14b`, строгий JSON с цитатами, кэш по
   `(issuer_id, source_doc_hash, prompt_version)`. Повторный прогон по тому же
   документу читает кэш и **не вызывает модель**;
4. в консоль — компактная строка прогресса по каждому эмитенту и итоговая сводка
   (обработано, из кэша, пропущено без данных, ошибки, распределение риска).

Пакетный режим ``--all`` рассчитан на 100+ эмитентов: очередь сортируется по
убыванию объёма/количества активных выпусков ЦФА, результат коммитится после
каждого эмитента (прерывание `Ctrl+C` не теряет работу), ошибка/таймаут на одном
эмитенте не валят прогон. ``--skip-cached`` (по умолчанию в ``--all`` без
``--force``) пропускает эмитентов с актуальным кэшем текущей версии промпта.

`--no-llm` — детерминированный аудит без Ollama (офлайн-режим).
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.storage import FileStorage, get_file_storage
from core.time import moscow_today
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.raw import RawDocument
from db.session import create_engine, create_session_factory, session_scope
from ingestion.disclosure import probe_company, store_probe
from ingestion.girbo import find_organization, parse_search_results
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.raw import SOURCE_GIRBO_BFO, SOURCE_GIRBO_SEARCH, find_raw_document
from services.audit import (
    ISSUER_REPORT_SOURCE,
    IssuerAuditUnavailableError,
    generate_issuer_audit,
    ingest_issuer_report,
    issuer_audit_is_current,
)

logger = structlog.get_logger(__name__)

#: Тип источника «PDF, найденный в материалах ГИР БО» (если источник его отдаёт).
REPORT_KIND_GIRBO_PDF = "girbo_pdf"
#: Тип локального текстового отчёта (`.txt`, UTF-8).
REPORT_KIND_TEXT = "local_text"
#: Сколько эмитентов обрабатывать по умолчанию в режиме без `--all` (``0`` — все).
DEFAULT_LIMIT = 5
#: Глубина поиска PDF-ссылок в JSON ГИР БО.
MAX_JSON_DEPTH = 6
#: Статусы площадки, при которых выпуск считается завершённым (см. `services.issues`).
ACTIVE_EXCLUDED_STATUSES: tuple[str, ...] = ("burned", "matured", "failed")


@dataclass(frozen=True, slots=True)
class AuditRunResult:
    """Итог аудита одного эмитента для консольного отчёта."""

    inn: str
    name: str
    status: str
    cached: bool = False
    risk_level: str | None = None
    model_name: str | None = None
    generation_ms: int = 0
    read_ms: int = 0
    elapsed_ms: int = 0
    source_kind: str | None = None
    fallback_reason: str | None = None
    sections: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    disclosure: str | None = None
    error: str | None = None

    def progress_line(self, index: int, total: int) -> str:
        """Компактная строка прогресса: `[i/N] Название (ИНН) -> ...`."""
        prefix = f"[{index}/{total}] {self.name} ({self.inn}) ->"
        if self.status == "skipped":
            return f"{prefix} skipped: {self.error or 'no_data'}"
        if self.status == "cached":
            return f"{prefix} skipped: cached"
        if self.status == "failed":
            return f"{prefix} failed: {self.error or 'error'}"
        mode = "cached" if self.cached else "generated"
        return f"{prefix} {self.risk_level or 'unknown'} | {mode} | {self.elapsed_ms / 1000:.1f}s"

    def as_lines(self) -> list[str]:
        """Человекочитаемые строки для консоли (детальный режим)."""
        if self.error and self.status != "ok":
            return [f"{self.inn} {self.name}: {self.status.upper()} — {self.error}"]
        lines = [
            (
                f"{self.inn} {self.name}: риск {self.risk_level or '—'}, "
                f"источник {self.source_kind or '—'}, модель {self.model_name or '—'}, "
                f"gen {self.generation_ms} мс, чтение {self.read_ms} мс, "
                f"кэш {'да' if self.cached else 'нет'}"
            )
        ]
        if self.sections:
            lines.append(f"    разделы: {', '.join(self.sections)}")
        if self.disclosure:
            lines.append(f"    {self.disclosure}")
        if self.fallback_reason:
            lines.append(f"    fallback: {self.fallback_reason}")
        for flag in self.flags:
            lines.append(f"    ! {flag}")
        return lines


def _collect_pdf_urls(value: object, *, depth: int = 0) -> list[str]:
    """Рекурсивно собрать URL-ы PDF из JSON-снимка ГИР БО (если источник их отдаёт)."""
    if depth > MAX_JSON_DEPTH:
        return []
    urls: list[str] = []
    if isinstance(value, Mapping):
        for item in value.values():
            urls.extend(_collect_pdf_urls(item, depth=depth + 1))
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        for item in value:
            urls.extend(_collect_pdf_urls(item, depth=depth + 1))
    elif isinstance(value, str):
        lowered = value.casefold()
        if lowered.startswith("http") and ".pdf" in lowered:
            urls.append(value)
    return urls


async def _girbo_pdf_url(session: AsyncSession, inn: str) -> str | None:
    """Первая PDF-ссылка из снимка ГИР БО (``None`` — источник вложений не отдаёт)."""
    search_row = await find_raw_document(
        session, source=SOURCE_GIRBO_SEARCH, external_id=f"search:{inn}"
    )
    if search_row is None or not isinstance(search_row.raw_payload, dict):
        return None
    document = search_row.raw_payload.get("document")
    try:
        organizations = parse_search_results(document)
    except ValueError:
        return None
    organization = find_organization(organizations, inn=inn)
    if organization is None:
        return None
    bfo_row = await find_raw_document(
        session,
        source=SOURCE_GIRBO_BFO,
        external_id=f"bfo:{organization.organization_id}",
    )
    if bfo_row is None:
        return None
    urls = _collect_pdf_urls(bfo_row.raw_payload)
    return urls[0] if urls else None


async def _prepare_report(
    session: AsyncSession,
    storage: FileStorage,
    client: MarketHttpClient | None,
    issuer: Issuer,
    *,
    settings: Settings,
    pdf_path: Path | None,
    period: str | None,
    disclosure: bool,
    girbo_pdf: bool,
) -> str | None:
    """Сохранить явно заданные источники (локальный PDF / PDF ГИР БО).

    Выписка ГИР БО больше не строится здесь: её автоматически создаёт
    `services.audit.generate_issuer_audit` (и в API, и в CLI), если отчёта нет,
    а в `issuer_financials` есть строки БФО. Возвращает строку о e-disclosure.
    """
    disclosure_line: str | None = None
    if disclosure and client is not None:
        await asyncio.sleep(max(0.0, settings.edisclosure_request_pause_seconds))
        probe = await probe_company(client, query=issuer.inn, ogrn=issuer.ogrn)
        await store_probe(session, storage, probe)
        disclosure_line = probe.as_lines()[0]

    if pdf_path is not None:
        # CLI читает файл, указанный пользователем; сервис получает уже байты.
        data = await asyncio.to_thread(pdf_path.read_bytes)
        media_type = "application/pdf" if data.startswith(b"%PDF-") else "text/plain"
        kind = "local_pdf" if media_type == "application/pdf" else REPORT_KIND_TEXT
        await ingest_issuer_report(
            session,
            storage,
            issuer,
            content=data,
            file_name=pdf_path.name,
            kind=kind,
            period_key=period or "local",
            media_type=media_type,
        )
        return disclosure_line

    if girbo_pdf and client is not None:
        url = await _girbo_pdf_url(session, issuer.inn)
        if url is not None:
            await asyncio.sleep(max(0.0, settings.edisclosure_request_pause_seconds))
            try:
                data = await client.get_bytes(url)
            except MarketHttpError as exc:
                logger.warning("girbo_pdf_failed", inn=issuer.inn, error=type(exc).__name__)
            else:
                await ingest_issuer_report(
                    session,
                    storage,
                    issuer,
                    content=data,
                    file_name=url.rsplit("/", 1)[-1] or "girbo-report.pdf",
                    kind=REPORT_KIND_GIRBO_PDF,
                    period_key=period or "girbo",
                    source_url=url,
                )
    return disclosure_line


def _elapsed_ms(started: float) -> int:
    """Прошедшие миллисекунды (не меньше нуля)."""
    return max(0, int((time.perf_counter() - started) * 1000))


def _disclosure_line(view: object) -> str | None:
    """Короткая строка о последней проверке e-disclosure (если она была)."""
    from services.audit import IssuerAuditView  # локально: только для подсказки типов

    if not isinstance(view, IssuerAuditView) or view.disclosure is None:
        return None
    status = view.disclosure
    state = "доступен" if status.available else "недоступен"
    checked = status.checked_at.strftime("%Y-%m-%d %H:%M") if status.checked_at else "—"
    return f"e-disclosure: {state} ({status.reason or '—'}), проверено {checked}"


async def _audit_one(
    session: AsyncSession,
    settings: Settings,
    storage: FileStorage,
    client: MarketHttpClient | None,
    issuer: Issuer,
    *,
    pdf_path: Path | None,
    period: str | None,
    disclosure: bool,
    girbo_pdf: bool,
    from_girbo_excerpt: bool,
    force: bool,
    use_llm: bool,
) -> AuditRunResult:
    """Подготовить источник и прогнать аудит одного эмитента (ошибки — в результате).

    Ошибка/таймаут на одном эмитенте не поднимается наружу: пакетный прогон должен
    продолжиться на следующем. Пропуск ``report_not_found`` считается «нет данных»,
    остальные ошибки — ``failed``.
    """
    inn = issuer.inn
    name = issuer.short_name or issuer.name
    issuer_id = issuer.id
    started = time.perf_counter()
    try:
        disclosure_text = await _prepare_report(
            session,
            storage,
            client,
            issuer,
            settings=settings,
            pdf_path=pdf_path,
            period=period,
            disclosure=disclosure,
            girbo_pdf=girbo_pdf,
        )
        view = await generate_issuer_audit(
            session,
            settings,
            storage,
            issuer_id,
            force=force,
            use_llm=use_llm,
            allow_girbo_excerpt=from_girbo_excerpt,
        )
    except IssuerAuditUnavailableError as exc:
        await session.rollback()
        if exc.code == "report_not_found":
            return AuditRunResult(
                inn=inn,
                name=name,
                status="skipped",
                error="no_data",
                elapsed_ms=_elapsed_ms(started),
            )
        return AuditRunResult(
            inn=inn,
            name=name,
            status="failed",
            error=f"{exc.code}: {exc.message}",
            elapsed_ms=_elapsed_ms(started),
        )
    except TimeoutError:
        await session.rollback()
        return AuditRunResult(
            inn=inn,
            name=name,
            status="failed",
            error="timeout",
            elapsed_ms=_elapsed_ms(started),
        )
    except Exception as exc:  # один эмитент не должен валить весь прогон
        await session.rollback()
        logger.warning("audit_issuers_issuer_failed", inn=inn, error=type(exc).__name__)
        return AuditRunResult(
            inn=inn,
            name=name,
            status="failed",
            error=f"{type(exc).__name__}: {exc}",
            elapsed_ms=_elapsed_ms(started),
        )
    elapsed_ms = _elapsed_ms(started)

    if view is None or view.report is None:
        return AuditRunResult(
            inn=inn,
            name=name,
            status="failed",
            error="аудит не сформирован",
            disclosure=disclosure_text,
            elapsed_ms=elapsed_ms,
        )
    report = view.report
    sections: dict[str, list[int]] = {}
    for fragment in report.fragments:
        sections.setdefault(fragment.kind, []).append(fragment.page)
    section_labels = tuple(
        f"{kind} (стр. {', '.join(str(page) for page in sorted(set(pages)))})"
        for kind, pages in sections.items()
    )
    flags = tuple(
        (
            f"{flag.text} — «{flag.quote or 'цитата не приведена'}» "
            f"(стр. {flag.page or '—'}, цитата проверена: "
            f"{'да' if flag.quote_verified else 'нет'})"
        )
        for flag in report.content.red_flags
    )
    return AuditRunResult(
        inn=inn,
        name=name,
        status="ok",
        cached=report.cached,
        risk_level=report.content.risk_level,
        model_name=report.model_name,
        generation_ms=report.generation_ms,
        read_ms=elapsed_ms,
        elapsed_ms=elapsed_ms,
        source_kind=report.source_kind,
        fallback_reason=report.fallback_reason,
        sections=section_labels,
        flags=flags,
        disclosure=disclosure_text or _disclosure_line(view),
    )


async def _report_inns(session: AsyncSession) -> set[str]:
    """ИНН эмитентов, у которых уже сохранён хотя бы один исходный отчёт."""
    statement = select(RawDocument.external_id).where(RawDocument.source == ISSUER_REPORT_SOURCE)
    inns: set[str] = set()
    for external_id in (await session.scalars(statement)).all():
        parts = external_id.split(":", 2)
        if len(parts) >= 2 and parts[0] == "inn":
            inns.add(parts[1])
    return inns


def _is_active_issue(issue: DfaIssue, today: date) -> bool:
    """Действующий (не погашенный) выпуск — как `lifecycle=active` в скринере."""
    if issue.status in ACTIVE_EXCLUDED_STATUSES:
        return False
    return issue.maturity_date is None or issue.maturity_date >= today


def _issuer_priority(
    issuer: Issuer, *, has_data: bool, today: date
) -> tuple[bool, Decimal, int, Decimal]:
    """Ключ сортировки: сначала эмитенты с данными, затем по объёму/числу выпусков."""
    active = [issue for issue in issuer.issues if _is_active_issue(issue, today)]
    active_volume = sum((issue.issue_volume or Decimal(0) for issue in active), Decimal(0))
    total_volume = sum((issue.issue_volume or Decimal(0) for issue in issuer.issues), Decimal(0))
    return (has_data, active_volume, len(active), total_volume)


async def select_audit_issuers(
    session: AsyncSession,
    *,
    inns: Sequence[str] = (),
    limit: int = 0,
    all_issuers: bool = False,
) -> list[Issuer]:
    """Очередь эмитентов для аудита.

    - ``inns`` — явный список (порядок по `id`); ``limit`` игнорируется;
    - ``all_issuers=True`` (`--all`) — все не-демо эмитенты, отсортированные по
      убыванию объёма/количества активных выпусков ЦФА; эмитенты с отчётом или
      строками ГИР БО идут первыми, остальные — в конце (их пропустит обработка);
    - иначе — не-демо эмитенты по `id` с лимитом (``limit=0`` — все).
    """
    statement = select(Issuer).options(selectinload(Issuer.financials), selectinload(Issuer.issues))
    if inns:
        statement = statement.where(Issuer.inn.in_(list(inns)))
        issuers = list((await session.scalars(statement)).unique().all())
        issuers.sort(key=lambda item: item.id)
        return issuers

    statement = statement.where(Issuer.is_demo.is_(False))
    if not all_issuers:
        statement = statement.order_by(Issuer.id)
        if limit > 0:
            statement = statement.limit(limit)
        return list((await session.scalars(statement)).unique().all())

    issuers = list((await session.scalars(statement)).unique().all())
    issuers.sort(key=lambda item: item.id)
    report_inns = await _report_inns(session)
    today = moscow_today()

    def priority(issuer: Issuer) -> tuple[bool, Decimal, int, Decimal]:
        has_data = bool(issuer.financials) or issuer.inn in report_inns
        return _issuer_priority(issuer, has_data=has_data, today=today)

    issuers.sort(key=priority, reverse=True)
    if limit > 0:
        issuers = issuers[:limit]
    return issuers


async def _load_issuer_for_audit(session: AsyncSession, issuer_id: int) -> Issuer | None:
    """Свежая загрузка эмитента с БФО и выпусками (после rollback объекты экспирируются)."""
    statement = (
        select(Issuer)
        .where(Issuer.id == issuer_id)
        .options(selectinload(Issuer.financials), selectinload(Issuer.issues))
        .execution_options(populate_existing=True)
    )
    return await session.scalar(statement)


async def process_issuers(
    session: AsyncSession,
    settings: Settings,
    storage: FileStorage,
    client: MarketHttpClient | None,
    issuers: Sequence[Issuer],
    *,
    pdf_path: Path | None = None,
    period: str | None = None,
    disclosure: bool = False,
    girbo_pdf: bool = False,
    from_girbo_excerpt: bool = True,
    force: bool = False,
    use_llm: bool = True,
    skip_cached: bool = False,
    progress: bool = False,
) -> list[AuditRunResult]:
    """Поочерёдно прогнать аудит по списку эмитентов с коммитом после каждого.

    ``skip_cached`` (без ``force``) пропускает эмитентов, для которых в
    `issuer_audits` уже лежит актуальный Ollama-аудит текущей версии промпта
    (``status="cached"``) или у которых нет источника (``status="skipped"``).
    ``progress=True`` печатает компактную строку на каждого эмитента.
    """
    results: list[AuditRunResult] = []
    # Метаданные фиксируем заранее: rollback на ошибке экспирирует ORM-объекты,
    # поэтому каждого эмитента перечитываем из БД перед обработкой.
    queue = [(issuer.id, issuer.inn, issuer.short_name or issuer.name) for issuer in issuers]
    total = len(queue)
    single_pdf = pdf_path if total == 1 else None
    for index, (issuer_id, inn, name) in enumerate(queue, start=1):
        issuer = await _load_issuer_for_audit(session, issuer_id)
        if issuer is None:  # pragma: no cover - эмитент удалён во время прогона
            results.append(
                AuditRunResult(inn=inn, name=name, status="failed", error="issuer_not_found")
            )
            if progress:
                print(results[-1].progress_line(index, total), flush=True)
            continue
        skip_result: AuditRunResult | None = None
        if skip_cached and not force:
            current = await issuer_audit_is_current(session, issuer)
            if current is None:
                skip_result = AuditRunResult(inn=inn, name=name, status="skipped", error="no_data")
            elif current:
                skip_result = AuditRunResult(inn=inn, name=name, status="cached")
        if skip_result is not None:
            results.append(skip_result)
            if progress:
                print(skip_result.progress_line(index, total), flush=True)
            continue

        result = await _audit_one(
            session,
            settings,
            storage,
            client,
            issuer,
            pdf_path=single_pdf,
            period=period,
            disclosure=disclosure,
            girbo_pdf=girbo_pdf,
            from_girbo_excerpt=from_girbo_excerpt,
            force=force,
            use_llm=use_llm,
        )
        try:
            await session.commit()
        except Exception:  # сбой коммита не должен валить весь прогон
            await session.rollback()
            logger.warning("audit_issuers_commit_failed", inn=inn)
        results.append(result)
        logger.info(
            "audit_issuers_issuer_finished",
            inn=inn,
            status=result.status,
            cached=result.cached,
            risk_level=result.risk_level,
        )
        if progress:
            print(result.progress_line(index, total), flush=True)
    return results


async def run_audit(
    settings: Settings | None = None,
    *,
    inns: Sequence[str] = (),
    limit: int = DEFAULT_LIMIT,
    pdf_path: Path | None = None,
    period: str | None = None,
    disclosure: bool = False,
    girbo_pdf: bool = False,
    from_girbo_excerpt: bool = True,
    force: bool = False,
    use_llm: bool = True,
    all_issuers: bool = False,
    skip_cached: bool = False,
    progress: bool = False,
) -> list[AuditRunResult]:
    """Прогнать ИИ-аудит по эмитентам (``limit=0`` — все не-демо эмитенты)."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    engine = create_engine(app_settings)
    factory = create_session_factory(engine)
    storage = get_file_storage(app_settings)
    client = MarketHttpClient.from_settings(app_settings)
    results: list[AuditRunResult] = []
    try:
        async with client, session_scope(factory) as session:
            issuers = await select_audit_issuers(
                session, inns=inns, limit=limit, all_issuers=all_issuers
            )
            if not issuers:
                return results
            results = await process_issuers(
                session,
                app_settings,
                storage,
                client,
                issuers,
                pdf_path=pdf_path,
                period=period,
                disclosure=disclosure,
                girbo_pdf=girbo_pdf,
                from_girbo_excerpt=from_girbo_excerpt,
                force=force,
                use_llm=use_llm,
                skip_cached=skip_cached,
                progress=progress,
            )
    finally:
        await engine.dispose()
    return results


def _summary_lines(results: Sequence[AuditRunResult]) -> list[str]:
    """Итоговая сводка пакетного прогона: счётчики и распределение риска."""
    ok = [result for result in results if result.status == "ok"]
    generated = [result for result in ok if not result.cached]
    served_cached = [result for result in ok if result.cached]
    cached_skipped = [result for result in results if result.status == "cached"]
    skipped = [result for result in results if result.status == "skipped"]
    failed = [result for result in results if result.status == "failed"]
    levels = {"low": 0, "medium": 0, "high": 0, "unknown": 0}
    for result in ok:
        level = result.risk_level or "unknown"
        levels[level] = levels.get(level, 0) + 1
    return [
        (
            f"Обработано: {len(results)}; сгенерировано: {len(generated)}; "
            f"из кэша: {len(served_cached) + len(cached_skipped)} "
            f"(готовый кэш: {len(cached_skipped)}); "
            f"пропущено без данных: {len(skipped)}; ошибок: {len(failed)}"
        ),
        (
            f"Распределение риска: low {levels['low']}, medium {levels['medium']}, "
            f"high {levels['high']}, unknown {levels['unknown']}"
        ),
    ]


def main() -> None:
    """CLI: ИИ-аудит отчётов эмитентов (одиночный или пакетный режим)."""
    parser = argparse.ArgumentParser(
        description="ИИ-аудит свежих финансовых отчётов эмитентов (Ollama / fallback)"
    )
    parser.add_argument(
        "--issuer",
        dest="issuer_inn",
        action="append",
        metavar="INN",
        help="ИНН эмитента (можно несколько раз); без него — не-демо эмитенты по порядку",
    )
    parser.add_argument(
        "--all",
        dest="all_issuers",
        action="store_true",
        help="Пакетный режим: все эмитенты в БД с отчётом или данными ГИР БО",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Сколько эмитентов обработать (0 — все; по умолчанию 5, при --all — без лимита)",
    )
    parser.add_argument("--pdf", type=Path, help="Локальный PDF/текст отчёта (нужен один --issuer)")
    parser.add_argument("--period", help="Период отчётности (например 2025 или 2025-Q3)")
    parser.add_argument(
        "--disclosure",
        action="store_true",
        help="Проверить доступность e-disclosure.ru и сохранить снимок",
    )
    parser.add_argument(
        "--girbo-pdf",
        action="store_true",
        help="Попробовать скачать PDF-вложения из снимка ГИР БО (если источник их отдаёт)",
    )
    parser.add_argument(
        "--no-girbo-excerpt",
        action="store_true",
        help="Не строить выписку из ГИР БО, если отчёт не загружен",
    )
    parser.add_argument(
        "--skip-cached",
        dest="skip_cached",
        action="store_true",
        default=None,
        help=(
            "Пропускать эмитентов с актуальным кэшем аудита "
            "(по умолчанию включено в режиме --all без --force)"
        ),
    )
    parser.add_argument("--force", action="store_true", help="Перегенерировать, игнорируя кэш")
    parser.add_argument(
        "--no-llm", action="store_true", help="Только детерминированный аудит без Ollama"
    )
    args = parser.parse_args()
    inns = [value for value in (args.issuer_inn or []) if value.strip()]
    if args.pdf is not None and len(inns) != 1:
        parser.error("--pdf требует ровно одного --issuer с ИНН")
    if args.all_issuers and inns:
        parser.error("--all не сочетается с --issuer")
    if args.limit is not None and args.limit < 0:
        parser.error("--limit не может быть отрицательным")
    all_issuers = bool(args.all_issuers)
    limit = args.limit if args.limit is not None else (0 if all_issuers else DEFAULT_LIMIT)
    skip_cached = (
        bool(args.skip_cached) if args.skip_cached is not None else (all_issuers and not args.force)
    )
    progress = all_issuers or not inns or len(inns) > 1
    results = asyncio.run(
        run_audit(
            inns=inns,
            limit=limit,
            pdf_path=args.pdf,
            period=args.period,
            disclosure=args.disclosure,
            girbo_pdf=args.girbo_pdf,
            from_girbo_excerpt=not args.no_girbo_excerpt,
            force=args.force,
            use_llm=not args.no_llm,
            all_issuers=all_issuers,
            skip_cached=skip_cached,
            progress=progress,
        )
    )
    if not results:
        print("ИИ-аудит отчётов эмитентов завершён: подходящих эмитентов не найдено")
        return
    if not progress:
        print("ИИ-аудит отчётов эмитентов завершён:")
        for result in results:
            for line in result.as_lines():
                print(f"  - {line}")
    for line in _summary_lines(results):
        print(f"  {line}")
    if any(result.status == "failed" for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
