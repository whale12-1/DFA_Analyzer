"""Переиспользуемый разбор HTML-страниц раскрытия ОИС (этап 3А-1).

Модуль **не делает сетевых вызовов**: он получает уже скачанный HTML и отдаёт
структурированный результат. Поэтому его одинаково используют коннекторы
новых площадок (этап 3А-2) и разведка доступности (`scripts.recon_ois`),
а тесты работают на сохранённых страницах без сети.

Что умеет:

* находить ссылки на документы выпуска (``.pdf``, архивы ``.zip``/``.rar``,
  подписи ``.sig``/``.p7s``) и ссылки с текстом «Решение о выпуске»,
  корректно резолвя относительные адреса от ``base_url``;
* безопасно вытаскивать очищенные текстовые блоки по CSS-селектору
  (строки таблиц выпусков, карточки параметров) — «безопасно» означает,
  что битый селектор возвращает пустой список, а не роняет разбор;
* собирать строки таблиц раскрытия вместе с ссылками строки
  (:func:`extract_table_rows`) — так устроены каталоги МРЦ и Мадригал ОИС,
  где решение о выпуске привязано к строке «эмитент / дата / статус»;
* распознавать маркеры SPA/встроенного JSON и кандидатов в JSON-API, чтобы
  разведка отличала статический HTML от JS-приложения.

Парсер — ``lxml`` через BeautifulSoup (``bs4``). Прямой импорт ``lxml`` не
нужен: HTML площадок ОИС слишком «грязный» для html.parser.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final
from urllib.parse import urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

__all__ = [
    "ARCHIVE_SUFFIXES",
    "DECISION_TEXT_MARKERS",
    "PDF_SUFFIXES",
    "SIGNATURE_SUFFIXES",
    "ExtractedLink",
    "TableRow",
    "detect_spa_markers",
    "extract_document_links",
    "extract_table_rows",
    "extract_text_blocks",
    "guess_api_endpoints",
    "normalize_whitespace",
    "resolve_link",
]

#: Расширения PDF-документов выпуска.
PDF_SUFFIXES: Final[tuple[str, ...]] = (".pdf",)
#: Архивы: часть площадок публикует решение о выпуске только архивом.
ARCHIVE_SUFFIXES: Final[tuple[str, ...]] = (".zip", ".rar", ".7z", ".tar", ".gz", ".tgz")
#: Отсоединённые подписи (не документ, но признак «здесь публикуют решения»).
SIGNATURE_SUFFIXES: Final[tuple[str, ...]] = (".sig", ".p7s", ".p7m")

#: Текстовые маркеры ссылки на решение о выпуске (сравнение в нижнем регистре).
DECISION_TEXT_MARKERS: Final[tuple[str, ...]] = (
    "решение о выпуске",
    "решения о выпуске",
    "решение об эмиссии",
    "решения об эмиссии",
    "issue decision",
)

#: Схемы и префиксы ссылок, которые не являются адресами документов.
_SKIPPED_PREFIXES: Final[tuple[str, ...]] = (
    "#",
    "javascript:",
    "mailto:",
    "tel:",
    "data:",
    "about:",
)

#: Признаки JS-приложения (встроенный JSON или пустой контейнер монтирования).
_SPA_MARKERS: Final[tuple[str, ...]] = (
    "__NEXT_DATA__",
    "__NUXT__",
    "__INITIAL_STATE__",
    "__APOLLO_STATE__",
    "webpackJsonp",
)
_SPA_ROOT_CONTAINER: Final = re.compile(r"""id=["'](root|app|__next)["']""")

#: Кандидаты в JSON-эндпоинты, упомянутые в HTML/инлайн-скриптах.
_API_PATTERN: Final = re.compile(
    r"""["'`](?P<url>(?:https?://[^"'`\s]+)?/api/[A-Za-z0-9._~\-/{}$%:?=&]+)["'`]"""
)
_JSON_PATTERN: Final = re.compile(
    r"""["'`](?P<url>(?:https?://[^"'`\s]+)?/[A-Za-z0-9._~\-/{}$%:?=&]+\.json)["'`]"""
)

_WHITESPACE: Final = re.compile(r"\s+")


@dataclass(frozen=True, slots=True)
class ExtractedLink:
    """Ссылка на документ, найденная на странице раскрытия ОИС."""

    #: Абсолютный адрес (относительные ссылки уже склеены с ``base_url``).
    url: str
    #: Видимый текст ссылки, нормализованные пробелы (может быть пустым).
    text: str
    #: Ссылка ведёт на PDF.
    is_pdf: bool
    #: Ссылка ведёт на архив (``.zip``/``.rar``/…).
    is_archive: bool

    @property
    def is_signature(self) -> bool:
        """Ссылка ведёт на отсоединённую подпись (``.sig``/``.p7s``)."""
        return _suffix(self.url) in SIGNATURE_SUFFIXES

    @property
    def file_name(self) -> str:
        """Имя файла из адреса (для ``raw_documents`` и логов)."""
        path = urlsplit(self.url).path
        return path.rsplit("/", 1)[-1] or "document"


@dataclass(frozen=True, slots=True)
class TableRow:
    """Строка таблицы раскрытия ОИС: тексты ячеек и ссылки внутри строки.

    Каталоги-таблицы (МРЦ, Мадригал ОИС) публикуют решение о выпуске не отдельным
    блоком, а ячейкой строки «эмитент / объём / дата / статус / документ».
    Ячейки и ссылки собираются вместе, чтобы коннектор не склеивал строки по
    порядку в документе (у площадок бывают вложенные таблицы).
    """

    #: Тексты ячеек (`td`/`th`) в порядке разметки, пробелы нормализованы.
    cells: tuple[str, ...]
    #: Ссылки строки в порядке разметки (абсолютные адреса, дубли убраны).
    links: tuple[ExtractedLink, ...] = ()

    @property
    def text(self) -> str:
        """Все ячейки одной строкой — удобно искать дату и статус."""
        return normalize_whitespace(" ".join(self.cells))


def normalize_whitespace(value: str) -> str:
    """Схлопнуть любые пробелы (включая ``\\u00a0``) и обрезать края."""
    return _WHITESPACE.sub(" ", value).strip()


def resolve_link(href: str, base_url: str) -> str | None:
    """Привести ``href`` к абсолютному http(s)-адресу без фрагмента.

    ``None`` — ссылка не является адресом документа (``#``, ``mailto:``,
    ``javascript:`` или не-http схема после склейки).
    """
    candidate = normalize_whitespace(href)
    if not candidate or candidate.lower().startswith(_SKIPPED_PREFIXES):
        return None
    parts = urlsplit(urljoin(base_url, candidate))
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return None
    return urlunsplit(parts._replace(fragment=""))


def extract_document_links(html: str, base_url: str) -> list[ExtractedLink]:
    """Найти на странице ссылки на документы выпуска.

    Отбираются ссылки на ``.pdf``, архивы, подписи и ссылки, чей текст похож
    на «Решение о выпуске». Относительные адреса резолвятся от ``base_url``,
    дубли (по итоговому URL) удаляются, пробелы в тексте нормализуются.
    """
    soup = _make_soup(html)
    seen: set[str] = set()
    links: list[ExtractedLink] = []
    for anchor in soup.find_all("a", href=True):
        href = anchor.get("href")
        if not isinstance(href, str):
            continue
        url = resolve_link(href, base_url)
        if url is None or url in seen:
            continue
        text = normalize_whitespace(anchor.get_text(" "))
        suffix = _suffix(url)
        is_pdf = suffix in PDF_SUFFIXES
        is_archive = suffix in ARCHIVE_SUFFIXES
        if not (is_pdf or is_archive or suffix in SIGNATURE_SUFFIXES or _is_decision_text(text)):
            continue
        seen.add(url)
        links.append(ExtractedLink(url=url, text=text, is_pdf=is_pdf, is_archive=is_archive))
    return links


def extract_table_rows(
    html: str,
    base_url: str,
    selector: str = "table tr",
) -> list[TableRow]:
    """Собрать строки таблицы раскрытия: тексты ячеек + ссылки строки.

    Селектор по умолчанию — «строка любой таблицы». Ссылки строки резолвятся от
    ``base_url`` (без фильтра по расширению: коннектор сам решает, что считать
    документом решения). Как и :func:`extract_text_blocks`, функция не падает на
    чужой вёрстке: битый селектор даёт пустой список.
    """
    soup = _make_soup(html)
    try:
        nodes = soup.select(selector)
    except Exception:
        return []
    rows: list[TableRow] = []
    for node in nodes:
        cells = tuple(normalize_whitespace(cell.get_text(" ")) for cell in node.select("td, th"))
        links: list[ExtractedLink] = []
        seen: set[str] = set()
        for anchor in node.find_all("a", href=True):
            href = anchor.get("href")
            if not isinstance(href, str):
                continue
            url = resolve_link(href, base_url)
            if url is None or url in seen:
                continue
            seen.add(url)
            suffix = _suffix(url)
            links.append(
                ExtractedLink(
                    url=url,
                    text=normalize_whitespace(anchor.get_text(" ")),
                    is_pdf=suffix in PDF_SUFFIXES,
                    is_archive=suffix in ARCHIVE_SUFFIXES,
                )
            )
        rows.append(TableRow(cells=cells, links=tuple(links)))
    return rows


def extract_text_blocks(html: str, selector: str) -> list[str]:
    """Собрать очищенные тексты узлов по CSS-селектору.

    Пустые блоки отбрасываются, порядок документа сохраняется (важно для
    подсчёта строк таблицы). Некорректный селектор даёт пустой список —
    разбор чужой вёрстки не должен падать из-за опечатки в правиле.
    """
    soup = _make_soup(html)
    try:
        nodes = soup.select(selector)
    except Exception:
        return []
    blocks: list[str] = []
    for node in nodes:
        text = normalize_whitespace(node.get_text(" "))
        if text:
            blocks.append(text)
    return blocks


def detect_spa_markers(html: str) -> tuple[str, ...]:
    """Вернуть признаки JS-приложения: встроенный JSON или пустой корень.

    Пустой результат означает «похоже на серверный HTML»: данные уже в
    разметке, и Playwright не нужен.
    """
    found: list[str] = []
    for marker in _SPA_MARKERS:
        if marker in html:
            found.append(marker)
    root = _SPA_ROOT_CONTAINER.search(html)
    if root is not None:
        found.append(f'<div id="{root.group(1)}">')
    return tuple(dict.fromkeys(found))


def guess_api_endpoints(html: str, *, limit: int = 5) -> list[str]:
    """Найти в HTML/скриптах пути, похожие на JSON-API площадки.

    Это именно **догадки** для разведки: каждого кандидата нужно проверять
    отдельным запросом. Возвращаются абсолютные адреса или пути ``/api/…``.
    """
    if limit <= 0:
        return []
    found: list[str] = []
    for pattern in (_API_PATTERN, _JSON_PATTERN):
        for match in pattern.finditer(html):
            candidate = match.group("url").rstrip(".,;")
            if candidate not in found:
                found.append(candidate)
            if len(found) >= limit:
                return found
    return found


def _make_soup(html: str) -> BeautifulSoup:
    """Разобрать HTML парсером ``lxml`` (быстро и терпимо к битой вёрстке)."""
    return BeautifulSoup(html, "lxml")


def _suffix(url: str) -> str:
    """Расширение файла из пути URL в нижнем регистре (``""``, если нет)."""
    path = urlsplit(url).path.lower()
    name = path.rsplit("/", 1)[-1]
    dot = name.rfind(".")
    return name[dot:] if dot > 0 else ""


def _is_decision_text(text: str) -> bool:
    """Текст ссылки похож на «Решение о выпуске»."""
    lowered = text.lower()
    return any(marker in lowered for marker in DECISION_TEXT_MARKERS)
