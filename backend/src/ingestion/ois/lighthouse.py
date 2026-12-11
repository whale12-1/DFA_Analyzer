"""Живой коннектор ОИС «Лайтхаус» (`cfa.digital/disclosure`, этап 3Г-2).

Страница раскрытия — обычный серверный HTML (без JS): каждый документ лежит в
блоке `div.documents-item`, где `h2.documents-item__heading` — название
(«Решение № 10 о выпуске цифровых финансовых активов (токенов) с оплатой
денежными средствами от «25» февраля 2026 г.»), а ссылка «Скачать» ведёт на
файл в корне сайта (`/Решение о выпуске №10.zip`). Наблюдение (11.12.2026):
10 решений (9 `.pdf` + 1 `.zip`) и несколько служебных PDF (правила,
регламенты, политика) — они в каталог выпусков не попадают.

Текст ссылки у всех документов одинаковый («Скачать»), поэтому название и дата
берутся из заголовка блока, а связывание идёт по **номеру решения** (`№ N`):
он есть и в заголовке, и в имени файла. Номер же служит `external_id`
(`LIGHTHOUSE-10`) — стабильно и без домыслов о тикере.

Дата решения записана по-русски («25» февраля 2026 г.), поэтому парсится
отдельным помощником :func:`parse_ru_month_date`, а не `parse_ru_date`.

ИНН, номинал, ставка и график в HTML **не публикуются** — они внутри PDF,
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
from urllib.parse import unquote

from ingestion.html import extract_document_links, extract_text_blocks, normalize_whitespace
from ingestion.ois.base import OisCatalog, RawOisIssue
from ingestion.ois.documents import DOCUMENT_PRIORITY, ArchiveDocumentConnector, document_kind

#: Страница раскрытия информации ООО «Лайтхаус».
LIGHTHOUSE_DISCLOSURE_URL: Final = "https://cfa.digital/disclosure"
#: `Content-Type` снимка страницы в контуре Raw.
HTML_CONTENT_TYPE: Final = "text/html"
#: Селектор заголовка блока документа (название выпуска).
HEADING_SELECTOR: Final = "h2.documents-item__heading"

#: Заголовок решения о выпуске: «Решение № 10 о выпуске …».
_DECISION_HEADING_RE: Final[re.Pattern[str]] = re.compile(
    r"№\s*(\d+)\s+о\s+выпуске",
    re.IGNORECASE,
)
#: Номер документа в заголовке или имени файла (`№10`, `№ 10`).
_NUMBER_RE: Final[re.Pattern[str]] = re.compile(r"№\s*(\d+)")
#: Русская дата из заголовка: ««25» февраля 2026 г.».
_RU_MONTH_DATE_RE: Final[re.Pattern[str]] = re.compile(
    r"«?\s*(?P<day>\d{1,2})\s*»?\s+(?P<month>[А-Яа-яЁё]+)\s+(?P<year>\d{4})"
)
#: Месяцы в родительном падеже (так их печатает площадка).
_RU_MONTHS: Final[dict[str, int]] = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
}
#: Префикс `external_id` выпуска Лайтхауса.
CODE_PREFIX: Final = "LIGHTHOUSE-"


@dataclass(frozen=True, slots=True)
class LighthouseDocument:
    """Документ решения о выпуске, найденный на странице раскрытия Лайтхауса."""

    #: Номер решения из заголовка/имени файла (`10`).
    number: int
    #: Стабильный код выпуска (`LIGHTHOUSE-10`) — `external_id`.
    code: str
    #: Абсолютный адрес документа (`pdf_url` выпуска).
    url: str
    #: Имя файла как его опубликовала площадка (кириллица раскодирована).
    file_name: str
    #: ``pdf`` — прямой документ, ``zip`` — архив с PDF внутри.
    kind: str
    #: Заголовок блока (`Решение № 10 о выпуске …`) — название выпуска.
    heading: str
    #: Дата решения из заголовка (`None` — даты в заголовке нет).
    decision_date: date | None

    @property
    def title(self) -> str:
        """Название выпуска: заголовок блока, при необходимости с номером."""
        return (self.heading or f"Решение {self.code} о выпуске")[:512]


def parse_ru_month_date(text: str | None) -> date | None:
    """Дата из русского текста (««25» февраля 2026 г.» → ``2026-02-25``).

    Возвращает ``None``, если месяца в тексте нет или дата несуществующая:
    дата не выдумывается, её отсутствие — законное состояние источника.
    """
    if not text:
        return None
    match = _RU_MONTH_DATE_RE.search(text)
    if match is None:
        return None
    month = _RU_MONTHS.get(match.group("month").lower())
    if month is None:
        return None
    try:
        return date(int(match.group("year")), month, int(match.group("day")))
    except ValueError:
        return None


def issue_number(text: str | None) -> int | None:
    """Номер решения из текста (`Решение № 10 о выпуске` / `… №10.zip`)."""
    if not text:
        return None
    match = _NUMBER_RE.search(text)
    return int(match.group(1)) if match is not None else None


def decision_headings(html: str) -> dict[int, str]:
    """Заголовки блоков-решений: ``{номер: заголовок}``.

    Служебные документы («Правила ОИС», «Регламент…», «Политика…») отбрасываются:
    у них нет «№ N о выпуске», и это не выпуски.
    """
    headings: dict[int, str] = {}
    for text in extract_text_blocks(html, HEADING_SELECTOR):
        match = _DECISION_HEADING_RE.search(text)
        if match is None:
            continue
        headings[int(match.group(1))] = normalize_whitespace(text)
    return headings


def group_documents(
    html: str,
    base_url: str = LIGHTHOUSE_DISCLOSURE_URL,
) -> tuple[LighthouseDocument, ...]:
    """Собрать документы решений, связав ссылки с заголовками по номеру.

    Возвращает документы в порядке «сначала свежие» (по дате решения, затем по
    номеру). Для одного номера прямой PDF важнее архива.
    """
    headings = decision_headings(html)
    if not headings:
        return ()
    chosen: dict[int, LighthouseDocument] = {}
    for link in extract_document_links(html, base_url):
        if link.is_signature:
            continue
        kind = document_kind(link)
        if kind is None:
            continue
        number = issue_number(unquote(link.url))
        if number is None or number not in headings:
            continue
        heading = headings[number]
        candidate = LighthouseDocument(
            number=number,
            code=f"{CODE_PREFIX}{number}",
            url=link.url,
            file_name=unquote(link.url).rsplit("/", 1)[-1],
            kind=kind,
            heading=heading,
            decision_date=parse_ru_month_date(heading),
        )
        current = chosen.get(number)
        if current is None or DOCUMENT_PRIORITY[kind] < DOCUMENT_PRIORITY[current.kind]:
            chosen[number] = candidate
    return tuple(
        sorted(
            chosen.values(),
            key=lambda document: (document.decision_date or date.min, document.number),
            reverse=True,
        )
    )


class LighthouseConnector(ArchiveDocumentConnector):
    """Каталог решений о выпуске ЦФА ООО «Лайтхаус» (`cfa.digital/disclosure`)."""

    ois_name: ClassVar[str] = "Лайтхаус"
    source: ClassVar[str] = "ois_lighthouse"
    slug: ClassVar[str] = "lighthouse"
    request_pause_seconds: ClassVar[float] = 0.3

    def parse_catalog(
        self,
        html: str,
        *,
        base_url: str = LIGHTHOUSE_DISCLOSURE_URL,
    ) -> tuple[RawOisIssue, ...]:
        """Разобрать HTML-страницу раскрытия в решения о выпуске (сначала свежие)."""
        return tuple(self._to_raw_issue(document) for document in group_documents(html, base_url))

    def catalog_payload(self, html: str, *, issues: tuple[RawOisIssue, ...]) -> dict[str, object]:
        """Компактный снимок каталога для `raw_documents.raw_payload` (без HTML)."""
        raw = html.encode("utf-8")
        return {
            "source_url": LIGHTHOUSE_DISCLOSURE_URL,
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
        html = await self._client.get_text(LIGHTHOUSE_DISCLOSURE_URL)
        issues = self.parse_catalog(html)
        selected = issues[:limit] if limit > 0 else issues
        raw = html.encode("utf-8")
        return OisCatalog(
            source_url=LIGHTHOUSE_DISCLOSURE_URL,
            payload=self.catalog_payload(html, issues=issues),
            issues=selected,
            raw_bytes=raw,
            raw_content_type=HTML_CONTENT_TYPE,
        )

    def _to_raw_issue(self, document: LighthouseDocument) -> RawOisIssue:
        """Документ решения → DTO сырого выпуска (без выдуманных чисел и ИНН)."""
        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=document.code,
            title=document.title,
            source_url=LIGHTHOUSE_DISCLOSURE_URL,
            pdf_url=document.url,
            # Даты размещения на странице нет: дата решения — единственная опорная дата.
            placement_date=document.decision_date,
            payload={
                "code": document.code,
                "issue_number": document.number,
                "document_kind": document.kind,
                "file_name": document.file_name,
                "heading": document.heading,
            },
        )
