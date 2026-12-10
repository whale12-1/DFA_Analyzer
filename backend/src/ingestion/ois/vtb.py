"""Живой коннектор ЦФА Банка ВТБ (`www.vtb.ru/ir/disclosure/dfa/`, этап 3А-2).

Страница раскрытия — статический HTML (~160 КБ): 16 ссылок `.zip` с текстом
«Решение о выпуске ЦФА Банка ВТБ (ПАО) VTB18 …», плюс служебные PDF (положения,
политики) и мобильные ссылки, которые к выпускам не относятся. Архив содержит
PDF решения и отсоединённую подпись `.sig`, поэтому документ распаковывается
через `ingestion.archive`.

Особенности разметки, которые учитывает разбор:

* имя файла — латиницей (`reshenie_o_vypuske_cfa_banka_vtb_pao_vtb18.zip`),
  код выпуска выводится из него (`VTB18`, `VTBFI9`) и служит `external_id`;
* тексты ссылок дублируются (название повторяется перед датой) — дубль
  схлопывается (`collapse_duplicate_text`);
* дата в подписи — дата решения; она сохраняется как ``placement_date``
  (других дат страница не публикует), номинал/ставка/ИНН не выдумываются:
  выпуски остаются ``needs_extraction`` до разбора PDF (`extract-pdfs`).

Страница скачивается один раз за прогон, снимок HTML сохраняется в
`raw_documents` (файл в `FileStorage`, SHA-256 от HTML).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from typing import ClassVar, Final
from urllib.parse import unquote

from ingestion.html import ExtractedLink, extract_document_links, normalize_whitespace
from ingestion.ois.base import OisCatalog, RawOisIssue, parse_ru_date
from ingestion.ois.documents import DOCUMENT_PRIORITY, ArchiveDocumentConnector, document_kind

#: Страница раскрытия решений о выпуске ЦФА Банка ВТБ.
VTB_DISCLOSURE_URL: Final = "https://www.vtb.ru/ir/disclosure/dfa/"
#: `Content-Type` снимка страницы в контуре Raw.
HTML_CONTENT_TYPE: Final = "text/html"

#: Код выпуска в имени файла: `vtb18`, `vtbfi9` (регистр не важен).
_VTB_CODE_RE: Final[re.Pattern[str]] = re.compile(r"vtb[a-z0-9]*\d+")
#: Признаки ссылки на решение о выпуске (латиница в пути, кириллица в подписи).
_DECISION_MARKERS: Final[tuple[str, ...]] = (
    "решение о выпуске",
    "решения о выпуске",
    "reshenie_o_vypuske",
    "resheniya_o_vypuske",
)


@dataclass(frozen=True, slots=True)
class VtbDocument:
    """Документ решения о выпуске, найденный на странице раскрытия ВТБ."""

    #: Код выпуска (`VTB18`, `VTBFI9`) — `external_id` в `dfa_issues`.
    code: str
    #: Абсолютный адрес документа (`pdf_url` выпуска).
    url: str
    #: Имя файла как его опубликовала площадка.
    file_name: str
    #: ``pdf`` — прямой документ, ``zip`` — архив с PDF внутри.
    kind: str
    #: Видимый текст ссылки (нормализованные пробелы, без удвоения).
    link_text: str
    #: Дата решения из подписи ссылки (`None` — в тексте даты нет).
    decision_date: date | None

    @property
    def title(self) -> str:
        """Название выпуска: подпись ссылки, при необходимости с кодом."""
        text = self.link_text or f"Решение о выпуске ЦФА {self.code}"
        if self.code not in text.upper():
            text = f"{text} ({self.code})"
        return text[:512]


def collapse_duplicate_text(text: str) -> str:
    """Схлопнуть удвоенный текст ссылки: «X X (дата)» → «X (дата)».

    Разметка ВТБ печатает название решения дважды (в атрибуте и в тексте
    ссылки), поэтому `get_text` склеивает их. Функция находит самый длинный
    повторяющийся подряд префикс и оставляет его один раз.
    """
    normalized = normalize_whitespace(text)
    total = len(normalized)
    for size in range(total // 2, 3, -1):
        head = normalized[:size]
        if not normalized[size:].startswith(head):
            continue
        tail = normalized[size * 2 :].strip()
        return normalize_whitespace(f"{head} {tail}") if tail else head.strip()
    return normalized


def issue_code(file_name: str) -> str:
    """Стабильный код выпуска из имени файла: `…vtb18.zip` → `VTB18`."""
    lowered = unquote(file_name).lower()
    match = _VTB_CODE_RE.search(lowered)
    if match is not None:
        return match.group(0).upper()
    stem = lowered.rsplit(".", 1)[0]
    fallback = re.sub(r"[^a-z0-9]+", "-", stem).strip("-")
    return (fallback or "vtb").upper()[:128]


def is_decision_link(link: ExtractedLink) -> bool:
    """Ссылка ведёт на «Решение о выпуске» (а не на положение/политику)."""
    haystack = f"{link.text} {unquote(link.url)}".lower()
    return any(marker in haystack for marker in _DECISION_MARKERS)


def group_documents(
    html: str,
    base_url: str = VTB_DISCLOSURE_URL,
) -> tuple[VtbDocument, ...]:
    """Собрать документы решений, схлопнув дубли по коду выпуска.

    Возвращает документы в порядке «сначала свежие» (по дате решения, затем по
    коду). Для одного кода прямой PDF важнее архива.
    """
    chosen: dict[str, VtbDocument] = {}
    for link in extract_document_links(html, base_url):
        if link.is_signature or not is_decision_link(link):
            continue
        kind = document_kind(link)
        if kind is None:
            continue
        file_name = unquote(link.url).rsplit("/", 1)[-1]
        code = issue_code(file_name)
        text = collapse_duplicate_text(link.text)
        candidate = VtbDocument(
            code=code,
            url=link.url,
            file_name=file_name,
            kind=kind,
            link_text=text,
            decision_date=parse_ru_date(text),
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


class VtbConnector(ArchiveDocumentConnector):
    """Каталог решений о выпуске ЦФА Банка ВТБ (`vtb.ru/ir/disclosure/dfa`)."""

    ois_name: ClassVar[str] = "ВТБ"
    source: ClassVar[str] = "ois_vtb"
    slug: ClassVar[str] = "vtb"
    request_pause_seconds: ClassVar[float] = 0.2

    def parse_catalog(
        self,
        html: str,
        *,
        base_url: str = VTB_DISCLOSURE_URL,
    ) -> tuple[RawOisIssue, ...]:
        """Разобрать HTML-страницу раскрытия в решения о выпуске (сначала свежие)."""
        return tuple(self._to_raw_issue(document) for document in group_documents(html, base_url))

    def catalog_payload(self, html: str, *, issues: tuple[RawOisIssue, ...]) -> dict[str, object]:
        """Компактный снимок каталога для `raw_documents.raw_payload` (без HTML)."""
        raw = html.encode("utf-8")
        return {
            "source_url": VTB_DISCLOSURE_URL,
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
        """Забрать страницу раскрытия одним запросом и отобрать свежие выпуски."""
        html = await self._client.get_text(VTB_DISCLOSURE_URL)
        issues = self.parse_catalog(html)
        selected = issues[:limit] if limit > 0 else issues
        raw = html.encode("utf-8")
        return OisCatalog(
            source_url=VTB_DISCLOSURE_URL,
            payload=self.catalog_payload(html, issues=issues),
            issues=selected,
            raw_bytes=raw,
            raw_content_type=HTML_CONTENT_TYPE,
        )

    def _to_raw_issue(self, document: VtbDocument) -> RawOisIssue:
        """Документ решения → DTO сырого выпуска (без выдуманных чисел и ИНН)."""
        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=document.code,
            title=document.title,
            source_url=VTB_DISCLOSURE_URL,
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
