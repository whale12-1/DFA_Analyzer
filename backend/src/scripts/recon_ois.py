"""Компактная разведка площадок ОИС (этап 3А-1): 1–2 запроса на площадку.

Скрипт отвечает на один вопрос: **как подключать площадку** — прямым HTML-разбором
(`ingestion.html`), JSON-API, Playwright или она вообще закрыта. Ничего не пишет
в БД и не сохраняет файлы: HTML разбирается в памяти, PDF скачивается один раз
в память и прогоняется через `extraction.reader.PdfReader`.

Запуск::

    cd backend; uv run python -m scripts.recon_ois
    cd backend; uv run python -m scripts.recon_ois --only atomize,spbexchange
    cd backend; uv run python -m scripts.recon_ois --skip-pdf --timeout 10

Что печатается (строго сводка, без дампа HTML/JSON):

* HTTP-статус и финальный URL после редиректов, тип содержимого, размер;
* признаки JS-приложения (`__NEXT_DATA__`, `<div id="root">`), WAF/капчи;
* количество найденных документов (PDF/архивы/подписи) и строк таблиц;
* 2–3 примера URL документов и кандидаты в JSON-API;
* результат проверки **одного** PDF: сигнатура, размер, страницы, `is_scanned`,
  наличие ИНН/ОГРН/ставки/номинала/графика;
* эвристический Tier — стартовая гипотеза, финальная категория в docs.

TLS не отключается: используется `MARKET_HTTP_CA_BUNDLE` (сертификат Минцифры).
Повторных попыток нет (`max_retries=1`), чтобы 403 от WAF не висел в ретраях.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

import structlog

from core.config import Settings, get_settings
from core.logging import configure_logging
from extraction.reader import PdfDocument, PdfReader, PdfReaderError
from ingestion.html import (
    ExtractedLink,
    detect_spa_markers,
    extract_document_links,
    extract_text_blocks,
    guess_api_endpoints,
    normalize_whitespace,
)
from ingestion.http import HttpSettings, MarketHttpClient, MarketHttpError

logger = structlog.get_logger(__name__)

#: Таймаут одного запроса разведки по умолчанию, секунды.
DEFAULT_TIMEOUT_SECONDS = 15.0
#: Вежливая пауза между запросами к разным площадкам, секунды.
REQUEST_PAUSE_SECONDS = 0.3
#: Максимум примеров URL документов в отчёте.
SAMPLE_URLS = 3


@dataclass(frozen=True, slots=True)
class ReconTarget:
    """Площадка ОИС и её публичные страницы раскрытия (1–2 адреса)."""

    slug: str
    name: str
    urls: tuple[str, ...]
    #: Уже подключённый источник — проверяется как контрольный образец.
    connected: bool = False


#: Целевой список разведки этапа 3А-1 (+ два подключённых источника как эталон).
TARGETS: Final[tuple[ReconTarget, ...]] = (
    ReconTarget("tokeon", "Токеон (подключён)", ("https://partnerapi.tokeon.ru/dfa",), True),
    ReconTarget("cfahub", "ЦФА Хаб (подключён)", ("https://cfahub.ru/api/Emission",), True),
    ReconTarget("atomize", "Атомайз", ("https://atomyze.ru/oper-docs/releases",)),
    ReconTarget("spbexchange", "СПБ Биржа", ("https://ois.spbexchange.ru/",)),
    ReconTarget(
        "vtb",
        "ВТБ (цифровые продукты)",
        ("https://www.vtbtoken.ru/CFA/", "https://www.vtb.ru/ir/disclosure/dfa/"),
    ),
    ReconTarget(
        "evrofinance",
        "Еврофинанс Моснарбанк",
        ("https://www.evrofinance.ru/finassets/release_dfa/", "https://efbank.ru/finassets/"),
    ),
    ReconTarget("atoken", "А-Токен (Альфа-Банк)", ("https://alfabank.ru/corporate/a-token/",)),
    ReconTarget("sber", "Сбер (ЦФА)", ("https://dfa.sber.ru/",)),
    ReconTarget("nsd", "НРД", ("https://www.nsd.ru/",)),
)

#: Признаки защиты/авторизации в разметке (WAF, капча, форма входа).
_WAF_MARKERS: Final[tuple[tuple[str, str], ...]] = (
    ("ddos-guard", "ddos-guard"),
    ("incapsula", "incapsula"),
    ("qrator", "qrator"),
    ("cloudflare", "cloudflare"),
    ("checking your browser", "js-challenge"),
    ("captcha", "captcha"),
    ("не робот", "captcha"),
    ("access denied", "access-denied"),
    ("доступ запрещ", "access-denied"),
    ("войдите в личный кабинет", "auth-form"),
    ("требуется авторизация", "auth-required"),
)

#: Маркеры полей выпуска в тексте PDF (проверяется наличие, не значение).
_PDF_FIELD_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = (
    ("inn", re.compile(r"ИНН[^\d]{0,12}\d{10,12}")),
    ("ogrn", re.compile(r"ОГРН[^\d]{0,12}\d{13,15}")),
    ("rate", re.compile(r"ставк", re.IGNORECASE)),
    ("nominal", re.compile(r"номинал", re.IGNORECASE)),
    ("schedule", re.compile(r"график|купонн\w+ период|дат[аы] выплат", re.IGNORECASE)),
)


@dataclass(frozen=True, slots=True)
class UrlProbe:
    """Результат одного GET-запроса к странице раскрытия."""

    request_url: str
    final_url: str
    status: int
    content_type: str
    size_bytes: int
    #: ``html`` / ``json`` / ``pdf`` / ``other`` / ``error``.
    kind: str
    links: tuple[ExtractedLink, ...] = ()
    table_rows: int = 0
    spa_markers: tuple[str, ...] = ()
    waf_marker: str | None = None
    api_candidates: tuple[str, ...] = ()
    records: int | None = None
    error: str | None = None

    @property
    def pdf_links(self) -> tuple[ExtractedLink, ...]:
        """PDF-ссылки страницы."""
        return tuple(link for link in self.links if link.is_pdf)


@dataclass(frozen=True, slots=True)
class PdfSample:
    """Разбор одного скачанного PDF (в память, без сохранения на диск)."""

    url: str
    size_bytes: int
    ok: bool
    is_scanned: bool | None = None
    page_count: int | None = None
    total_chars: int | None = None
    fields: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True, slots=True)
class TargetReport:
    """Сводка по площадке: пробы страниц + образец PDF + эвристический Tier."""

    target: ReconTarget
    probes: tuple[UrlProbe, ...]
    pdf_sample: PdfSample | None = None

    @property
    def links(self) -> tuple[ExtractedLink, ...]:
        """Все документы, найденные на страницах площадки (без дублей)."""
        seen: dict[str, ExtractedLink] = {}
        for probe in self.probes:
            for link in probe.links:
                seen.setdefault(link.url, link)
        return tuple(seen.values())

    @property
    def pdf_count(self) -> int:
        """Сколько найдено PDF-ссылок."""
        return sum(1 for link in self.links if link.is_pdf)

    @property
    def archive_count(self) -> int:
        """Сколько найдено архивов."""
        return sum(1 for link in self.links if link.is_archive)

    @property
    def signature_count(self) -> int:
        """Сколько найдено отсоединённых подписей."""
        return sum(1 for link in self.links if link.is_signature)

    @property
    def decision_count(self) -> int:
        """Сколько ссылок подписаны как «Решение о выпуске»."""
        return sum(1 for link in self.links if "решен" in link.text.lower())

    @property
    def decision_pdf_count(self) -> int:
        """Сколько решений выпуска доступны прямым PDF (без распаковки/конвертации)."""
        return sum(1 for link in self.links if link.is_pdf and "решен" in link.text.lower())

    def suggested_tier(self) -> str:
        """Эвристическая категория сложности подключения (Tier 1–4).

        Это стартовая гипотеза для отчёта: окончательная категория — в
        `docs/ois-connectors.md` §9, где учтены ручные проверки.
        """
        if not self.probes or all(probe.status in {0, 401, 403} for probe in self.probes):
            return "Tier 4 (WAF/Auth)"
        if any(probe.waf_marker == "auth-required" for probe in self.probes):
            return "Tier 4 (WAF/Auth)"
        if any(probe.kind == "json" for probe in self.probes):
            return "Tier 1 (JSON API)"
        if self.archive_count:
            return "Tier 2 (HTML + архивы)"
        if self.decision_pdf_count and self.decision_pdf_count * 2 >= max(1, self.decision_count):
            return "Tier 1 (HTML + PDF решений)"
        if self.decision_count:
            return "Tier 2 (HTML + Word/другие форматы)"
        if self.pdf_count:
            return "Tier 3/4 (документы есть, каталога выпусков нет)"
        if any(probe.spa_markers for probe in self.probes):
            return "Tier 3 (JS SPA)"
        return "Tier 3/4 (нет документов на странице)"


@dataclass(frozen=True, slots=True)
class ReconReport:
    """Итог разведки всех площадок с человекочитаемым отчётом."""

    reports: tuple[TargetReport, ...]

    def as_lines(self) -> list[str]:
        """Строки отчёта для консоли (сводка по площадкам + таблица)."""
        lines: list[str] = []
        for report in self.reports:
            lines.extend(render_report(report))
            lines.append("")
        lines.extend(render_summary(self.reports))
        return lines


def build_http_settings(settings: Settings, *, timeout_seconds: float) -> HttpSettings:
    """Транспорт разведки: короткий таймаут, один запрос без ретраев, TLS включён."""
    bundle = settings.resolved_market_ca_bundle
    return HttpSettings(
        timeout_seconds=timeout_seconds,
        max_retries=1,
        backoff_seconds=0.0,
        user_agent=settings.market_http_user_agent,
        verify_tls=settings.market_http_verify_tls,
        ca_bundle=str(bundle) if bundle is not None else None,
    )


def classify_kind(content_type: str, body: bytes) -> str:
    """Определить тип ответа: ``html`` / ``json`` / ``pdf`` / ``other``."""
    head = body[:2048].lstrip().lower()
    if "json" in content_type or head.startswith((b"{", b"[")):
        return "json"
    if "html" in content_type or head.startswith((b"<!doctype", b"<html", b"<head")):
        return "html"
    if "pdf" in content_type or body.startswith(b"%PDF-"):
        return "pdf"
    return "other"


def detect_waf_marker(html: str, *, status: int, final_url: str) -> str | None:
    """Найти признак WAF/капчи/авторизации на странице (``None`` — не найден)."""
    lowered = html.lower()
    for marker, label in _WAF_MARKERS:
        if marker in lowered:
            return label
    if status in {401, 403}:
        return f"http-{status}"
    if "login" in final_url.lower() or "signin" in final_url.lower():
        return "redirect-login"
    return None


def count_json_records(body: bytes) -> int | None:
    """Сколько элементов в JSON-ответе (без печати и разбора полей)."""
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if isinstance(payload, (list, dict)):
        return len(payload)
    return None


def pdf_fields(document: PdfDocument) -> tuple[str, ...]:
    """Какие ключевые реквизиты выпуска встречаются в тексте PDF."""
    text = document.joined_text()
    return tuple(name for name, pattern in _PDF_FIELD_PATTERNS if pattern.search(text))


def pick_pdf_link(links: Sequence[ExtractedLink]) -> ExtractedLink | None:
    """Выбрать один образец PDF: предпочтительно «решение о выпуске»."""
    pdfs = [link for link in links if link.is_pdf]
    if not pdfs:
        return None
    for link in pdfs:
        haystack = f"{link.text} {link.url}".lower()
        if "решение" in haystack or "decision" in haystack:
            return link
    return pdfs[0]


async def probe_url(client: MarketHttpClient, url: str) -> UrlProbe:
    """Один GET: статус, финальный URL, тип, документы, признаки SPA/WAF."""
    try:
        response = await client.get_response(url, raise_for_status=False)
    except MarketHttpError as exc:
        return UrlProbe(
            request_url=url,
            final_url=url,
            status=0,
            content_type="",
            size_bytes=0,
            kind="error",
            error=_short(str(exc), 120),
        )

    body = response.content
    content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
    kind = classify_kind(content_type, body)
    final_url = str(response.url)
    status = response.status_code

    links: tuple[ExtractedLink, ...] = ()
    table_rows = 0
    spa_markers: tuple[str, ...] = ()
    api_candidates: tuple[str, ...] = ()
    waf_marker: str | None = None
    records: int | None = None

    if kind == "html":
        text = response.text
        links = tuple(extract_document_links(text, final_url))
        table_rows = len(extract_text_blocks(text, "table tr"))
        spa_markers = detect_spa_markers(text)
        api_candidates = tuple(guess_api_endpoints(text))
        waf_marker = detect_waf_marker(text, status=status, final_url=final_url)
    elif kind == "json":
        records = count_json_records(body)

    return UrlProbe(
        request_url=url,
        final_url=final_url,
        status=status,
        content_type=content_type,
        size_bytes=len(body),
        kind=kind,
        links=links,
        table_rows=table_rows,
        spa_markers=spa_markers,
        waf_marker=waf_marker,
        api_candidates=api_candidates,
        records=records,
    )


async def sample_pdf(client: MarketHttpClient, link: ExtractedLink, reader: PdfReader) -> PdfSample:
    """Скачать один PDF в память и определить: текстовый слой, скан, реквизиты."""
    try:
        data = await client.get_bytes(link.url)
    except MarketHttpError as exc:
        return PdfSample(url=link.url, size_bytes=0, ok=False, error=_short(str(exc), 120))
    if not data.startswith(b"%PDF-"):
        return PdfSample(
            url=link.url,
            size_bytes=len(data),
            ok=False,
            error="ответ без сигнатуры %PDF-",
        )
    try:
        document = reader.read(data)
    except PdfReaderError as exc:
        return PdfSample(url=link.url, size_bytes=len(data), ok=False, error=_short(str(exc), 120))
    return PdfSample(
        url=link.url,
        size_bytes=len(data),
        ok=True,
        is_scanned=document.is_scanned,
        page_count=document.page_count,
        total_chars=document.total_chars,
        fields=pdf_fields(document),
    )


async def recon_target(
    client: MarketHttpClient,
    target: ReconTarget,
    *,
    reader: PdfReader,
    skip_pdf: bool,
) -> TargetReport:
    """Проверить площадку: 1–2 страницы раскрытия + один образец PDF."""
    probes: list[UrlProbe] = []
    for url in target.urls:
        probes.append(await probe_url(client, url))
        await asyncio.sleep(REQUEST_PAUSE_SECONDS)
    base = TargetReport(target=target, probes=tuple(probes))
    if skip_pdf:
        return base
    link = pick_pdf_link(base.links)
    if link is None:
        return base
    return TargetReport(
        target=target,
        probes=base.probes,
        pdf_sample=await sample_pdf(client, link, reader),
    )


def select_targets(only: Sequence[str]) -> tuple[ReconTarget, ...]:
    """Отобрать площадки по слагам (пустой список — все)."""
    if not only:
        return TARGETS
    wanted = {slug.strip().lower() for slug in only if slug.strip()}
    known = {target.slug for target in TARGETS}
    unknown = wanted - known
    if unknown:
        available = ", ".join(sorted(known))
        msg = f"неизвестные площадки: {', '.join(sorted(unknown))}; доступны: {available}"
        raise SystemExit(msg)
    return tuple(target for target in TARGETS if target.slug in wanted)


def render_report(report: TargetReport) -> list[str]:
    """Строки отчёта по одной площадке (сводка, без дампа HTML/JSON)."""
    target = report.target
    suffix = " — уже подключён" if target.connected else ""
    lines = [f"[{target.slug}] {target.name}{suffix}"]

    for probe in report.probes:
        if probe.error:
            lines.append(f"  GET {probe.request_url} -X-> {probe.error}")
            continue
        head = (
            f"  GET {probe.request_url} -> {probe.status} {probe.kind} "
            f"({_human_size(probe.size_bytes)})"
        )
        if probe.final_url.rstrip("/") != probe.request_url.rstrip("/"):
            head += f" => {_short(probe.final_url, 80)}"
        lines.append(head)
        if probe.records is not None:
            lines.append(f"    записей в JSON: {probe.records}")
        if probe.kind == "html":
            lines.append(
                f"    документы: pdf {len(probe.pdf_links)}, строк таблиц {probe.table_rows}, "
                f"SPA: {', '.join(probe.spa_markers) or 'нет'}, "
                f"WAF: {probe.waf_marker or 'нет'}"
            )
        if probe.api_candidates:
            lines.append(f"    API-кандидаты: {', '.join(probe.api_candidates[:SAMPLE_URLS])}")

    samples = [link.url for link in report.links][:SAMPLE_URLS]
    if samples:
        lines.append("    примеры документов: " + " | ".join(samples))
    lines.append(
        f"    итого документов: pdf {report.pdf_count}, архивов {report.archive_count}, "
        f"подписей {report.signature_count}"
    )
    sample = report.pdf_sample
    if sample is not None:
        if sample.ok:
            kind = "СКАН" if sample.is_scanned else "текстовый"
            fields = ", ".join(sample.fields) or "нет"
            lines.append(
                f"    PDF {_human_size(sample.size_bytes)}, страниц {sample.page_count}, "
                f"{kind}, реквизиты: {fields}"
            )
        else:
            lines.append(f"    PDF {_short(sample.url, 70)} — ошибка: {sample.error}")
    lines.append(f"    вердикт: {report.suggested_tier()}")
    statuses = {probe.status for probe in report.probes}
    if statuses & {403, 429}:
        lines.append("    (403/429 у публичных каталогов часто rate-limit — повторите позже)")
    return lines


def render_summary(reports: Sequence[TargetReport]) -> list[str]:
    """Компактная итоговая таблица по всем площадкам."""
    lines = ["Сводка (статус страниц | документов | эвристический tier):"]
    for report in reports:
        statuses = ",".join(str(probe.status) for probe in report.probes) or "err"
        lines.append(
            f"  {report.target.slug:<12} {statuses:<10} "
            f"pdf {report.pdf_count:>3} архив {report.archive_count:>3} "
            f"подпись {report.signature_count:>3}  {report.suggested_tier()}"
        )
    return lines


def _short(value: str, limit: int = 90) -> str:
    """Обрезать строку для консоли (длинные URL/тексты не нужны целиком)."""
    text = normalize_whitespace(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _human_size(size_bytes: int) -> str:
    """Размер в человекочитаемом виде."""
    if size_bytes >= 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} МБ"
    if size_bytes >= 1024:
        return f"{size_bytes / 1024:.0f} КБ"
    return f"{size_bytes} Б"


async def run_recon(
    settings: Settings | None = None,
    *,
    only: tuple[str, ...] = (),
    skip_pdf: bool = False,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> ReconReport:
    """Прогнать разведку по выбранным площадкам (по умолчанию — по всем)."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    # httpx пишет INFO на каждый запрос — разведке нужен только её собственный отчёт.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    targets = select_targets(only)
    reader = PdfReader()
    reports: list[TargetReport] = []
    http_settings = build_http_settings(app_settings, timeout_seconds=timeout_seconds)
    async with MarketHttpClient(http_settings) as client:
        for target in targets:
            report = await recon_target(client, target, reader=reader, skip_pdf=skip_pdf)
            reports.append(report)
            logger.debug("recon_target_done", slug=target.slug, tier=report.suggested_tier())
    logger.info("recon_finished", targets=len(reports), skip_pdf=skip_pdf)
    return ReconReport(reports=tuple(reports))


def main() -> None:
    """CLI: разведка площадок ОИС с печатью компактного отчёта."""
    parser = argparse.ArgumentParser(
        description="Разведка площадок ОИС: HTML/JSON/SPA и образец PDF (без записи в БД)"
    )
    slugs = ", ".join(target.slug for target in TARGETS)
    parser.add_argument(
        "--only",
        default="",
        help=f"Слаги площадок через запятую (по умолчанию все): {slugs}",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Таймаут одного запроса, секунды (по умолчанию {DEFAULT_TIMEOUT_SECONDS:.0f})",
    )
    parser.add_argument(
        "--skip-pdf",
        action="store_true",
        help="Не скачивать образец PDF (только HTML/JSON-разметка)",
    )
    args = parser.parse_args()
    only: tuple[str, ...] = tuple(
        part.strip() for part in str(args.only).split(",") if part.strip()
    )
    report = asyncio.run(
        run_recon(
            only=only,
            skip_pdf=bool(args.skip_pdf),
            timeout_seconds=max(1.0, float(args.timeout)),
        )
    )
    print("Разведка площадок ОИС (этап 3А-1):")
    for line in report.as_lines():
        print(line)


if __name__ == "__main__":
    main()
