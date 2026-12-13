"""CLI: ИИ-аудит свежих финансовых отчётов эмитентов (этап 5.2).

Запуск (из `backend/`):

``uv run python -m scripts.audit_issuers --limit 2 --from-girbo-excerpt``
``uv run python -m scripts.audit_issuers --issuer-inn 9704168849 --pdf report.pdf --period 2025``
``uv run python -m scripts.audit_issuers --limit 5 --disclosure --force``

Что делает прогон:

1. **источник** — локальный PDF/текст (`--pdf`), выписка из уже загруженной БФО
   ГИР БО (`--from-girbo-excerpt`, по умолчанию) или PDF-ссылки из снимка ГИР БО
   (`--girbo-pdf`, если источник их отдаёт);
2. `--disclosure` — толерантная проверка `e-disclosure.ru` по ИНН: снимок
   доступности/причины (JS-челлендж, капча, отказ) пишется в `raw_documents`;
3. аудит через `services.audit.generate_issuer_audit`: вырезка целевых разделов,
   Ollama `qwen2.5:14b`, строгий JSON с цитатами, кэш по
   `(issuer_id, source_doc_hash, prompt_version)`. Повторный прогон по тому же
   документу читает кэш и **не вызывает модель**;
4. в консоль — какие разделы вырезаны, уровень риска, красные флаги с цитатами,
   `generation_ms`, признак кэша и время чтения.

`--no-llm` — детерминированный аудит без Ollama (офлайн-режим).
"""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from core.config import Settings, get_settings
from core.logging import configure_logging
from core.storage import FileStorage, get_file_storage
from db.models.issuer import Issuer
from db.session import create_engine, create_session_factory, session_scope
from ingestion.disclosure import probe_company, store_probe
from ingestion.girbo import find_organization, parse_search_results
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.raw import SOURCE_GIRBO_BFO, SOURCE_GIRBO_SEARCH, find_raw_document
from services.audit import (
    IssuerAuditUnavailableError,
    IssuerReportDocument,
    build_girbo_excerpt,
    generate_issuer_audit,
    ingest_issuer_report,
    list_issuer_report_documents,
)

logger = structlog.get_logger(__name__)

#: Тип источника «PDF, найденный в материалах ГИР БО» (если источник его отдаёт).
REPORT_KIND_GIRBO_PDF = "girbo_pdf"
#: Тип локального текстового отчёта (`.txt`, UTF-8).
REPORT_KIND_TEXT = "local_text"
#: Сколько эмитентов обрабатывать по умолчанию (``0`` — все).
DEFAULT_LIMIT = 5
#: Глубина поиска PDF-ссылок в JSON ГИР БО.
MAX_JSON_DEPTH = 6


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
    source_kind: str | None = None
    fallback_reason: str | None = None
    sections: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    disclosure: str | None = None
    error: str | None = None

    def as_lines(self) -> list[str]:
        """Человекочитаемые строки для консоли."""
        if self.error:
            return [f"{self.inn} {self.name}: ОШИБКА — {self.error}"]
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
    client: MarketHttpClient,
    issuer: Issuer,
    *,
    settings: Settings,
    pdf_path: Path | None,
    period: str | None,
    disclosure: bool,
    girbo_pdf: bool,
    from_girbo_excerpt: bool,
) -> tuple[IssuerReportDocument | None, str | None]:
    """Подготовить источник аудита: локальный файл, PDF ГИР БО или выписка."""
    disclosure_line: str | None = None
    if disclosure:
        await asyncio.sleep(max(0.0, settings.edisclosure_request_pause_seconds))
        probe = await probe_company(client, query=issuer.inn, ogrn=issuer.ogrn)
        await store_probe(session, storage, probe)
        disclosure_line = probe.as_lines()[0]

    if pdf_path is not None:
        # CLI читает файл, указанный пользователем; сервис получает уже байты.
        data = await asyncio.to_thread(pdf_path.read_bytes)
        media_type = "application/pdf" if data.startswith(b"%PDF-") else "text/plain"
        kind = "local_pdf" if media_type == "application/pdf" else REPORT_KIND_TEXT
        return (
            await ingest_issuer_report(
                session,
                storage,
                issuer,
                content=data,
                file_name=pdf_path.name,
                kind=kind,
                period_key=period or "local",
                media_type=media_type,
            ),
            disclosure_line,
        )

    if girbo_pdf:
        url = await _girbo_pdf_url(session, issuer.inn)
        if url is not None:
            await asyncio.sleep(max(0.0, settings.edisclosure_request_pause_seconds))
            try:
                data = await client.get_bytes(url)
            except MarketHttpError as exc:
                logger.warning("girbo_pdf_failed", inn=issuer.inn, error=type(exc).__name__)
            else:
                return (
                    await ingest_issuer_report(
                        session,
                        storage,
                        issuer,
                        content=data,
                        file_name=url.rsplit("/", 1)[-1] or "girbo-report.pdf",
                        kind=REPORT_KIND_GIRBO_PDF,
                        period_key=period or "girbo",
                        source_url=url,
                    ),
                    disclosure_line,
                )

    documents = await list_issuer_report_documents(session, issuer.inn, limit=1)
    if from_girbo_excerpt and not documents:
        excerpt = build_girbo_excerpt(issuer)
        if excerpt is not None:
            data, excerpt_period = excerpt
            document = await ingest_issuer_report(
                session,
                storage,
                issuer,
                content=data,
                file_name=f"girbo-excerpt-{excerpt_period}.txt",
                kind="girbo_excerpt",
                period_key=period or excerpt_period,
                media_type="text/plain",
            )
            return document, disclosure_line
    return (documents[0] if documents else None), disclosure_line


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
    client: MarketHttpClient,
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
    """Подготовить отчёт и прогнать аудит одного эмитента (ошибки — в результате)."""
    try:
        document, disclosure_text = await _prepare_report(
            session,
            storage,
            client,
            issuer,
            settings=settings,
            pdf_path=pdf_path,
            period=period,
            disclosure=disclosure,
            girbo_pdf=girbo_pdf,
            from_girbo_excerpt=from_girbo_excerpt,
        )
        if document is None:
            return AuditRunResult(
                inn=issuer.inn,
                name=issuer.short_name or issuer.name,
                status="skipped",
                error=(
                    "нет загруженного отчёта: укажите --pdf, `--girbo-pdf` "
                    "или оставьте `--from-girbo-excerpt`"
                ),
                disclosure=disclosure_text,
            )
        started = time.perf_counter()
        view = await generate_issuer_audit(
            session,
            settings,
            storage,
            issuer.id,
            force=force,
            use_llm=use_llm,
        )
        elapsed_ms = _elapsed_ms(started)
    except IssuerAuditUnavailableError as exc:
        await session.rollback()
        return AuditRunResult(
            inn=issuer.inn,
            name=issuer.short_name or issuer.name,
            status="failed",
            error=f"{exc.code}: {exc.message}",
        )
    except OSError as exc:
        await session.rollback()
        return AuditRunResult(
            inn=issuer.inn,
            name=issuer.short_name or issuer.name,
            status="failed",
            error=f"файл отчёта недоступен: {exc}",
        )

    if view is None or view.report is None:
        await session.commit()
        return AuditRunResult(
            inn=issuer.inn,
            name=issuer.short_name or issuer.name,
            status="failed",
            error="аудит не сформирован",
            disclosure=disclosure_text,
        )
    report = view.report
    await session.commit()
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
        inn=issuer.inn,
        name=issuer.short_name or issuer.name,
        status="ok",
        cached=report.cached,
        risk_level=report.content.risk_level,
        model_name=report.model_name,
        generation_ms=report.generation_ms,
        read_ms=elapsed_ms,
        source_kind=report.source_kind,
        fallback_reason=report.fallback_reason,
        sections=section_labels,
        flags=flags,
        disclosure=disclosure_text or _disclosure_line(view),
    )


