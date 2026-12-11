"""Живой коннектор ОИС «ВТБ Капитал Трейдинг» (`vtbcapital.ru`, этап 3Г-2).

Страница раскрытия — статический HTML (~150 КБ): решения о выпуске идут плоским
списком файлов. Наблюдение (11.12.2026): 22 решения в `.rar`, **3 прямых PDF**
(`Reshenie-o-vypuske-TSFA-VTBFI9-…pdf`) и 1 `.zip` (`…VTB11…zip`), плюс правила,
требования и подписи `.sig`. Это отдельный оператор со своими сериями (`VTBF*`,
`VTBFI*`, `DP*`, `VTB*`), а не дубли Банка ВТБ.

Порядок выбора документа одного решения: прямой `.pdf` → `.zip` (PDF
распаковывается через `ingestion/archive.py`). Архивы `.rar` коннектор не
распаковывает (нет зависимости `rarfile`/`unrar`): такие решения **пропускаются
осознанно** и считаются в `raw_payload.documents_skipped`, чтобы пропажа была
видна в Raw, а не выглядела как «площадка отдала меньше документов».

Дата в подписи ссылки — дата решения; она сохраняется как ``placement_date``
(других дат страница не публикует), номинал/ставка/ИНН не выдумываются: выпуски
остаются ``needs_extraction`` до разбора PDF (`extract-pdfs`).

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

import structlog

from ingestion.html import ExtractedLink, extract_document_links, normalize_whitespace
from ingestion.ois.base import OisCatalog, RawOisIssue, parse_ru_date
from ingestion.ois.documents import DOCUMENT_PRIORITY, ArchiveDocumentConnector, document_kind

logger = structlog.get_logger(__name__)

#: Страница раскрытия решений о выпуске ЦФА ООО «ВТБ Капитал Трейдинг».
VTBCAPITAL_DFA_URL: Final = "https://www.vtbcapital.ru/about/information-disclosure/dfa/"
#: `Content-Type` снимка страницы в контуре Raw.
HTML_CONTENT_TYPE: Final = "text/html"

#: Подпись «Решение о выпуске» в тексте ссылки или в имени файла.
_DECISION_RE: Final[re.Pattern[str]] = re.compile(
    r"решени\w*\s+(?:о|об)\s+(?:выпуск|эмисси)|reshenie[\s_-]*o[\s_-]*vypuske",
    re.IGNORECASE,
)
#: Код выпуска: `VTBF6`, `VTBFI9`, `VTB11`, `DP10` (регистр не важен).
_CODE_RE: Final[re.Pattern[str]] = re.compile(r"\b(?:vtbfi?\d+|vtb\d+|dp\d+)\b", re.IGNORECASE)
#: Служебный хвост подписи ссылки: размер файла, формат, время выгрузки.
_SIZE_TAIL_RE: Final[re.Pattern[str]] = re.compile(r"\s+\d+[.,]\d+\s*мб\..*$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class VtbCapitalDocument:
    """Документ решения о выпуске, найденный на странице ВТБ Капитал Трейдинг."""

    #: Код выпуска (`VTBFI9`, `DP10`) — `external_id` в `dfa_issues`.
    code: str
    #: Абсолютный адрес документа (`pdf_url` выпуска).
    url: str
    #: Имя файла как его опубликовала площадка.
    file_name: str
    #: ``pdf`` — прямой документ, ``zip`` — архив с PDF внутри.
    kind: str
    #: Название документа (без хвоста `0.42 мб. pdf 25.04.2025 10:05`).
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


def clean_caption(text: str) -> str:
    """Название документа без хвоста `0.42 мб. pdf 25.04.2025 10:05`."""
    return normalize_whitespace(_SIZE_TAIL_RE.sub("", normalize_whitespace(text)))


def issue_code(url: str, text: str = "") -> str:
    """Код выпуска из подписи ссылки, а если её нет — из имени файла.

    :returns: ``VTBF6`` / ``VTBFI9`` / ``DP10``; если кода в источнике нет —
        слаг имени файла (стабильный, но не совпадает с тикером площадки).
    """
    for value in (text, unquote(url)):
        match = _CODE_RE.search(value)
        if match is not None:
            return match.group(0).upper()
    stem = unquote(url).rsplit("/", 1)[-1].rsplit(".", 1)[0]
    fallback = re.sub(r"[^A-Za-z0-9]+", "-", stem).strip("-")
    return (fallback or "vtbcapital")[:128].upper()


def is_decision_link(link: ExtractedLink) -> bool:
    """Ссылка ведёт на «Решение о выпуске» (а не на правила/требования)."""
    haystack = f"{link.text} {unquote(link.url)}"
    return _DECISION_RE.search(haystack) is not None


def unsupported_documents(
    html: str,
    base_url: str = VTBCAPITAL_DFA_URL,
) -> tuple[str, ...]:
    """Имена документов решений в формате, который коннектор не распаковывает.

    Сейчас это `.rar` (22 из 29 решений на 11.12.2026): распаковка RAR требует
    внешнего `unrar`, которого нет в зависимостях. Имена попадают в
    `raw_payload.documents_skipped`, чтобы пропуск был виден в Raw.
    """
    names: list[str] = []
    for link in extract_document_links(html, base_url):
        if link.is_signature or not is_decision_link(link):
            continue
        if document_kind(link) is None:
            names.append(unquote(link.url).rsplit("/", 1)[-1])
    return tuple(names)


def group_documents(
    html: str,
    base_url: str = VTBCAPITAL_DFA_URL,
) -> tuple[VtbCapitalDocument, ...]:
    """Собрать документы решений, схлопнув дубли по коду выпуска.

    Возвращает документы в порядке «сначала свежие» (по дате решения, затем по
    коду). Для одного кода прямой PDF важнее архива; решения в `.rar` в выборку
    не попадают (см. :func:`unsupported_documents`).
    """
    chosen: dict[str, VtbCapitalDocument] = {}
    for link in extract_document_links(html, base_url):
        if link.is_signature or not is_decision_link(link):
            continue
        kind = document_kind(link)
        if kind is None:
            continue
        caption = clean_caption(link.text)
        code = issue_code(link.url, caption)
        candidate = VtbCapitalDocument(
            code=code,
            url=link.url,
            file_name=unquote(link.url).rsplit("/", 1)[-1],
            kind=kind,
            link_text=caption,
            decision_date=parse_ru_date(caption),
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


class VtbCapitalConnector(ArchiveDocumentConnector):
    """Каталог решений о выпуске ЦФА ООО «ВТБ Капитал Трейдинг»."""

    ois_name: ClassVar[str] = "ВТБ Капитал Трейдинг"
    source: ClassVar[str] = "ois_vtbcapital"
    slug: ClassVar[str] = "vtbcapital"
    request_pause_seconds: ClassVar[float] = 0.3

    def parse_catalog(
        self,
        html: str,
        *,
        base_url: str = VTBCAPITAL_DFA_URL,
    ) -> tuple[RawOisIssue, ...]:
        """Разобрать HTML-страницу раскрытия в решения о выпуске (сначала свежие)."""
        return tuple(self._to_raw_issue(document) for document in group_documents(html, base_url))

    def catalog_payload(self, html: str, *, issues: tuple[RawOisIssue, ...]) -> dict[str, object]:
        """Компактный снимок каталога для `raw_documents.raw_payload` (без HTML)."""
        raw = html.encode("utf-8")
        skipped = unsupported_documents(html)
        return {
            "source_url": VTBCAPITAL_DFA_URL,
            "content_kind": "html",
            "html_sha256": hashlib.sha256(raw).hexdigest(),
            "html_size_bytes": len(raw),
            "issues_total": len(issues),
            # Решения в `.rar` не поддерживаются — пропуск виден в Raw.
            "documents_skipped": len(skipped),
            "documents_skipped_names": list(skipped),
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
        html = await self._client.get_text(VTBCAPITAL_DFA_URL)
        issues = self.parse_catalog(html)
        skipped = unsupported_documents(html)
        if skipped:
            logger.warning(
                "ois_unsupported_documents_skipped",
                ois=self.slug,
                count=len(skipped),
                formats=(".rar",),
            )
        selected = issues[:limit] if limit > 0 else issues
        raw = html.encode("utf-8")
        return OisCatalog(
            source_url=VTBCAPITAL_DFA_URL,
            payload=self.catalog_payload(html, issues=issues),
            issues=selected,
            raw_bytes=raw,
            raw_content_type=HTML_CONTENT_TYPE,
        )

    def _to_raw_issue(self, document: VtbCapitalDocument) -> RawOisIssue:
        """Документ решения → DTO сырого выпуска (без выдуманных чисел и ИНН)."""
        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=document.code,
            title=document.title,
            source_url=VTBCAPITAL_DFA_URL,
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
