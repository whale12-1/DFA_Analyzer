"""Живой коннектор ОИС «Мадригал ОИС» (`цфа-мадригал.рф/disclosure`, этап 3Г-4).

Страница раскрытия — серверный HTML (~211 КБ, без JS) с таблицей выпусков:
`Выпуск <эмитент> <код> | Объём | Размещено | Статус | Начало/конец размещения |
Срок обращения | Решение о выпуске | Подпись`. Решение публикуется **прямым PDF**
на поддомене `cfa.…` (`/upload/iblock/<xxx>/<hash>.pdf`), рядом лежит подпись
`.sig`, которую коннектор не скачивает.

Наблюдение (11.12.2026): в таблице один выпуск — `msb-ML-052026-00001`
(ООО «МСБ-Лизинг», статус «Погашен»), PDF 8.5 МБ / 12 стр., текстовый. Остальные
15 PDF страницы — правила ИС, тарифы, инструкции и устав: это не выпуски.

ИНН, номинал и ставка в HTML **не публикуются**, поэтому выпуск сохраняется со
статусом ``needs_extraction`` и привязанным `document_raw_id` (разбор —
``./scripts/dev.ps1 extract-pdfs``).

Страница скачивается **один раз** за прогон, снимок HTML сохраняется в
`raw_documents` (файл в `FileStorage`, SHA-256 от HTML).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from typing import ClassVar, Final
from urllib.parse import unquote

from ingestion.html import ExtractedLink, TableRow, extract_table_rows, normalize_whitespace
from ingestion.ois.base import OisCatalog, RawOisIssue, parse_ru_date
from ingestion.ois.documents import DOCUMENT_PRIORITY, ArchiveDocumentConnector, document_kind
from ingestion.ois.status import normalize_disclosure_status

#: Страница раскрытия информации ООО «Мадригал ОИС» (IDN-домен в punycode).
MADRIGAL_DISCLOSURE_URL: Final = "https://xn----7sbbaof2a0ad6bzbx.xn--p1ai/disclosure"
#: `Content-Type` снимка страницы в контуре Raw.
HTML_CONTENT_TYPE: Final = "text/html"
#: Префикс `external_id` выпуска (страховка, если код не разобран).
CODE_PREFIX: Final = "MADRIGAL-"

#: Позиции колонок таблицы раскрытия (наблюдение 11.12.2026):
#: `Выпуск … | Объём | Размещено | Статус | Начало/конец размещения | Срок | …`.
COL_TITLE: Final = 0
COL_STATUS: Final = 3
COL_PLACEMENT: Final = 4
#: Минимум ячеек, чтобы читать статус и дату размещения по позициям.
MIN_CELLS: Final = 5


@dataclass(frozen=True, slots=True)
class MadrigalDocument:
    """Документ решения о выпуске, найденный в таблице раскрытия Мадригала."""

    #: Код выпуска (`MSB-ML-052026-00001`) — `external_id`.
    code: str
    #: Абсолютный адрес документа (`pdf_url` выпуска).
    url: str
    #: Имя файла как его опубликовала площадка (кириллица раскодирована).
    file_name: str
    #: ``pdf`` — прямой документ, ``zip`` — архив с PDF внутри.
    kind: str
    #: Название выпуска из первой ячейки (`Выпуск ООО МСБ-Лизинг msb-…`).
    title: str
    #: Эмитент из первой ячейки (`ООО МСБ-Лизинг`), `None` — не разобран.
    issuer_name: str | None
    #: Начало размещения из колонки «Начало/конец размещения» (`02.02.2026`).
    placement_date: date | None
    #: Статус выпуска из колонки «Статус» (`Погашен`).
    status: str | None

    @property
    def display_title(self) -> str:
        """Название выпуска для `dfa_issues.title` (с кодом, если его нет в тексте)."""
        text = self.title or f"Решение о выпуске {self.code}"
        if self.code.upper() not in text.upper():
            text = f"{text} ({self.code})"
        return text[:512]


def issue_code(title: str, url: str) -> str:
    """Код выпуска из первой ячейки строки: `Выпуск ООО МСБ-Лизинг msb-ML-052…` → `MSB-ML-052…`.

    Если разметка площадки изменится и код не найдётся, берётся стабильный хэш
    адреса документа — выпуск не теряется, но остаётся отличимым от соседних.
    """
    match = _CODE_RE.search(unquote(title))
    if match is not None:
        return match.group(1).upper()[:128]
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8].upper()
    return f"{CODE_PREFIX}{digest}"


def issuer_name(title: str, code: str) -> str | None:
    """Эмитент из первой ячейки: «Выпуск <эмитент> <код>» без служебных частей."""
    text = normalize_whitespace(title)
    if text.lower().startswith(_TITLE_PREFIX):
        text = text[len(_TITLE_PREFIX) :]
    text = re.sub(re.escape(code) + r"$", "", text, flags=re.IGNORECASE)
    text = normalize_whitespace(text)
    return text or None


def decision_document(row: TableRow) -> tuple[ExtractedLink, str] | None:
    """Документ решения в строке таблицы (``None`` — решения в строке нет).

    Приоритет — ссылка с подписью «Решение о выпуске»; если подписи нет, но
    документ в строке единственный, он и считается решением. Подпись `.sig`
    не скачивается.
    """
    candidates: list[tuple[ExtractedLink, str]] = []
    for link in row.links:
        if link.is_signature:
            continue
        kind = document_kind(link)
        if kind is None:
            continue
        candidates.append((link, kind))
    if not candidates:
        return None
    decisions = [item for item in candidates if _DECISION_RE.search(item[0].text)]
    pool = decisions or (candidates if len(candidates) == 1 else [])
    if not pool:
        return None
    return min(pool, key=lambda item: DOCUMENT_PRIORITY[item[1]])


def _cell(cells: tuple[str, ...], index: int) -> str | None:
    """Текст ячейки по позиции (``None`` — строки короче таблицы)."""
    if len(cells) < MIN_CELLS or index >= len(cells):
        return None
    value = normalize_whitespace(cells[index])
    return value or None


def group_documents(
    html: str,
    base_url: str = MADRIGAL_DISCLOSURE_URL,
) -> tuple[MadrigalDocument, ...]:
    """Собрать выпуски из таблицы раскрытия (сначала свежие).

    Строка-заголовок и служебные документы (правила, тарифы, инструкции) в
    каталог не попадают: у них нет ни кода выпуска, ни ссылки решения в строке.
    """
    chosen: dict[str, MadrigalDocument] = {}
    for row in extract_table_rows(html, base_url):
        document = decision_document(row)
        if document is None:
            continue
        link, kind = document
        title = _cell(row.cells, COL_TITLE) or ""
        code = issue_code(title, link.url)
        placement = _cell(row.cells, COL_PLACEMENT)
        candidate = MadrigalDocument(
            code=code,
            url=link.url,
            file_name=unquote(link.url).rsplit("/", 1)[-1],
            kind=kind,
            title=title,
            issuer_name=issuer_name(title, code),
            placement_date=parse_ru_date(placement),
            status=_cell(row.cells, COL_STATUS),
        )
        current = chosen.get(code)
        if current is None or DOCUMENT_PRIORITY[kind] < DOCUMENT_PRIORITY[current.kind]:
            chosen[code] = candidate
    return tuple(
        sorted(
            chosen.values(),
            key=lambda document: (document.placement_date or date.min, document.code),
            reverse=True,
        )
    )


#: «Решение о выпуске» в подписи ссылки (подпись `.sig` рядом отсекается отдельно).
_DECISION_RE: Final[re.Pattern[str]] = re.compile(r"решени\w*\s+(?:о|об)\s+выпуске", re.IGNORECASE)


class MadrigalConnector(ArchiveDocumentConnector):
    """Каталог решений о выпуске ЦФА ООО «Мадригал ОИС» (`цфа-мадригал.рф`)."""

    ois_name: ClassVar[str] = "Мадригал ОИС"
    source: ClassVar[str] = "ois_madrigal"
    slug: ClassVar[str] = "madrigal"
    request_pause_seconds: ClassVar[float] = 0.5

    def parse_catalog(
        self,
        html: str,
        *,
        base_url: str = MADRIGAL_DISCLOSURE_URL,
    ) -> tuple[RawOisIssue, ...]:
        """Разобрать таблицу раскрытия в выпуски (сначала свежие)."""
        return tuple(self._to_raw_issue(document) for document in group_documents(html, base_url))

    def catalog_payload(self, html: str, *, issues: tuple[RawOisIssue, ...]) -> dict[str, object]:
        """Компактный снимок каталога для `raw_documents.raw_payload` (без HTML)."""
        raw = html.encode("utf-8")
        return {
            "source_url": MADRIGAL_DISCLOSURE_URL,
            "content_kind": "html",
            "html_sha256": hashlib.sha256(raw).hexdigest(),
            "html_size_bytes": len(raw),
            "issues_total": len(issues),
            "issues": [
                {
                    "external_id": issue.external_id,
                    "title": issue.title,
                    "issuer_name": issue.issuer_name,
                    "document_url": issue.pdf_url,
                    "document_kind": issue.payload.get("document_kind"),
                    "placement_date": (
                        issue.placement_date.isoformat() if issue.placement_date else None
                    ),
                }
                for issue in issues
            ],
        }

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать страницу раскрытия одним запросом и отобрать свежие выпуски."""
        html = await self._client.get_text(MADRIGAL_DISCLOSURE_URL)
        issues = self.parse_catalog(html)
        selected = issues[:limit] if limit > 0 else issues
        raw = html.encode("utf-8")
        return OisCatalog(
            source_url=MADRIGAL_DISCLOSURE_URL,
            payload=self.catalog_payload(html, issues=issues),
            issues=selected,
            raw_bytes=raw,
            raw_content_type=HTML_CONTENT_TYPE,
        )

    def _to_raw_issue(self, document: MadrigalDocument) -> RawOisIssue:
        """Документ решения → DTO сырого выпуска (без выдуманных чисел и ИНН)."""
        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=document.code,
            title=document.display_title,
            source_url=MADRIGAL_DISCLOSURE_URL,
            pdf_url=document.url,
            issuer_name=document.issuer_name,
            # Срок обращения («91 день») не пересчитывается в дату погашения:
            # вторая дата в ячейке — конец размещения, а не погашение.
            placement_date=document.placement_date,
            status=normalize_disclosure_status(document.status),
            payload={
                "code": document.code,
                "document_kind": document.kind,
                "file_name": document.file_name,
                "row_title": document.title,
                "issuer_name": document.issuer_name,
                "status": document.status,
            },
        )


#: Код выпуска в первой ячейке: `msb-ML-052026-00001`.
_CODE_RE: Final[re.Pattern[str]] = re.compile(r"\b([A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+){2,})\b")
#: Префикс первой ячейки: «Выпуск …».
_TITLE_PREFIX: Final = "выпуск "