async def _find_issuers(session: AsyncSession, *, inns: Sequence[str], limit: int) -> list[Issuer]:
    """Эмитенты прогона: явный список ИНН или не-демо эмитенты с лимитом."""
    statement = select(Issuer).options(selectinload(Issuer.financials)).order_by(Issuer.id)
    if inns:
        statement = statement.where(Issuer.inn.in_(list(inns)))
    else:
        statement = statement.where(Issuer.is_demo.is_(False))
        if limit > 0:
            statement = statement.limit(limit)
    return list((await session.scalars(statement)).unique().all())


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
            issuers = await _find_issuers(session, inns=inns, limit=limit)
            if not issuers:
                return results
            single_pdf = pdf_path if len(issuers) == 1 else None
            for issuer in issuers:
                result = await _audit_one(
                    session,
                    app_settings,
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
                results.append(result)
                logger.info(
                    "audit_issuers_issuer_finished",
                    inn=issuer.inn,
                    status=result.status,
                    cached=result.cached,
                    risk_level=result.risk_level,
                )
    finally:
        await engine.dispose()
    return results


def main() -> None:
    """CLI: ИИ-аудит отчётов эмитентов с печатью отчёта."""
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
        "--limit", type=int, default=DEFAULT_LIMIT, help="Сколько эмитентов обработать (0 — все)"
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
    parser.add_argument("--force", action="store_true", help="Перегенерировать, игнорируя кэш")
    parser.add_argument(
        "--no-llm", action="store_true", help="Только детерминированный аудит без Ollama"
    )
    args = parser.parse_args()
    inns = [value for value in (args.issuer_inn or []) if value.strip()]
    if args.pdf is not None and len(inns) != 1:
        parser.error("--pdf требует ровно одного --issuer с ИНН")
    results = asyncio.run(
        run_audit(
            inns=inns,
            limit=max(0, args.limit),
            pdf_path=args.pdf,
            period=args.period,
            disclosure=args.disclosure,
            girbo_pdf=args.girbo_pdf,
            from_girbo_excerpt=not args.no_girbo_excerpt,
            force=args.force,
            use_llm=not args.no_llm,
        )
    )
    print("ИИ-аудит отчётов эмитентов завершён:")
    if not results:
        print("  - подходящих эмитентов не найдено")
        return
    for result in results:
        for line in result.as_lines():
            print(f"  - {line}")
    if any(result.status == "failed" for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
