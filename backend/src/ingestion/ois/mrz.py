"""Живой коннектор ОИС «МРЦ» (`mrz.ru`, этап 3Г-4).

Страница «Раскрытие информации о платформе ЦФА» — статический HTML (~48 КБ) с
таблицей раскрытия: строка выпуска состоит из названия, эмитента, ссылки
«Скачать», даты и статуса. Решения о выпуске публикуются **архивами**
`upload/cfa/<эмитент>.zip`; внутри лежит PDF и отсоединённая подпись `.sig`
(в части архивов вместо PDF — Word/DOCX, такой документ извлекается и
сохраняется в Raw как `DOCX_CONTENT_TYPE` через `ArchiveDocumentConnector`).

Наблюдение (11.12.2026): 2 архива решений —

* `Элемент_Лизинг.zip` -> `Решение+о+выпуске+19.11.2026.pdf` (6 стр., текстовый,
  есть ОГРН, ставка, номинал и график);
* `Спитзмар.zip` -> `Спитзмар_Решение+о+выпуске+ЦФА (3).docx` + `.sig` — PDF нет,
  архив в выпуски не попадает.

Остальные 30 PDF страницы — правила ИС, тарифы и регламенты: это не выпуски.

ИНН, номинал и ставка в HTML **не публикуются** (они только внутри PDF), поэтому
выпуски сохраняются со статусом ``needs_extraction`` и привязанным
`document_raw_id` (разбор — ``./scripts/dev.ps1 extract-pdfs``).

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

from ingestion.html import ExtractedLink, TableRow, extract_table_rows, normalize_whitespace
from ingestion.ois.base import OisCatalog, RawOisIssue, parse_ru_date
from ingestion.ois.documents import DOCUMENT_PRIORITY, ArchiveDocumentConnector, document_kind
from ingestion.ois.status import normalize_disclosure_status

#: Страница раскрытия решений о выпуске ЦФА АО «МРЦ».
MRZ_DISCLOSURE_URL: Final = "https://mrz.ru/company/raskrytie-informatsii-o-platforme-tsfa/"
#: `Content-Type` снимка страницы в контуре Raw.
HTML_CONTENT_TYPE: Final = "text/html"
#: Каталог решений ЦФА: только файлы `/upload/cfa/` (остальное — правила и тарифы).
CFA_PATH_MARKER: Final = "/upload/cfa/"
#: Префикс `external_id` выпуска МРЦ.
CODE_PREFIX: Final = "MRZ-"
#: Текст ячейки-ссылки на документ (в подписи нет ни номера, ни даты).
_DOWNLOAD_TEXT: Final = "скачать"

#: Кириллица -> латиница: имя архива русское (`Элемент_Лизинг.zip`), а
#: `external_id` должен быть стабильным ASCII-кодом.
_TRANSLIT: Final[dict[str, str]] = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}


@dataclass(frozen=True, slots=True)
class MrzDocument:
    """Документ решения о выпуске, найденный в таблице раскрытия МРЦ."""

    #: Стабильный код выпуска (`MRZ-ELEMENT-LIZING`) — `external_id`.
    code: str
    #: Абсолютный адрес документа (`pdf_url` выпуска).
    url: str
    #: Имя файла как его опубликовала площадка (кириллица раскодирована).
    file_name: str
    #: ``pdf`` — прямой документ, ``zip`` — архив с PDF внутри.
    kind: str
    #: Название выпуска из первой ячейки строки (`Элемент Лизинг №1`).
    title: str
    #: Эмитент из второй ячейки (`ООО «Элемент Лизинг»`), `None` — не указан.
    issuer_name: str | None
    #: Дата решения из строки таблицы (`17.11.2026г.`).
    decision_date: date | None
    #: Статус выпуска из последней ячейки (`В обороте`, `Погашен`).
    status: str | None

    @property
    def display_title(self) -> str:
        """Название выпуска для `dfa_issues.title` (с кодом, если его нет в тексте)."""
        text = self.title or f"Решение о выпуске {self.code}"
        if self.code not in text.upper():
            text = f"{text} ({self.code})"
        return text[:512]


def transliterate(text: str) -> str:
    """Перевести кириллицу в латиницу (остальные символы — как есть)."""
    return "".join(_TRANSLIT.get(char.lower(), char) for char in text)


def issue_code(url: str) -> str:
    """Стабильный код выпуска из имени архива: `Элемент_Лизинг.zip` -> `MRZ-ELEMENT-LIZING`.

    Архив адресуется именем эмитента, поэтому код не зависит от перезаливки файла
    по другому пути и повторный прогон не создаёт новый выпуск.
    """
    path = unquote(urlsplit(url).path)
    stem = path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    slug = re.sub(r"[^a-z0-9]+", "-", transliterate(stem)).strip("-").upper()
    if slug:
        return f"{CODE_PREFIX}{slug[:100]}"
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8].upper()
    return f"{CODE_PREFIX}{digest}"


def cfa_document(link: ExtractedLink) -> str | None:
    """Тип документа решения (``pdf``/``zip``) или ``None``, если это не он.

    Каталог выпусков МРЦ лежит только в `/upload/cfa/`: правила, тарифы и
    регламенты площадки — это `upload/files`, они выпусками не являются.
    """
    if link.is_signature or CFA_PATH_MARKER not in unquote(link.url):
        return None
    return document_kind(link)


def _row_documents(row: TableRow) -> list[tuple[ExtractedLink, str]]:
    """Документы решения внутри строки таблицы (архивы и прямые PDF)."""
    found: list[tuple[ExtractedLink, str]] = []
    for link in row.links:
        kind = cfa_document(link)
        if kind is None:
            continue
        found.append((link, kind))
    return found


def _row_issuer(cells: tuple[str, ...]) -> str | None:
    """Эмитент из второй ячейки строки (``None`` — ячейки нет или это не эмитент)."""
    if len(cells) < 3:
        return None
    candidate = normalize_whitespace(cells[1])
    if not candidate or candidate.lower().startswith(_DOWNLOAD_TEXT):
        return None
    return candidate


def _row_status(cells: tuple[str, ...]) -> str | None:
    """Статус выпуска из последней ячейки (`В обороте`, `Погашен`)."""
    if len(cells) < 4:
        return None
    candidate = normalize_whitespace(cells[-1])
    if not candidate or candidate.lower().startswith(_DOWNLOAD_TEXT):
        return None
    return candidate[:64]


def group_documents(
    html: str,
    base_url: str = MRZ_DISCLOSURE_URL,
) -> tuple[MrzDocument, ...]:
    """Собрать документы решений из таблицы раскрытия (сначала свежие).

    Для одного кода прямой PDF важнее архива; строки без документа решения
    (правила, тарифы, регламенты) в каталог не попадают.
    """
    chosen: dict[str, MrzDocument] = {}
    for row in extract_table_rows(html, base_url):
        documents = _row_documents(row)
        if not documents:
            continue
        link, kind = min(documents, key=lambda item: DOCUMENT_PRIORITY[item[1]])
        code = issue_code(link.url)
        candidate = MrzDocument(
            code=code,
            url=link.url,
            file_name=unquote(link.url).rsplit("/", 1)[-1],
            kind=kind,
            title=normalize_whitespace(row.cells[0]) if row.cells else "",
            issuer_name=_row_issuer(row.cells),
            decision_date=parse_ru_date(row.text),
            status=_row_status(row.cells),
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


class MrzConnector(ArchiveDocumentConnector):
    """Каталог решений о выпуске ЦФА АО «МРЦ» (`mrz.ru`)."""

    ois_name: ClassVar[str] = "МРЦ"
    source: ClassVar[str] = "ois_mrz"
    slug: ClassVar[str] = "mrz"
    request_pause_seconds: ClassVar[float] = 0.3

    def parse_catalog(
        self,
        html: str,
        *,
        base_url: str = MRZ_DISCLOSURE_URL,
    ) -> tuple[RawOisIssue, ...]:
        """Разобрать таблицу раскрытия в решения о выпуске (сначала свежие)."""
        return tuple(self._to_raw_issue(document) for document in group_documents(html, base_url))

    def catalog_payload(self, html: str, *, issues: tuple[RawOisIssue, ...]) -> dict[str, object]:
        """Компактный снимок каталога для `raw_documents.raw_payload` (без HTML)."""
        raw = html.encode("utf-8")
        return {
            "source_url": MRZ_DISCLOSURE_URL,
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
                    "decision_date": (
                        issue.placement_date.isoformat() if issue.placement_date else None
                    ),
                }
                for issue in issues
            ],
        }

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать страницу раскрытия одним запросом и отобрать свежие выпуски."""
        html = await self._client.get_text(MRZ_DISCLOSURE_URL)
        issues = self.parse_catalog(html)
        selected = issues[:limit] if limit > 0 else issues
        raw = html.encode("utf-8")
        return OisCatalog(
            source_url=MRZ_DISCLOSURE_URL,
            payload=self.catalog_payload(html, issues=issues),
            issues=selected,
            raw_bytes=raw,
            raw_content_type=HTML_CONTENT_TYPE,
        )

    def _to_raw_issue(self, document: MrzDocument) -> RawOisIssue:
        """Документ решения → DTO сырого выпуска (без выдуманных чисел и ИНН)."""
        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=document.code,
            title=document.display_title,
            source_url=MRZ_DISCLOSURE_URL,
            pdf_url=document.url,
            issuer_name=document.issuer_name,
            # Даты размещения на странице нет: дата решения — единственная опорная дата.
            placement_date=document.decision_date,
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
