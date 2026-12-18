"""Классификация ссылок на «Решение о выпуске» из агрегатора `цфа.рф` (Фаза 1).

Модуль **чистый** (без сети и БД): по адресу из колонки «ссылка на решение»
определяет, как добирать документ, — и, главное, отсекает заведомо
недоступные источники **до** сетевых ретраев. Реальное распределение ссылок
для ~1 340 выпусков ``CFARF-*`` без документа (срез 18.12.2026):

* ~590 записей вообще без ссылки (``empty_url``) и мусор вида ``17,25%``;
* ~260 прямых ZIP А-Токена (``alfabank.servicecdn.ru`` / ``alfabank.st``),
  ~70 PDF/ZIP/DOCX ЦФА Хаб, архивы ВТБ, СТАТУС, НРД, МРЦ — ``direct``;
* ~170 страниц-витрин Токеона ``tokeon.ru/vypuski/<ТИКЕР>`` — ``tokeon_page``
  (PDF добирается через публичный ``partnerapi.tokeon.ru``);
* ~130 просмотрщиков Сбера ``dfa.sber.ru/dfa/view/<id>`` — ``sber_viewer``
  (PDF приходит из ``/api/v2/smart-contract/decision/public``);
* протухшие подписанные ссылки Атомайза ``gw.atomyze.ru/.../stream?h=…``,
  HTML-«флипбуки» ``цфа.рф/reshenie/…`` и ``.rar`` — пропускаются сразу.

Коды :class:`DecisionUrlKind` и :class:`SkipReason` — стабильные строки
(``StrEnum``): в Фазе 3 они станут терминальными статусами документа в БД.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Final
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup

__all__ = [
    "CFARF_HOSTS",
    "MIN_FLIPBOOK_TEXT_CHARS",
    "UNSUPPORTED_EXTENSIONS",
    "DecisionUrlKind",
    "SkipReason",
    "classify_decision_url",
    "extract_flipbook_text",
    "extract_tokeon_html_pdf_url",
    "sber_contract_id",
    "skip_reason_for",
    "tokeon_ticker",
    "tokeon_ticker_index",
]

#: Минимальная длина извлечённого текста HTML5-флипбука `цфа.рф/reshenie/`.
MIN_FLIPBOOK_TEXT_CHARS: Final[int] = 200


class DecisionUrlKind(StrEnum):
    """Тип ссылки на решение о выпуске: способ добора или причина отказа."""

    #: Прямой файл (PDF, DOCX, ZIP или адрес без расширения) — скачать как есть.
    DIRECT = "direct"
    #: Просмотрщик Сбера ``dfa.sber.ru/dfa/view/<id>`` — резолвер decision-API.
    SBER_VIEWER = "sber_viewer"
    #: Витрина Токеона ``tokeon.ru/vypuski/<ТИКЕР>`` — резолвер partnerapi.
    TOKEON_PAGE = "tokeon_page"
    #: Ссылки нет, пустая строка или не http(s)-адрес.
    EMPTY_URL = "empty_url"
    #: Подписанная одноразовая ссылка Атомайза ``…/files/<uuid>/stream`` — протухла.
    EXPIRED_ATOMYZE_STREAM = "expired_atomyze_stream"
    #: HTML-«флипбук» ``цфа.рф/reshenie/…`` — не документ.
    CFARF_FLIPBOOK = "cfarf_flipbook"
    #: Формат без поддержки распаковки/разбора (``.rar``, ``.doc``, ``.7z``, подписи).
    UNSUPPORTED_EXTENSION = "unsupported_extension"


class SkipReason(StrEnum):
    """Причина, по которой документ решения для выпуска ``CFARF-*`` не сохранён.

    Ранние (до сети) причины совпадают с кодами :class:`DecisionUrlKind`;
    поздние фиксируются по ответу источника. Ошибки сети/транспорта сюда
    не входят — они считаются отдельно (``pdfs_errors``) и не терминальны.
    """

    EMPTY_URL = "empty_url"
    EXPIRED_ATOMYZE_STREAM = "expired_atomyze_stream"
    CFARF_FLIPBOOK = "cfarf_flipbook"
    UNSUPPORTED_EXTENSION = "unsupported_extension"
    #: Сбер ответил 400/403/404: решение публично не раскрыто.
    SBER_UNAVAILABLE = "sber_unavailable"
    #: Токеон: тикера нет в публичном каталоге или в карточке нет файла решения.
    TOKEON_NO_PDF = "tokeon_no_pdf"
    #: Архив пустой или содержит только подписи/0-байтные файлы (НРД, МРЦ).
    EMPTY_ARCHIVE = "empty_archive"
    #: Вместо документа пришла HTML-страница.
    HTML_RESPONSE = "html_response"
    #: Источник отдал файл, но это не PDF/DOCX/ZIP с документом решения.
    NOT_A_DOCUMENT = "not_a_document"
    #: Площадка/CDN заблокировала прямое скачивание (HTTP 403 / WAF).
    HTTP_FORBIDDEN = "http_forbidden"


#: Хосты агрегатора `цфа.рф` (кириллица и punycode).
CFARF_HOSTS: Final[frozenset[str]] = frozenset({"цфа.рф", "xn--80a3bf.xn--p1ai"})
#: Хосты, где ссылка ``…/stream`` — подписанная одноразовая (Атомайз).
ATOMYZE_STREAM_HOSTS: Final[frozenset[str]] = frozenset({"gw.atomyze.ru", "atomyze.ru"})
#: Хосты витрины Токеона.
TOKEON_HOSTS: Final[frozenset[str]] = frozenset({"tokeon.ru", "www.tokeon.ru"})
#: Хосты витрины Сбера.
SBER_HOSTS: Final[frozenset[str]] = frozenset({"dfa.sber.ru"})
#: Расширения, которые проект не распаковывает/не разбирает (сеть не тратим).
#: ``.rar`` исключён: на Windows RAR4/RAR5 распаковывается в памяти через archiveint.dll.
UNSUPPORTED_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {"doc", "7z", "sig", "p7s", "p7m", "sgn", "sign", "xls", "xlsx"}
)

_SBER_VIEW_RE: Final = re.compile(r"^/dfa/view/([A-Za-z0-9_-]{8,})/?$")
_TOKEON_PAGE_RE: Final = re.compile(r"^/vypuski/(?:dfa/)?([^/]+)/?$")
_TOKEON_SHARED_PDF_RE: Final = re.compile(
    r"https?://userapi\.tokeon\.ru/files/shared/[A-Za-z0-9_-]+/[^\"'\s<>\\]+\.pdf",
    re.IGNORECASE,
)

#: Ранние (до сети) коды → причина пропуска.
#: ``CFARF_FLIPBOOK`` здесь не пропускается: HTML5-страница содержит полный текст
#: решения внутри ``<div id="text-container">``.
_EARLY_SKIPS: Final[dict[DecisionUrlKind, SkipReason]] = {
    DecisionUrlKind.EMPTY_URL: SkipReason.EMPTY_URL,
    DecisionUrlKind.EXPIRED_ATOMYZE_STREAM: SkipReason.EXPIRED_ATOMYZE_STREAM,
    DecisionUrlKind.UNSUPPORTED_EXTENSION: SkipReason.UNSUPPORTED_EXTENSION,
}


def _host(netloc: str) -> str:
    """Хост без порта и учётных данных в нижнем регистре."""
    host = netloc.rsplit("@", 1)[-1].split(":", 1)[0].strip().lower()
    return host.removeprefix("www.") if host.startswith("www.") and host != "www." else host


def _extension(path: str) -> str:
    """Расширение последнего сегмента пути без точки (``""`` — нет)."""
    name = path.rstrip("/").rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def classify_decision_url(url: str | None) -> DecisionUrlKind:
    """Определить тип ссылки на решение (без сетевых запросов)."""
    text = " ".join((url or "").split())
    if not text:
        return DecisionUrlKind.EMPTY_URL
    parts = urlsplit(text)
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        return DecisionUrlKind.EMPTY_URL
    raw_host = parts.netloc.rsplit("@", 1)[-1].split(":", 1)[0].strip().lower()
    host = _host(parts.netloc)
    path = unquote(parts.path)
    lowered = path.lower()

    if host in CFARF_HOSTS and lowered.startswith("/reshenie/"):
        return DecisionUrlKind.CFARF_FLIPBOOK
    if (host in ATOMYZE_STREAM_HOSTS or raw_host in ATOMYZE_STREAM_HOSTS) and lowered.rstrip(
        "/"
    ).endswith("/stream"):
        return DecisionUrlKind.EXPIRED_ATOMYZE_STREAM
    if raw_host in SBER_HOSTS and _SBER_VIEW_RE.match(path):
        return DecisionUrlKind.SBER_VIEWER
    if (raw_host in TOKEON_HOSTS or host in TOKEON_HOSTS) and _TOKEON_PAGE_RE.match(path):
        return DecisionUrlKind.TOKEON_PAGE
    if _extension(path) in UNSUPPORTED_EXTENSIONS:
        return DecisionUrlKind.UNSUPPORTED_EXTENSION
    return DecisionUrlKind.DIRECT


def skip_reason_for(kind: DecisionUrlKind) -> SkipReason | None:
    """Причина раннего пропуска для типа ссылки (``None`` — нужно идти в сеть)."""
    return _EARLY_SKIPS.get(kind)


def sber_contract_id(url: str) -> str | None:
    """Идентификатор смарт-контракта из ``dfa.sber.ru/dfa/view/<id>``."""
    match = _SBER_VIEW_RE.match(unquote(urlsplit(url.strip()).path))
    return match.group(1) if match else None


def tokeon_ticker(url: str) -> str | None:
    """Тикер выпуска из ``tokeon.ru/vypuski/<ТИКЕР>`` (регистр сохраняется)."""
    match = _TOKEON_PAGE_RE.match(unquote(urlsplit(url.strip()).path))
    if match is None:
        return None
    ticker = match.group(1).strip()
    return ticker or None


def tokeon_ticker_index(payload: object) -> dict[str, str]:
    """Индекс ``TICKER.UPPER() -> dfa_id`` из ответа ``partnerapi.tokeon.ru/dfa``.

    Включает все состояния (в том числе ``redeemed``): в ``цфа.рф`` лежат
    исторические выпуски Токеона, которые основной коннектор уже не тянет.
    """
    if not isinstance(payload, list):
        return {}
    index: dict[str, str] = {}
    for item in payload:
        if not isinstance(item, dict):
            continue
        dfa_id = str(item.get("dfa_id") or "").strip()
        if not dfa_id:
            continue
        ticker = str(item.get("ticker") or "").strip()
        if ticker:
            index.setdefault(ticker.upper(), dfa_id)
        index.setdefault(dfa_id.upper(), dfa_id)
    return index


def extract_tokeon_html_pdf_url(html: str) -> str | None:
    """Fallback-поиск ссылки ``userapi.tokeon.ru/files/shared/.../*.pdf`` в HTML.

    Учитывает JSON-экранирование слэшей (``https:\\/\\/userapi.tokeon.ru\\/...``).
    Если в разметке несколько PDF (например, правила и решение), берётся
    последняя уникальная ссылка — на витрине Токеона решение идёт после
    общих правил площадки.
    """
    normalized = html.replace("\\/", "/")
    matches = list(dict.fromkeys(_TOKEON_SHARED_PDF_RE.findall(normalized)))
    return matches[-1] if matches else None


def extract_flipbook_text(html: str, *, min_chars: int = MIN_FLIPBOOK_TEXT_CHARS) -> str | None:
    """Извлечь полный текст решения из HTML5-флипбука ``цфа.рф/reshenie/``.

    На страницах FlippingBook агрегатора полный текст всех страниц документа
    вшит в ``<div id="text-container">`` (для SEO/поисковиков). Без браузера и
    OCR возвращается чистый текст с переносами строк между блоками, либо
    ``None``, если контейнера нет или текста слишком мало.
    """
    if not html or "text-container" not in html:
        return None
    soup = BeautifulSoup(html, "lxml")
    container = soup.find(id="text-container")
    if container is None:
        return None
    blocks: list[str] = []
    for line in container.get_text("\n").splitlines():
        cleaned = " ".join(line.split())
        if cleaned:
            blocks.append(cleaned)
    text = "\n".join(blocks).strip()
    if len(text) < min_chars:
        return None
    return text
