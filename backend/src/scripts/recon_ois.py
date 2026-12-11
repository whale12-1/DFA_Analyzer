"""Компактная разведка площадок ОИС (этапы 3А-1 и 3Г-1): 1–2 запроса на площадку.

Скрипт отвечает на один вопрос: **как подключать площадку** — прямым HTML-разбором
(`ingestion.html`), JSON-API, Playwright или она вообще закрыта. Ничего не пишет
в БД и не сохраняет файлы: HTML разбирается в памяти, PDF скачивается один раз
в память и прогоняется через `extraction.reader.PdfReader` (если прямого PDF нет,
а есть архив — распаковывается `ingestion.archive`).

Список площадок — полный реестр операторов информационных систем ЦБ РФ
(`https://www.cbr.ru/vfs/finmarkets/files/supervision/list_ois.xlsx`, 25 операторов
на 11.12.2026): 5 уже подключённых идут как контрольный образец, 20 оставшихся —
цель разведки этапа 3Г-1.

Запуск::

    cd backend; uv run python -m scripts.recon_ois
    cd backend; uv run python -m scripts.recon_ois --remaining
    cd backend; uv run python -m scripts.recon_ois --only atomyze,spbexchange
    cd backend; uv run python -m scripts.recon_ois --skip-pdf --timeout 10

Что печатается (строго сводка, без дампа HTML/JSON):

* HTTP-статус и финальный URL после редиректов, тип содержимого, размер;
* признаки JS-приложения (`__NEXT_DATA__`, `<div id="root">`), WAF/капчи;
* количество найденных документов (PDF/архивы/подписи) и строк таблиц;
* 2–3 примера URL документов и кандидаты в JSON-API;
* распознанный формат площадки (`JSON API` / `Static HTML` / `HTML + ZIP` /
  `JS SPA` / `Пусто` / `WAF/Auth`);
* результат проверки **одного** образца: прямой PDF или PDF из zip — сигнатура,
  страницы, `is_scanned`, наличие ИНН/ОГРН/ставки/номинала/графика;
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
from urllib.parse import unquote

import structlog

from core.config import Settings, get_settings
from core.logging import configure_logging
from extraction.reader import PdfDocument, PdfReader, PdfReaderError
from ingestion.archive import ArchiveError, extract_pdf_from_zip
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
#: Страница меньше этого размера без документов считается стабом JS-приложения.
_SPA_STUB_BYTES = 20_000


@dataclass(frozen=True, slots=True)
class ReconTarget:
    """Площадка ОИС и её публичные страницы раскрытия (1–2 адреса)."""

    slug: str
    name: str
    urls: tuple[str, ...]
    #: Уже подключённый источник — проверяется как контрольный образец.
    connected: bool = False


#: Полный реестр операторов ИС ЦБ РФ (25 ОИС, снимок 11.12.2026).
#: Сначала подключённые площадки (контрольный образец), затем 20 оставшихся.
TARGETS: Final[tuple[ReconTarget, ...]] = (
    # --- подключены (этапы 2Б, 3А-2, 3А-4) ---
    ReconTarget("tokeon", "Токеон (ООО «Токены»)", ("https://partnerapi.tokeon.ru/dfa",), True),
    ReconTarget(
        "cfahub", "ЦФА Хаб (ООО «Блокчейн Хаб»)", ("https://cfahub.ru/api/Emission",), True
    ),
    ReconTarget("spbexchange", "СПБ Биржа (ПАО)", ("https://ois.spbexchange.ru/",), True),
    ReconTarget(
        "vtb",
        "Банк ВТБ (ПАО)",
        ("https://www.vtb.ru/ir/disclosure/dfa/", "https://www.vtbtoken.ru/CFA/"),
        True,
    ),
    ReconTarget("atomize", "Атомайз (ООО)", ("https://atomyze.ru/oper-docs/releases",), True),
    # --- 20 оставшихся площадок реестра ЦБ ---
    ReconTarget("sber", "Сбер (ПАО Сбербанк)", ("https://dfa.sber.ru/",)),
    ReconTarget(
        "lighthouse",
        "Лайтхаус (ООО) — cfa.digital",
        ("https://www.cfa.digital/disclosure",),
    ),
    ReconTarget("atoken", "А-Токен (АО «Альфа-Банк»)", ("https://alfabank.ru/corporate/a-token/",)),
    ReconTarget(
        "masterchain",
        "Мастерчейн (ООО «Системы распределенного реестра»)",
        ("https://www.masterchain.ru/products/digital_assets/",),
    ),
    ReconTarget(
        "evrofinance",
        "Еврофинанс Моснарбанк (АКБ «Моснарбанк»)",
        ("https://efbank.ru/finassets/release_dfa/", "https://www.mosnarbank.ru/"),
    ),
    ReconTarget("nsd", "НРД (НКО АО)", ("https://www.nsd.ru/",)),
    ReconTarget("tbank", "Т-Банк (АО «ТБанк»)", ("https://www.tbank.ru/invest/promo/dfa/",)),
    ReconTarget("tokenique", "Токеник (ООО)", ("https://tokenique.org/",)),
    ReconTarget(
        "vtbcapital",
        "ВТБ Капитал Трейдинг (ООО)",
        ("https://www.vtbcapital.ru/about/information-disclosure/dfa/",),
    ),
    ReconTarget(
        "mrz",
        "МРЦ (АО «Межрегиональный регистраторский центр»)",
        ("https://mrz.ru/company/raskrytie-informatsii-o-platforme-tsfa/",),
    ),
    ReconTarget("bcs", "БКС (ООО «Компания БКС»)", ("https://bcs.ru/",)),
    ReconTarget("sinara", "Банк Синара (АО)", ("https://sinara.ru/raskrytie-informacii",)),
    ReconTarget(
        "madrigal",
        "Мадригал ОИС (ООО) — цфа-мадригал.рф",
        ("https://xn----7sbbaof2a0ad6bzbx.xn--p1ai/disclosure",),
    ),
    ReconTarget(
        "gazprombank", "Газпромбанк (Банк ГПБ АО)", ("https://gazprombank.ru/personal/page/cfa/",)
    ),
    ReconTarget("status", "СТАТУС (АО) — dfa.rostatus.ru", ("https://www.dfa.rostatus.ru/",)),
    ReconTarget("uralsib", "Банк Уралсиб (ПАО)", ("https://uralsib.ru/investicii/cfa",)),
    ReconTarget("sputnik", "Спутник ЦФА (ООО)", ("https://sputnik-cfa.ru/",)),
    ReconTarget("ozon", "Озон Банк (ООО)", ("https://finance.ozon.ru/docs/disclosure",)),
    ReconTarget("vaultary", "Волтари (АО) — dfa.vaultary.ru", ("https://dfa.vaultary.ru/",)),
    ReconTarget(
        "spimex", "Петербургская биржа (АО СПбМТСБ)", ("https://spimex.com/about/disclosure_info/",)
    ),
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

#: WAF-признаки, означающие, что каталог закрыт авторизацией (Tier 4).
_AUTH_MARKERS: Final[frozenset[str]] = frozenset({"auth-required", "auth-form", "redirect-login"})

#: Подпись «Решение о выпуске» в тексте ссылки или имени файла.
#: Учитываются латинские вкрапления в кириллице (`Решениe`) и транслит имени файла.
_DECISION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"решени\w*\s+(?:о|об)\s+(?:выпуск|эмисси)|reshenie[\s_-]*o[\s_-]*vypuske|issue[\s_-]*decision",
    re.IGNORECASE,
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
    """Разбор одного скачанного образца (в память, без сохранения на диск)."""

    url: str
    size_bytes: int
    ok: bool
    is_scanned: bool | None = None
    page_count: int | None = None
    total_chars: int | None = None
    fields: tuple[str, ...] = ()
    error: str | None = None
    #: Откуда взят PDF: ``pdf`` — прямая ссылка, ``zip`` — распакован из архива.
    source: str = "pdf"
    #: Имя файла внутри архива (только для ``source == "zip"``).
    entry_name: str | None = None


def is_decision_link(link: ExtractedLink) -> bool:
    """Ссылка подписана как «Решение о выпуске» — по тексту или по имени файла.

    Часть площадок публикует документы с текстом-ссылкой «Скачать», поэтому
    решение определяется и по URL (после ``unquote``: кириллица в пути бывает
    закодирована процент-последовательностями).
    """
    haystack = f"{link.text} {unquote(link.url)}"
    return _DECISION_PATTERN.search(haystack) is not None


@dataclass(frozen=True, slots=True)
class TargetReport:
    """Сводка по площадке: пробы страниц + образец документа + эвристический Tier."""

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
    def auth_gated(self) -> bool:
        """Каталог закрыт авторизацией: есть форма входа и при этом нет содержимого.

        Признак «войдите в личный кабинет» встречается и в подвале публичной
        страницы (Т-Банк, СПбМТСБ), поэтому решающим он становится только когда
        на странице нет ни документов, ни строк таблиц.
        """
        if not any(probe.waf_marker in _AUTH_MARKERS for probe in self.probes):
            return False
        return not self.links and not any(probe.table_rows for probe in self.probes)

    @property
    def decision_count(self) -> int:
        """Сколько ссылок подписаны как «Решение о выпуске»."""
        return sum(1 for link in self.links if is_decision_link(link))

    @property
    def decision_pdf_count(self) -> int:
        """Сколько решений выпуска доступны прямым PDF (без распаковки/конвертации)."""
        return sum(1 for link in self.links if link.is_pdf and is_decision_link(link))

    def detected_format(self) -> str:
        """Распознанный формат раскрытия площадки (для карты рынка).

        Возвращает одну из подписей: ``JSON API``, ``Static HTML``,
        ``HTML + PDF решений``, ``HTML + ZIP``, ``HTML + PDF/ZIP``,
        ``HTML + DOCX``, ``JS SPA``, ``Пусто``, ``WAF/Auth``.
        """
        if not self.probes or all(probe.status in {0, 401, 403} for probe in self.probes):
            return "WAF/Auth"
        if self.auth_gated:
            return "WAF/Auth"
        if any(probe.kind == "json" for probe in self.probes):
            return "JSON API"
        if not self.links:
            if any(probe.spa_markers for probe in self.probes):
                return "JS SPA (каталог за JS)"
            if all(probe.kind == "html" for probe in self.probes):
                if max(probe.size_bytes for probe in self.probes) < _SPA_STUB_BYTES:
                    return "JS SPA (стаб)"
                return "Пусто (0 документов)"
            return "Нет документов"
        if self.decision_pdf_count and self.archive_count:
            return "HTML + PDF/ZIP решений"
        if self.decision_pdf_count:
            return "HTML + PDF решений"
        if self.archive_count and self.decision_count:
            return "HTML + ZIP решений"
        if self.archive_count:
            return "HTML + ZIP"
        if self.decision_count:
            return "HTML + DOCX"
        if any(probe.spa_markers for probe in self.probes):
            return "JS SPA + правила"
        if self.pdf_count:
            return "Static HTML (правила/прочее)"
        return "Static HTML (без решений)"

    def suggested_tier(self) -> str:
        """Эвристическая категория сложности подключения (Tier 1–4).

        Это стартовая гипотеза для отчёта: окончательная категория — в
        `docs/ois-connectors.md` §§9–10, где учтены ручные проверки.
        """
        if not self.probes or all(probe.status in {0, 401, 403} for probe in self.probes):
            return "Tier 4 (WAF/Auth)"
        if self.auth_gated:
            return "Tier 4 (WAF/Auth)"
        if any(probe.kind == "json" for probe in self.probes):
            return "Tier 1 (JSON API)"
        if self.decision_pdf_count and self.decision_pdf_count * 2 >= max(1, self.decision_count):
            return "Tier 1 (HTML + PDF решений)"
        if self.archive_count:
            return "Tier 2 (HTML + архивы)"
        if self.decision_count:
            return "Tier 2 (HTML + Word/другие форматы)"
        if self.pdf_count:
            return "Tier 3/4 (документы есть, каталога выпусков нет)"
        if any(probe.spa_markers for probe in self.probes):
            return "Tier 3 (JS SPA)"
        return "Tier 4 (0 публичных выпусков)"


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
        if is_decision_link(link):
            return link
    return pdfs[0]


def pick_archive_link(links: Sequence[ExtractedLink]) -> ExtractedLink | None:
    """Выбрать один образец архива: предпочтительно с «решением» в имени."""
    archives = [link for link in links if link.is_archive]
    if not archives:
        return None
    for link in archives:
        if is_decision_link(link):
            return link
    return archives[0]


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


async def sample_archive(
    client: MarketHttpClient, link: ExtractedLink, reader: PdfReader
) -> PdfSample:
    """Скачать архив в память, распаковать решение о выпуске и разобрать PDF.

    Многие площадки публикуют решение только архивом (`.zip` с PDF и `.sig`),
    поэтому разведке нужен тот же путь, что и коннекторам: `ingestion.archive`.
    """
    try:
        data = await client.get_bytes(link.url)
    except MarketHttpError as exc:
        return PdfSample(
            url=link.url, size_bytes=0, ok=False, source="zip", error=_short(str(exc), 120)
        )
    if not data.startswith(b"PK"):
        return PdfSample(
            url=link.url,
            size_bytes=len(data),
            ok=False,
            source="zip",
            error="ответ без сигнатуры PK (не zip)",
        )
    try:
        entry_name, pdf_bytes = extract_pdf_from_zip(data)
    except ArchiveError as exc:
        return PdfSample(
            url=link.url,
            size_bytes=len(data),
            ok=False,
            source="zip",
            error=_short(str(exc), 120),
        )
    try:
        document = reader.read(pdf_bytes)
    except PdfReaderError as exc:
        return PdfSample(
            url=link.url,
            size_bytes=len(pdf_bytes),
            ok=False,
            source="zip",
            entry_name=entry_name,
            error=_short(str(exc), 120),
        )
    return PdfSample(
        url=link.url,
        size_bytes=len(pdf_bytes),
        ok=True,
        is_scanned=document.is_scanned,
        page_count=document.page_count,
        total_chars=document.total_chars,
        fields=pdf_fields(document),
        source="zip",
        entry_name=entry_name,
    )


def pick_sample_link(report: TargetReport) -> tuple[str, ExtractedLink] | None:
    """Выбрать один образец для скачивания: ``("pdf" | "zip", ссылка)``.

    Приоритет: прямой PDF «решения о выпуске» → архив (часто только в нём лежит
    решение, как у МРЦ) → любой PDF (правила, тарифы).
    """
    pdf = pick_pdf_link(report.links)
    if pdf is not None and is_decision_link(pdf):
        return ("pdf", pdf)
    archive = pick_archive_link(report.links)
    if archive is not None:
        return ("zip", archive)
    if pdf is not None:
        return ("pdf", pdf)
    return None


async def sample_document(
    client: MarketHttpClient, report: TargetReport, reader: PdfReader
) -> PdfSample | None:
    """Один образец документа: прямой PDF решения, иначе PDF из архива.

    Архивов бывает несколько (у МРЦ рядом лежат `Спитзмар.zip` без PDF решения и
    `Элемент_Лизинг.zip` с ним), поэтому при неудаче делается **одна** повторная
    попытка со следующим архивом — разведка не должна выкачивать всё подряд.
    """
    picked = pick_sample_link(report)
    if picked is None:
        return None
    source, link = picked
    if source == "pdf":
        return await sample_pdf(client, link, reader)
    sample = await sample_archive(client, link, reader)
    if sample.ok:
        return sample
    alternatives = [
        candidate
        for candidate in report.links
        if candidate.is_archive and candidate.url != link.url
    ]
    if not alternatives:
        return sample
    retry = await sample_archive(client, alternatives[0], reader)
    return retry if retry.ok else sample


async def recon_target(
    client: MarketHttpClient,
    target: ReconTarget,
    *,
    reader: PdfReader,
    skip_pdf: bool,
) -> TargetReport:
    """Проверить площадку: 1–2 страницы раскрытия + один образец документа."""
    probes: list[UrlProbe] = []
    for url in target.urls:
        probes.append(await probe_url(client, url))
        await asyncio.sleep(REQUEST_PAUSE_SECONDS)
    base = TargetReport(target=target, probes=tuple(probes))
    if skip_pdf:
        return base
    sample = await sample_document(client, base, reader)
    if sample is None:
        return base
    return TargetReport(target=target, probes=base.probes, pdf_sample=sample)


def select_targets(
    only: Sequence[str],
    *,
    remaining_only: bool = False,
) -> tuple[ReconTarget, ...]:
    """Отобрать площадки по слагам (пустой список — все; ``remaining_only`` — 20 новых)."""
    targets = TARGETS
    if remaining_only:
        targets = tuple(target for target in targets if not target.connected)
    if not only:
        return targets
    wanted = {slug.strip().lower() for slug in only if slug.strip()}
    known = {target.slug for target in TARGETS}
    unknown = wanted - known
    if unknown:
        available = ", ".join(sorted(known))
        msg = f"неизвестные площадки: {', '.join(sorted(unknown))}; доступны: {available}"
        raise SystemExit(msg)
    return tuple(target for target in targets if target.slug in wanted)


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
        f"подписей {report.signature_count}, решений {report.decision_count}"
    )
    lines.append(f"    формат: {report.detected_format()}")
    sample = report.pdf_sample
    if sample is not None:
        origin = "PDF из zip" if sample.source == "zip" else "PDF"
        if sample.entry_name:
            origin += f" «{_short(sample.entry_name, 40)}»"
        if sample.ok:
            kind = "СКАН" if sample.is_scanned else "текстовый"
            fields = ", ".join(sample.fields) or "нет"
            lines.append(
                f"    {origin} {_human_size(sample.size_bytes)}, страниц {sample.page_count}, "
                f"{kind}, реквизиты: {fields}"
            )
        else:
            lines.append(f"    {origin} {_short(sample.url, 70)} — ошибка: {sample.error}")
    lines.append(f"    вердикт: {report.suggested_tier()}")
    statuses = {probe.status for probe in report.probes}
    if statuses & {403, 429}:
        lines.append("    (403/429 у публичных каталогов часто rate-limit — повторите позже)")
    return lines


def render_summary(reports: Sequence[TargetReport]) -> list[str]:
    """Компактная итоговая таблица по всем площадкам."""
    lines = ["Сводка (статус | документы | формат | эвристический tier):"]
    for report in reports:
        statuses = ",".join(str(probe.status) for probe in report.probes) or "err"
        lines.append(
            f"  {report.target.slug:<13} {statuses:<10} "
            f"pdf {report.pdf_count:>3} zip {report.archive_count:>2} "
            f"реш {report.decision_count:>3}  {report.detected_format():<28} "
            f"{report.suggested_tier()}"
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
    remaining_only: bool = False,
    skip_pdf: bool = False,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> ReconReport:
    """Прогнать разведку по выбранным площадкам (по умолчанию — по всем 25)."""
    app_settings = settings or get_settings()
    configure_logging(app_settings)
    # httpx пишет INFO на каждый запрос — разведке нужен только её собственный отчёт.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    targets = select_targets(only, remaining_only=remaining_only)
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
        "--remaining",
        action="store_true",
        help="Только 20 площадок реестра, которые ещё не подключены (без 5 эталонных)",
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
        help="Не скачивать образец документа (только HTML/JSON-разметка)",
    )
    args = parser.parse_args()
    only: tuple[str, ...] = tuple(
        part.strip() for part in str(args.only).split(",") if part.strip()
    )
    report = asyncio.run(
        run_recon(
            only=only,
            remaining_only=bool(args.remaining),
            skip_pdf=bool(args.skip_pdf),
            timeout_seconds=max(1.0, float(args.timeout)),
        )
    )
    title = "Разведка 20 оставшихся ОИС" if args.remaining else "Разведка площадок ОИС"
    print(f"{title} (этап 3Г-1):")
    for line in report.as_lines():
        print(line)


if __name__ == "__main__":
    main()
