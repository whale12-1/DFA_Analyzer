"""Живой коннектор ОИС «Банк Уралсиб» (`uralsib.ru/investicii/cfa`, этап 3Г-2).

Страница «Инвестиции → ЦФА» — серверный HTML (Next.js SSR, ссылки уже в разметке):
каталог это плоский список документов, каждое решение — **прямой PDF** по
регулярному пути `/api/directory-engine/files/rates/rov-<серия>_<хэш>.pdf`.
Наблюдение (11.12.2026): 46 PDF, из них 44 «Решения о выпуске» + 44 подписи
`.sig`, а также «Правила ИС» и «Согласие на обработку ПД» — это не выпуски.

Особенности разметки, которые учитывает разбор:

* подпись ссылки состоит из двух частей — названия и служебного хвоста
  (`09.12.2026 / 522 КБ / PDF`), поэтому в заголовок идёт только название;
* вёрстка печатает «Решени**e** о выпуске» с **латинской** `e` в конце слова:
  маркер решения ищется по тексту с заменой латинских двойников, иначе 36 из 44
  решений выпали бы из каталога;
* код выпуска (`INTLIZ-D-42`, `URALSIB-D-1`) выводится из имени файла без
  хэш-суффикса: перезалив файла меняет хэш, но не код, поэтому `external_id`
  стабилен и повторный прогон не создаёт дублей;
* ИНН, номинал, ставка и даты выплат в HTML **не публикуются** — они внутри PDF,
  поэтому выпуски сохраняются со статусом ``needs_extraction`` и привязанным
  `document_raw_id` (разбор — `./scripts/dev.ps1 extract-pdfs`).

Страница скачивается **один раз** за прогон, снимок HTML сохраняется в
`raw_documents` (файл в `FileStorage`, SHA-256 от HTML).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from typing import ClassVar, Final
from urllib.parse import unquote, urlsplit

from ingestion.html import extract_document_links, normalize_whitespace
from ingestion.ois.base import OisCatalog, RawOisIssue, parse_ru_date
from ingestion.ois.documents import DOCUMENT_PRIORITY, ArchiveDocumentConnector, document_kind

#: Страница раскрытия решений о выпуске ЦФА Банка Уралсиб.
URALSIB_CFA_URL: Final = "https://www.uralsib.ru/investicii/cfa"
#: `Content-Type` снимка страницы в контуре Raw.
HTML_CONTENT_TYPE: Final = "text/html"

#: Подпись «Решение о выпуске» в тексте ссылки (учитывает латинскую `e` в слове
#: «Решениe»: `\w` в Python совпадает и с латиницей).
_DECISION_RE: Final[re.Pattern[str]] = re.compile(
    r"решени\w*\s+(?:о|об)\s+(?:выпуск|эмисси)|reshenie[\s_-]*o[\s_-]*vypuske",
    re.IGNORECASE,
)
#: Служебный хвост подписи ссылки: размер файла, формат, дата (`" / "`-разделитель).
_CAPTION_TAIL_SEP: Final[str] = " / "
#: Дата решения в конце названия: `… ИнтЛиз Д-42 09.12.2026`.
_TRAILING_DATE_RE: Final[re.Pattern[str]] = re.compile(r"\s+\d{2}\.\d{2}\.\d{4}\s*$")
#: Префикс имени файла решения (`rov-intliz-d-42_7yjrwesh.pdf`).
_CODE_PREFIX: Final[str] = "rov-"
_WORD_RE: Final[re.Pattern[str]] = re.compile(r"\S+")
_CYRILLIC_RE: Final[re.Pattern[str]] = re.compile(r"[а-яё]", re.IGNORECASE)
#: Латинские двойники кириллицы, которыми площадка «ломает» слово вёрсткой.
_LATIN_LOOKALIKES: Final[dict[int, str]] = str.maketrans(
    {
        "e": "е",
        "E": "Е",
        "o": "о",
        "O": "О",
        "a": "а",
        "A": "А",
        "c": "с",
        "C": "С",
        "p": "р",
        "P": "Р",
        "x": "х",
        "X": "Х",
    }
)


@dataclass(frozen=True, slots=True)
class UralsibDocument:
    """Документ решения о выпуске, найденный на странице ЦФА Банка Уралсиб."""

    #: Стабильный код выпуска из имени файла (`INTLIZ-D-42`) — `external_id`.
    code: str
    #: Абсолютный адрес документа (`pdf_url` выпуска).
    url: str
    #: Имя файла как его опубликовала площадка (кириллица раскодирована).
    file_name: str
    #: ``pdf`` — прямой документ, ``zip`` — архив с PDF внутри.
    kind: str
    #: Название документа (без служебного хвоста `дата / размер / формат`).
    link_text: str
    #: Дата решения из подписи ссылки (`None` — в тексте даты нет).
    decision_date: date | None

    @property
    def title(self) -> str:
        """Название выпуска: подпись ссылки с площадки (код живёт в `external_id`)."""
        return (self.link_text or f"Решение о выпуске {self.code}")[:512]


def fix_latin_lookalikes(text: str) -> str:
    """Заменить латинские двойники кириллицы внутри русских слов.

    Вёрстка Уралсиба печатает «Решени**e** о выпуске» латинской `e`; в словах,
    где есть хотя бы одна кириллическая буква, такие символы заменяются на
    кириллические. Чисто латинские слова (`VTB18`, `PDF`) не трогаются.
    """

    def fix_word(match: re.Match[str]) -> str:
        word = match.group(0)
        if _CYRILLIC_RE.search(word) is None:
            return word
        return word.translate(_LATIN_LOOKALIKES)

    return _WORD_RE.sub(fix_word, text)


def caption_parts(text: str) -> tuple[str, date | None]:
    """Название документа и дата решения из подписи ссылки.

    Подпись площадки склеена из двух частей: названия и служебного хвоста
    (`09.12.2026 / 522 КБ / PDF`). Дата решения стоит в конце названия — она
    возвращается отдельно и из названия убирается, чтобы не дублировать
    ``placement_date`` в заголовке выпуска.
    """
    head = normalize_whitespace(fix_latin_lookalikes(text.split(_CAPTION_TAIL_SEP, 1)[0]))
    decision = parse_ru_date(head)
    return normalize_whitespace(_TRAILING_DATE_RE.sub("", head)), decision


def clean_caption(text: str) -> str:
    """Название документа без хвоста `дата / размер / формат` и без даты."""
    return caption_parts(text)[0]


def document_code(url: str) -> str:
    """Код выпуска из имени файла: `rov-intliz-d-42_7yjrwesh.pdf` → `INTLIZ-D-42`.

    Хэш-суффикс отбрасывается: перезалив того же решения на площадку меняет хэш,
    но не код, поэтому повторная синхронизация не создаёт новый выпуск.
    """
    name = unquote(urlsplit(url).path).rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0].split("_", 1)[0].strip("-")
    if stem.lower().startswith(_CODE_PREFIX):
        stem = stem[len(_CODE_PREFIX) :]
    slug = re.sub(r"[^A-Za-z0-9]+", "-", stem).strip("-").upper()
    if slug:
        return slug[:128]
    return f"URALSIB-{hashlib.sha256(url.encode('utf-8')).hexdigest()[:8].upper()}"


def is_decision_link(url: str, text: str) -> bool:
    """Ссылка ведёт на «Решение о выпуске» (а не на правила или согласие)."""
    haystack = f"{fix_latin_lookalikes(text)} {unquote(url)}"
    return _DECISION_RE.search(haystack) is not None


def group_documents(
    html: str,
    base_url: str = URALSIB_CFA_URL,
) -> tuple[UralsibDocument, ...]:
    """Собрать документы решений, схлопнув дубли по коду выпуска.

    Возвращает документы в порядке «сначала свежие» (по дате решения, затем по
    коду). Для одного кода прямой PDF важнее архива.
    """
    chosen: dict[str, UralsibDocument] = {}
    for link in extract_document_links(html, base_url):
        if link.is_signature:
            continue
        kind = document_kind(link)
        if kind is None or not is_decision_link(link.url, link.text):
            continue
        code = document_code(link.url)
        caption, decision_date = caption_parts(link.text)
        candidate = UralsibDocument(
            code=code,
            url=link.url,
            file_name=unquote(link.url).rsplit("/", 1)[-1],
            kind=kind,
            link_text=caption,
            decision_date=decision_date,
        )
        current = chosen.get(code)
        if current is None or DOCUMENT_PRIORITY[kind] < DOCUMENT_PRIORITY[current.kind]:
            chosen[code] = candidate
    return tuple(
        sorted(
            chosen.values(),
            key=lambda document: (document.decision_date or date.min, document.code),
            reverse=True,
        )
    )


class UralsibConnector(ArchiveDocumentConnector):
    """Каталог решений о выпуске ЦФА Банка Уралсиб (`uralsib.ru/investicii/cfa`)."""

    ois_name: ClassVar[str] = "Банк Уралсиб"
    source: ClassVar[str] = "ois_uralsib"
    slug: ClassVar[str] = "uralsib"
    request_pause_seconds: ClassVar[float] = 0.3

    def parse_catalog(
        self,
        html: str,
        *,
        base_url: str = URALSIB_CFA_URL,
    ) -> tuple[RawOisIssue, ...]:
        """Разобрать HTML-страницу ЦФА в решения о выпуске (сначала свежие)."""
        return tuple(self._to_raw_issue(document) for document in group_documents(html, base_url))

    def catalog_payload(self, html: str, *, issues: tuple[RawOisIssue, ...]) -> dict[str, object]:
        """Компактный снимок каталога для `raw_documents.raw_payload` (без HTML)."""
        raw = html.encode("utf-8")
        return {
            "source_url": URALSIB_CFA_URL,
            "content_kind": "html",
            "html_sha256": hashlib.sha256(raw).hexdigest(),
            "html_size_bytes": len(raw),
            "issues_total": len(issues),
            "issues": [
                {
                    "external_id": issue.external_id,
                    "title": issue.title,
                    "document_url": issue.pdf_url,
                    "document_kind": issue.payload.get("document_kind"),
                    "decision_date": (
                        issue.placement_date.isoformat() if issue.placement_date else None
                    ),
                }
                for issue in issues
            ],
        }

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать страницу ЦФА одним запросом и отобрать свежие выпуски."""
        html = await self._client.get_text(URALSIB_CFA_URL)
        issues = self.parse_catalog(html)
        selected = issues[:limit] if limit > 0 else issues
        raw = html.encode("utf-8")
        return OisCatalog(
            source_url=URALSIB_CFA_URL,
            payload=self.catalog_payload(html, issues=issues),
            issues=selected,
            raw_bytes=raw,
            raw_content_type=HTML_CONTENT_TYPE,
        )

    def _to_raw_issue(self, document: UralsibDocument) -> RawOisIssue:
        """Документ решения → DTO сырого выпуска (без выдуманных чисел и ИНН)."""
        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=document.code,
            title=document.title,
            source_url=URALSIB_CFA_URL,
            pdf_url=document.url,
            # Даты размещения на странице нет: дата решения — единственная опорная дата.
            placement_date=document.decision_date,
            payload={
                "code": document.code,
                "document_kind": document.kind,
                "file_name": document.file_name,
                "link_text": document.link_text,
            },
        )
