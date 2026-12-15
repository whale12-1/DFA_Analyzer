"""Живой коннектор ОИС «Мастерчейн» (`masterchain.ru`, этап 7.3).

Страница «Раскрытие информации → Решения о выпуске» — статический HTML
(Bitrix). Каждая карточка ``a.doc_card`` содержит ссылку на PDF решения,
название («Решение о выпуске ЦФА от 24.12.2024 ПАО Банк ВТБ») и дату
публикации. Рядом с каждым PDF лежит отсоединённая подпись ``.sig`` и ссылка
``УКЭП решения о выпуске`` — подписи в выпуски не попадают.

Каталог листается страницами ``?PAGEN_1=2..5`` (по 6 PDF на страницу, всего
≈29–30 решений за 2023–2024 гг.); коннектор обходит все страницы пагинации и
собирает их в один снимок Raw (HTML-страницы склеиваются маркерами страниц).

Данные, которые есть в HTML: ссылка на PDF, название, дата решения и
публикации. Номинал, ставка, ИНН/ОГРН и график выплат публикуются только в
PDF, поэтому остальные поля нормализатор не выдумывает — их извлечёт
``extract-pdfs`` профилем ``masterchain_decision``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import ClassVar, Final
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from core.time import MOSCOW_TZ, ensure_utc
from ingestion.html import normalize_whitespace
from ingestion.ois.base import OisCatalog, RawOisIssue, parse_ru_date
from ingestion.ois.documents import ArchiveDocumentConnector

#: Страница «Решения о выпуске» ОИС «Мастерчейн».
MASTERCHAIN_DISCLOSURE_URL: Final = "https://www.masterchain.ru/disclosure/resheniya-o-vypuske/"
#: Базовый адрес сайта (для относительных ссылок `/upload/iblock/...`).
MASTERCHAIN_BASE_URL: Final = "https://www.masterchain.ru"
#: `Content-Type` снимка страниц в контуре Raw.
HTML_CONTENT_TYPE: Final = "text/html"
#: Префикс стабильного `external_id` выпуска.
CODE_PREFIX: Final = "MCH"
#: Защитный предел числа страниц пагинации.
MAX_PAGES: Final = 20

#: «Решение о выпуске ЦФА от 24.12.2024 ПАО Банк ВТБ» — дата и эмитент.
_TITLE_TAIL_RE: Final = re.compile(r"от\s+(\d{2}\.\d{2}\.\d{4})\s*(.*)$", re.IGNORECASE)
#: Дата публикации в карточке: «25.12.2024 11:00:00» (МСК).
_PUBLISHED_RE: Final = re.compile(r"(\d{2}\.\d{2}\.\d{4})(?:\s+(\d{2}):(\d{2})(?::(\d{2}))?)?")
_PAGE_LINK_RE: Final = re.compile(r"PAGEN_1=(\d+)")
_MIN_MOMENT: Final = datetime.min.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class MasterchainDocument:
    """Документ «Решение о выпуске ЦФА» на странице раскрытия Мастерчейна."""

    #: Стабильный код выпуска (`MCH-24122024-1A2B3C4D`) — `external_id`.
    code: str
    url: str
    title: str
    #: Дата решения из названия («от 24.12.2024»), ``None`` — не указана.
    decision_date: date | None
    #: Дата/момент публикации из карточки (МСК).
    published_date: date | None
    published_at: datetime | None
    #: Эмитент из названия («ПАО Банк ВТБ»), ``None`` — не распознан.
    issuer_name: str | None


def _published_fields(text: str) -> tuple[date | None, datetime | None]:
    """Дата и aware-момент публикации карточки (``None`` — даты нет)."""
    match = _PUBLISHED_RE.search(normalize_whitespace(text))
    if match is None:
        return None, None
    parsed_date = parse_ru_date(match.group(1))
    if parsed_date is None:
        return None, None
    hour = int(match.group(2) or 0)
    minute = int(match.group(3) or 0)
    second = int(match.group(4) or 0)
    try:
        local = datetime(
            parsed_date.year,
            parsed_date.month,
            parsed_date.day,
            hour,
            minute,
            second,
            tzinfo=MOSCOW_TZ,
        )
    except ValueError:
        return parsed_date, None
    return parsed_date, ensure_utc(local)


def issue_code(url: str, decision_date: date | None) -> str:
    """Стабильный код выпуска из адреса PDF и даты решения.

    Имя файла PDF у Мастерчейна — случайный хэш ``iblock``, поэтому код
    строится из даты решения и короткого SHA-256 адреса: повторный прогон даёт
    тот же ``external_id``, а две публикации одного дня не склеиваются.
    """
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8].upper()
    if decision_date is not None:
        return f"{CODE_PREFIX}-{decision_date:%d%m%Y}-{digest}"
    return f"{CODE_PREFIX}-{digest}"


def parse_documents(
    html: str,
    *,
    base_url: str = MASTERCHAIN_BASE_URL,
) -> tuple[MasterchainDocument, ...]:
    """Разобрать HTML страницы раскрытия в документы решений (свежие первыми).

    Карточки подписей ``.sig`` и любые ссылки без PDF пропускаются.
    """
    soup = BeautifulSoup(html, "lxml")
    chosen: dict[str, MasterchainDocument] = {}
    for anchor in soup.select("a.doc_card[href]"):
        href = anchor.get("href")
        if not isinstance(href, str):
            continue
        url = urljoin(base_url, href.strip())
        path = urlsplit(url).path.lower()
        if not path.endswith(".pdf"):
            continue
        title_node = anchor.select_one(".doc_card__title")
        date_node = anchor.select_one(".doc_card__date")
        title = normalize_whitespace(
            title_node.get_text(" ", strip=True) if title_node is not None else ""
        )
        if not title:
            title = f"Решение о выпуске ЦФА {url.rsplit('/', 1)[-1]}"
        decision_date: date | None = None
        issuer_name: str | None = None
        tail = _TITLE_TAIL_RE.search(title)
        if tail is not None:
            decision_date = parse_ru_date(tail.group(1))
            issuer_name = normalize_whitespace(tail.group(2)) or None
        published_date, published_at = _published_fields(
            date_node.get_text(" ", strip=True) if date_node is not None else ""
        )
        code = issue_code(url, decision_date)
        document = MasterchainDocument(
            code=code,
            url=url,
            title=title[:512],
            decision_date=decision_date,
            published_date=published_date,
            published_at=published_at,
            issuer_name=issuer_name,
        )
        current = chosen.get(code)
        if current is None or (published_at or _MIN_MOMENT) >= (
            current.published_at or _MIN_MOMENT
        ):
            chosen[code] = document
    return tuple(
        sorted(
            chosen.values(),
            key=lambda document: (
                document.decision_date or date.min,
                document.published_date or date.min,
                document.code,
            ),
            reverse=True,
        )
    )


def pagination_pages(html: str) -> int:
    """Максимальный номер страницы пагинации, найденный в HTML (минимум 1)."""
    numbers = [int(value) for value in _PAGE_LINK_RE.findall(html)]
    if not numbers:
        return 1
    return max(1, min(max(numbers), MAX_PAGES))


def _snapshot_bytes(pages: tuple[str, ...]) -> bytes:
    """Склеить HTML-страницы каталога в один снимок Raw с маркерами страниц."""
    if len(pages) == 1:
        return pages[0].encode("utf-8")
    parts = [f"<!-- masterchain page {index + 1} -->\n{page}" for index, page in enumerate(pages)]
    return "\n".join(parts).encode("utf-8")


class MasterchainConnector(ArchiveDocumentConnector):
    """Каталог решений о выпуске ЦФА ОИС «Мастерчейн» (`masterchain.ru`)."""

    ois_name: ClassVar[str] = "Мастерчейн"
    source: ClassVar[str] = "ois_masterchain"
    slug: ClassVar[str] = "masterchain"
    request_pause_seconds: ClassVar[float] = 0.3

    def parse_catalog(
        self,
        html: str,
        *,
        base_url: str = MASTERCHAIN_BASE_URL,
    ) -> tuple[RawOisIssue, ...]:
        """Разобрать HTML страницы в сырые выпуски (сначала свежие)."""
        return tuple(
            self._to_raw_issue(document) for document in parse_documents(html, base_url=base_url)
        )

    def catalog_payload(
        self,
        pages: tuple[str, ...],
        *,
        issues: tuple[RawOisIssue, ...],
    ) -> dict[str, object]:
        """Компактный снимок каталога для ``raw_documents.raw_payload``."""
        joined = "\n".join(pages).encode("utf-8")
        return {
            "source_url": MASTERCHAIN_DISCLOSURE_URL,
            "content_kind": "html",
            "pages": len(pages),
            "html_sha256": hashlib.sha256(joined).hexdigest(),
            "html_size_bytes": len(joined),
            "issues_total": len(issues),
            "issues": [
                {
                    "external_id": issue.external_id,
                    "title": issue.title,
                    "issuer_name": issue.issuer_name,
                    "document_url": issue.pdf_url,
                    "decision_date": (
                        issue.placement_date.isoformat() if issue.placement_date else None
                    ),
                }
                for issue in issues
            ],
        }

    async def _fetch_pages(self) -> tuple[str, ...]:
        """Скачать первую страницу и все страницы пагинации ``?PAGEN_1=N``."""
        first = await self._client.get_text(MASTERCHAIN_DISCLOSURE_URL)
        total = pagination_pages(first)
        pages = [first]
        for number in range(2, total + 1):
            await self._sleep_between_requests()
            pages.append(
                await self._client.get_text(
                    MASTERCHAIN_DISCLOSURE_URL, params={"PAGEN_1": str(number)}
                )
            )
        return tuple(pages)

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать все страницы решений и отобрать не более ``limit`` выпусков."""
        pages = await self._fetch_pages()
        chosen: dict[str, MasterchainDocument] = {}
        for page in pages:
            for document in parse_documents(page):
                chosen.setdefault(document.code, document)
        documents = tuple(
            sorted(
                chosen.values(),
                key=lambda document: (
                    document.decision_date or date.min,
                    document.published_date or date.min,
                    document.code,
                ),
                reverse=True,
            )
        )
        issues = tuple(self._to_raw_issue(document) for document in documents)
        selected = issues[:limit] if limit > 0 else issues
        return OisCatalog(
            source_url=MASTERCHAIN_DISCLOSURE_URL,
            payload=self.catalog_payload(pages, issues=issues),
            issues=selected,
            raw_bytes=_snapshot_bytes(pages),
            raw_content_type=HTML_CONTENT_TYPE,
        )

    def _to_raw_issue(self, document: MasterchainDocument) -> RawOisIssue:
        """Документ решения → DTO сырого выпуска (без выдуманных параметров)."""
        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=document.code,
            title=document.title,
            source_url=MASTERCHAIN_DISCLOSURE_URL,
            pdf_url=document.url,
            issuer_name=document.issuer_name,
            # Дата решения — единственная опорная дата каталога.
            placement_date=document.decision_date,
            payload={
                "code": document.code,
                "file_name": document.url.rsplit("/", 1)[-1],
                "document_url": document.url,
                "decision_date": (
                    document.decision_date.isoformat() if document.decision_date else None
                ),
                "published_date": (
                    document.published_date.isoformat() if document.published_date else None
                ),
                "published_at": (
                    document.published_at.isoformat() if document.published_at else None
                ),
                "issuer_name": document.issuer_name,
            },
        )


__all__ = [
    "CODE_PREFIX",
    "HTML_CONTENT_TYPE",
    "MASTERCHAIN_BASE_URL",
    "MASTERCHAIN_DISCLOSURE_URL",
    "MAX_PAGES",
    "MasterchainConnector",
    "MasterchainDocument",
    "issue_code",
    "pagination_pages",
    "parse_documents",
]
