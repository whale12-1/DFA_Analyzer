"""Живой коннектор ОИС «СПБ Биржа» (`ois.spbexchange.ru`, этап 3А-2).

Каталог решений отдаётся **одной статической HTML-страницей** (~2.9 МБ): таблиц
и карточек выпусков в разметке нет, решения идут плоским списком ссылок с
осмысленными именами файлов, кириллица в пути закодирована (`%D0%A0…`).
Наблюдение (декабрь 2026): 200 ссылок — 153 `.zip`, 19 `.pdf`, 11 `.docx`,
1 `.sign`; коды решений вида `SPD100000120` / `SPH100000002`.

Порядок выбора документа одного решения: прямой `.pdf` → `.zip` → `.docx`
(архивы распаковываются через `ingestion.archive`); `.sig`/`.7z` пропускаются.
Страница скачивается **один раз** за прогон, снимок HTML сохраняется в
`raw_documents` (файл в `FileStorage`, SHA-256 от HTML).

ИНН, номинал, ставка и даты выплат в HTML **не публикуются** — они есть только
внутри PDF, поэтому выпуски сохраняются со статусом ``needs_extraction`` и
привязанным `document_raw_id` (разбор — `./scripts/dev.ps1 extract-pdfs`).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from typing import ClassVar, Final
from urllib.parse import unquote

from ingestion.html import extract_document_links, normalize_whitespace
from ingestion.ois.base import OisCatalog, RawOisIssue, parse_ru_date
from ingestion.ois.documents import DOCUMENT_PRIORITY, ArchiveDocumentConnector, document_kind

#: Страница раскрытия решений о выпуске (единственный адрес площадки).
SPB_OIS_SITE: Final = "https://ois.spbexchange.ru/"
#: `Content-Type` снимка страницы в контуре Raw.
HTML_CONTENT_TYPE: Final = "text/html"

#: Код решения: `SPD100000120`, `SPH100000002` (буквы + цифры, только ASCII).
_DECISION_CODE_RE: Final[re.Pattern[str]] = re.compile(r"\b([A-Z]{2,4}\d{6,12})\b")
#: Признаки вторичного документа в подписи ссылки («Изменения», «Приложение»).
_SECONDARY_MARKERS: Final[tuple[str, ...]] = ("изменени", "приложени", "дополнительн")


@dataclass(frozen=True, slots=True)
class DecisionDocument:
    """Документ одного решения о выпуске, найденный на странице ОИС."""

    #: Код решения из имени файла/подписи ссылки (`SPD100000120`).
    code: str
    #: Абсолютный адрес документа (`pdf_url` выпуска).
    url: str
    #: Имя файла как его опубликовала площадка (кириллица раскодирована).
    file_name: str
    #: ``pdf`` — прямой документ, ``zip`` — архив с PDF внутри.
    kind: str
    #: Видимый текст ссылки со страницы (нормализованные пробелы).
    link_text: str
    #: Дата решения из подписи ссылки (`None` — в тексте даты нет).
    decision_date: date | None

    @property
    def is_secondary(self) -> bool:
        """Документ похож на «изменения»/«приложение», а не на само решение."""
        lowered = f"{self.file_name} {self.link_text}".lower()
        return any(marker in lowered for marker in _SECONDARY_MARKERS)

    @property
    def title(self) -> str:
        """Название выпуска: подпись ссылки, при необходимости с кодом решения."""
        text = self.link_text or f"Решение о выпуске {self.code}"
        if self.code not in text:
            text = f"{text} ({self.code})"
        return text[:512]


def decision_code(url: str, text: str = "") -> str | None:
    """Код решения из адреса или подписи ссылки (``None`` — ссылка не о выпуске)."""
    for value in (url, text):
        match = _DECISION_CODE_RE.search(value.upper())
        if match is not None:
            return match.group(1)
    return None


def group_decision_documents(
    html: str,
    base_url: str = SPB_OIS_SITE,
) -> tuple[DecisionDocument, ...]:
    """Сгруппировать ссылки страницы по решениям и выбрать основной документ.

    Возвращает документы в порядке «сначала свежие» (по дате решения, затем по
    коду). Для одного кода берётся прямой PDF, иначе zip; вторичные документы
    («изменения», «приложение») уступают основному.
    """
    chosen: dict[str, DecisionDocument] = {}
    for link in extract_document_links(html, base_url):
        if link.is_signature:
            continue
        kind = document_kind(link, allow_docx=True)
        if kind is None:
            continue
        decoded = unquote(link.url)
        code = decision_code(decoded, link.text)
        if code is None:
            continue
        candidate = DecisionDocument(
            code=code,
            url=link.url,
            file_name=decoded.rsplit("/", 1)[-1],
            kind=kind,
            link_text=normalize_whitespace(link.text),
            decision_date=parse_ru_date(link.text),
        )
        current = chosen.get(code)
        if current is None or _document_rank(candidate) < _document_rank(current):
            chosen[code] = candidate
    return tuple(
        sorted(
            chosen.values(),
            key=lambda document: (document.decision_date or date.min, document.code),
            reverse=True,
        )
    )


def _document_rank(document: DecisionDocument) -> tuple[int, int]:
    """Порядок выбора: основной документ важнее вторичного, прямой PDF — архива."""
    return (int(document.is_secondary), DOCUMENT_PRIORITY[document.kind])


class SpbExchangeConnector(ArchiveDocumentConnector):
    """Каталог решений о выпуске ОИС «СПБ Биржа» (`ois.spbexchange.ru`)."""

    ois_name: ClassVar[str] = "СПБ Биржа"
    source: ClassVar[str] = "ois_spbexchange"
    slug: ClassVar[str] = "spbexchange"
    request_pause_seconds: ClassVar[float] = 0.2

    def parse_catalog(
        self,
        html: str,
        *,
        base_url: str = SPB_OIS_SITE,
    ) -> tuple[RawOisIssue, ...]:
        """Разобрать HTML-страницу в решения о выпуске (сначала свежие)."""
        return tuple(
            self._to_raw_issue(document) for document in group_decision_documents(html, base_url)
        )

    def catalog_payload(self, html: str, *, issues: tuple[RawOisIssue, ...]) -> dict[str, object]:
        """Компактный снимок каталога для `raw_documents.raw_payload` (без HTML)."""
        raw = html.encode("utf-8")
        return {
            "source_url": SPB_OIS_SITE,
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
        """Забрать страницу решений одним запросом и отобрать свежие выпуски."""
        html = await self._client.get_text(SPB_OIS_SITE)
        issues = self.parse_catalog(html)
        selected = issues[:limit] if limit > 0 else issues
        raw = html.encode("utf-8")
        return OisCatalog(
            source_url=SPB_OIS_SITE,
            payload=self.catalog_payload(html, issues=issues),
            issues=selected,
            raw_bytes=raw,
            raw_content_type=HTML_CONTENT_TYPE,
        )

    def _to_raw_issue(self, document: DecisionDocument) -> RawOisIssue:
        """Документ решения → DTO сырого выпуска (без выдуманных чисел и ИНН)."""
        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=document.code,
            title=document.title,
            source_url=SPB_OIS_SITE,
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
