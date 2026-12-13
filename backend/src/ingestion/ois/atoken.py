"""Живой коннектор ОИС «А-Токен» (Альфа-Банк), этап 4Б.

У площадки нет публичного каталога выпусков: «Решения о выпуске» публикуются
ZIP-архивами на ``alfabank.servicecdn.ru``, а ссылки на них собирает публичная
лента агрегатора ЦФА.РФ — ``https://t.me/s/cfa_rf`` (HTML-версия канала, без
авторизации и без Telethon/Playwright):

* лента отдаёт посты с ``data-post="CFA_RF/<id>"``; в недельных дайджестах есть
  блок «А-Токен — N выпусков», где перед каждой ссылкой «Решение о выпуске»
  стоит карточка выпуска (эмитент, даты размещения, hardcap, ставка, погашение);
* пагинация в прошлое — ``?before=<min_post_id>``; по умолчанию просматривается
  до :data:`MAX_PAGES` страниц (≈160 постов) с ранней остановкой, когда собрано
  ``limit`` уникальных документов;
* документ — ``*.zip`` (внутри PDF решения и отсоединённые подписи ``.sig`` /
  ``.sgn``) или прямой ``*.pdf`` на том же домене.

Числа из текста ленты **не переносятся** в аналитические поля: канал — лишь
источник ссылок, а параметры выпуска (номинал, ставка, график) извлекаются из
PDF детерминированным экстрактором. В Raw сохраняются метаданные discovery —
адрес и дата поста, фрагмент текста, адрес документа, — чтобы каждое решение
было трассируемо до публикации.

Идемпотентность: повторный прогон заново читает ленту (в ней появляются новые
выпуски), но уже сохранённый PDF не скачивается (поиск по
``(source, external_id)`` в ``raw_documents``); снимок каталога детерминирован
и не содержит меток времени запуска.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import PurePosixPath
from typing import Any, ClassVar, Final
from urllib.parse import unquote, urlsplit

import structlog
from bs4 import BeautifulSoup
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import ensure_utc
from ingestion.archive import ArchiveError, extract_pdf_from_zip, signature_entries
from ingestion.html import normalize_whitespace, resolve_link
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.ois.base import (
    BaseOisConnector,
    DocumentRef,
    OisCatalog,
    RawOisIssue,
    document_file_name,
)
from ingestion.ois.documents import is_archive_url, is_zip_payload
from ingestion.raw import MAX_PDF_BYTES, RawDocumentError

logger = structlog.get_logger(__name__)

#: Публичная HTML-лента агрегатора ЦФА.РФ (канал ``@cfa_rf``).
TELEGRAM_CHANNEL: Final = "cfa_rf"
TELEGRAM_WEB_URL: Final = f"https://t.me/s/{TELEGRAM_CHANNEL}"
#: Канонический адрес поста в Telegram.
TELEGRAM_POST_URL: Final = f"https://t.me/{TELEGRAM_CHANNEL}/{{post_id}}"
#: Домен, на котором А-Токен публикует решения (ZIP и прямые PDF).
DOCUMENT_HOST: Final = "alfabank.servicecdn.ru"

#: Суффиксы документов, которые коннектор умеет забирать.
DOCUMENT_SUFFIXES: Final[tuple[str, ...]] = (".zip", ".pdf")
#: Предел просмотра ленты за прогон (≈20 постов на страницу).
MAX_PAGES: Final = 8
#: При заданной отсечке ``--since`` лента листается глубже — до 40 страниц:
#: старые выпуски встречаются редко, а остановка идёт по дате поста.
SINCE_MAX_PAGES: Final = 40
#: Вежливая пауза между страницами Telegram, секунды.
TELEGRAM_PAGE_PAUSE_SECONDS: Final = 0.5
#: Не более стольких одновременных загрузок документов с `alfabank.servicecdn.ru`.
MAX_CONCURRENT_DOWNLOADS: Final = 3
#: Предел размера ZIP-архива: у А-Токена встречаются архивы до 33 МБ
#: (PDF 20 МБ + подпись 26 МБ), поэтому лимит — 64 МБ.
MAX_ARCHIVE_BYTES: Final = 64 * 1024 * 1024

#: Разбор поста: ``data-post="CFA_RF/2095"`` (регистр канала не важен).
_POST_ID_RE: Final = re.compile(r"(\d+)\s*$")
#: Имя решения: ``reshenie_<КОД>_<дата>`` (``reshenie_ALFF-1-DTPB-122026-00021_4122026``).
_DECISION_NAME_RE: Final = re.compile(
    r"^reshenie[_-](?P<code>[A-Za-z0-9][A-Za-z0-9-]*?)_\d{6,8}$", re.IGNORECASE
)
#: Строки карточки выпуска, которые не являются наименованием эмитента.
_CARD_FIELD_PREFIXES: Final[tuple[str, ...]] = (
    "размещение:",
    "softcap",
    "hardcap",
    "ставка",
    "погашение",
    "решение о выпуске",
    "дата",
)
#: Служебные строки заголовков блоков («А-Токен — 11 выпусков»).
_HEADING_MARKERS: Final[tuple[str, ...]] = ("выпуск", "выпусков", "дайджест")


class AtokenDocumentError(ValueError):
    """Документ А-Токена не может быть сохранён (пустой адрес, превышен лимит)."""


@dataclass(frozen=True, slots=True)
class AtokenDocument:
    """Документ решения о выпуске, найденный в публичной ленте Telegram."""

    #: Детерминированный идентификатор выпуска (код из имени файла или хэш URL).
    external_id: str
    #: Код решения, если имя файла стандартное (``ALFF-1-DTPB-122026-00022``).
    code: str | None
    #: Адрес документа на `alfabank.servicecdn.ru`.
    url: str
    #: Имя файла как его опубликовали (кириллица раскодирована).
    file_name: str
    #: ``zip`` — архив с PDF, ``pdf`` — прямой документ.
    kind: str
    #: Номер поста и канонический адрес публикации.
    post_id: int
    post_url: str
    post_date: datetime | None
    #: Эмитент из карточки выпуска в тексте поста (``None`` — не распознан).
    issuer_name: str | None
    #: Короткий фрагмент текста поста перед ссылкой (трассируемость).
    post_excerpt: str

    def as_payload(self) -> dict[str, Any]:
        """Компактное описание документа для `raw_documents.raw_payload`."""
        return {
            "external_id": self.external_id,
            "code": self.code,
            "document_url": self.url,
            "document_kind": self.kind,
            "file_name": self.file_name,
            "telegram_post_url": self.post_url,
            "telegram_post_date": (
                self.post_date.isoformat() if self.post_date is not None else None
            ),
            "telegram_post_excerpt": self.post_excerpt,
            "issuer_name": self.issuer_name,
        }

    def to_raw_issue(self, ois_name: str) -> RawOisIssue:
        """DTO сырого выпуска: из ленты известны только ссылки и эмитент."""
        issuer = self.issuer_name or "А-Токен"
        title = f"{issuer} — Решение о выпуске {self.code or self.external_id}"
        return RawOisIssue(
            ois_name=ois_name,
            external_id=self.external_id,
            title=title[:512],
            source_url=self.post_url,
            pdf_url=self.url,
            issuer_name=self.issuer_name,
            payload=self.as_payload(),
        )


@dataclass(frozen=True, slots=True)
class TelegramPage:
    """Разобранная страница публичной ленты."""

    post_ids: tuple[int, ...]
    documents: tuple[AtokenDocument, ...]
    #: Даты постов страницы (для остановки обхода по отсечке ``--since``).
    post_dates: tuple[datetime, ...] = ()

    @property
    def min_post_id(self) -> int | None:
        """Самый старый пост страницы — курсор ``?before=`` следующей страницы."""
        return min(self.post_ids) if self.post_ids else None

    @property
    def oldest_post_date(self) -> datetime | None:
        """Дата самого старого поста страницы (``None`` — даты не распознаны)."""
        return min(self.post_dates) if self.post_dates else None


def telegram_page_url(before: int | None = None) -> str:
    """Адрес страницы ленты: последняя или история до ``before``."""
    if before is None:
        return TELEGRAM_WEB_URL
    return f"{TELEGRAM_WEB_URL}?before={before}"


def post_id_from_data_post(value: str | None) -> int | None:
    """Номер поста из ``data-post="CFA_RF/2095"`` (``None`` — разметка иная)."""
    if not isinstance(value, str):
        return None
    match = _POST_ID_RE.search(value)
    return int(match.group(1)) if match is not None else None


def document_code(file_name: str) -> str | None:
    """Код решения из имени файла (``reshenie_ALFF-…_4122026.zip``)."""
    name = unquote(file_name).replace("\\", "/").rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    match = _DECISION_NAME_RE.match(stem)
    return match.group("code").upper() if match is not None else None


def external_id_from_url(url: str) -> str:
    """Детерминированный ``external_id`` документа: код решения или хэш URL.

    Стандартное имя ``reshenie_<КОД>_<дата>.zip`` даёт читаемый код выпуска
    (``ALFF-1-DTPB-122026-00021``) — ровно тот, что напечатан в заголовке PDF.
    Для нестандартного имени возвращается нормализованный stem с коротким
    SHA-256 адреса: повторный прогон читает тот же идентификатор.
    """
    path = unquote(urlsplit(url).path)
    name = path.rsplit("/", 1)[-1]
    code = document_code(name)
    if code is not None:
        return code[:128]
    stem = PurePosixPath(name).stem if name else "atoken"
    slug = re.sub(r"[^0-9A-Za-z]+", "-", stem).strip("-").upper()[:100]
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:10]
    base = slug if len(slug) >= 3 and not slug.isdigit() else "ATOKEN"
    return f"{base}-{digest}"[:128]


def _document_from_link(url: str) -> tuple[str, str] | None:
    """``(имя файла, kind)`` для ссылки на документ А-Токена (``None`` — не он)."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if host != DOCUMENT_HOST and not host.endswith(f".{DOCUMENT_HOST}"):
        return None
    name = unquote(parts.path).rsplit("/", 1)[-1].strip()
    lowered = name.lower()
    if not name or not lowered.endswith(DOCUMENT_SUFFIXES):
        return None
    return name, ("zip" if lowered.endswith(".zip") else "pdf")


def _context_lines(anchor: Any) -> list[str]:
    """Строки карточки выпуска перед ссылкой (внутри того же блока поста)."""
    chunks: list[str] = []
    for sibling in anchor.previous_siblings:
        name = getattr(sibling, "name", None)
        if name == "a":
            break
        if name == "br":
            chunks.append("\n")
            continue
        getter = getattr(sibling, "get_text", None)
        chunks.append(getter(" ", strip=True) if callable(getter) else str(sibling))
    raw = "".join(reversed(chunks))
    return [line for line in (normalize_whitespace(part) for part in raw.split("\n")) if line]


def _clean_issuer(line: str) -> str:
    """Убрать эмодзи и висящие знаки из строки наименования эмитента."""
    cleaned = re.sub(r"^[^A-Za-zА-Яа-яЁё«\"'(]+", "", line).strip(" .,;—–-")
    return cleaned[:256]


def _issuer_name(lines: list[str]) -> str | None:
    """Эмитент из карточки выпуска: строка прямо перед «Размещение:»."""
    for index, line in enumerate(lines):
        lowered = line.lower()
        if lowered.startswith(_CARD_FIELD_PREFIXES):
            continue
        following = lines[index + 1].lower() if index + 1 < len(lines) else ""
        if following.startswith(("размещение:", "hardcap:", "погашение:")):
            return _clean_issuer(line)
    for line in reversed(lines):
        lowered = line.lower()
        if lowered.startswith(_CARD_FIELD_PREFIXES):
            continue
        if any(marker in lowered for marker in _HEADING_MARKERS):
            continue
        cleaned = _clean_issuer(line)
        if cleaned:
            return cleaned
    return None


def _excerpt(lines: list[str], *, limit: int = 300) -> str:
    """Короткий фрагмент карточки выпуска для Raw и логов."""
    return " | ".join(lines[-5:])[:limit]


def parse_telegram_page(html: str) -> TelegramPage:
    """Разобрать страницу ленты: посты, даты и документы А-Токена.

    Ссылки дедуплицируются по ``external_id`` (дайджест иногда повторяет
    документ); порядок — как в ленте, то есть от свежих к старым.
    """
    soup = BeautifulSoup(html, "lxml")
    post_ids: list[int] = []
    post_dates: list[datetime] = []
    documents: list[AtokenDocument] = []
    seen: set[str] = set()

    for message in soup.select(".tgme_widget_message"):
        raw_post = message.get("data-post")
        post_id = post_id_from_data_post(raw_post if isinstance(raw_post, str) else None)
        if post_id is not None:
            post_ids.append(post_id)
        post_url = TELEGRAM_POST_URL.format(post_id=post_id) if post_id is not None else ""
        time_node = message.select_one("time[datetime]")
        post_date: datetime | None = None
        if time_node is not None:
            raw_date = time_node.get("datetime")
            if isinstance(raw_date, str):
                try:
                    post_date = ensure_utc(datetime.fromisoformat(raw_date))
                except ValueError:
                    post_date = None
        if post_date is not None:
            post_dates.append(post_date)

        for anchor in message.select("a[href]"):
            href = anchor.get("href")
            if not isinstance(href, str):
                continue
            url = resolve_link(href, TELEGRAM_WEB_URL)
            if url is None:
                continue
            candidate = _document_from_link(url)
            if candidate is None:
                continue
            file_name, kind = candidate
            external_id = external_id_from_url(url)
            if external_id in seen:
                continue
            seen.add(external_id)
            lines = _context_lines(anchor)
            documents.append(
                AtokenDocument(
                    external_id=external_id,
                    code=document_code(file_name),
                    url=url,
                    file_name=file_name,
                    kind=kind,
                    post_id=post_id if post_id is not None else 0,
                    post_url=post_url,
                    post_date=post_date,
                    issuer_name=_issuer_name(lines),
                    post_excerpt=_excerpt(lines),
                )
            )

    return TelegramPage(
        post_ids=tuple(post_ids),
        documents=tuple(documents),
        post_dates=tuple(post_dates),
    )


class AtokenConnector(BaseOisConnector):
    """ОИС «А-Токен» (Альфа-Банк): ZIP/PDF решений из публичной ленты Telegram."""

    ois_name: ClassVar[str] = "А-Токен (Альфа-Банк)"
    source: ClassVar[str] = "ois_atoken"
    slug: ClassVar[str] = "atoken"
    request_pause_seconds: ClassVar[float] = 0.3
    supports_since: ClassVar[bool] = True

    def __init__(
        self,
        *,
        client: MarketHttpClient,
        request_pause_seconds: float | None = None,
        telegram_page_pause_seconds: float = TELEGRAM_PAGE_PAUSE_SECONDS,
        max_pages: int = MAX_PAGES,
        since: date | None = None,
    ) -> None:
        """Создать коннектор.

        :param telegram_page_pause_seconds: пауза между страницами `t.me`.
        :param max_pages: предел страниц ленты за прогон (минимум 1).
        :param since: нижняя граница отсечки (``None`` — без ограничения). При
            заданной отсечке лента листается глубже (:data:`SINCE_MAX_PAGES`),
            обход останавливается, когда дата поста становится раньше ``since``,
            а ZIP/PDF старше ``since`` не скачиваются (сохранённые в
            ``FileStorage`` — по-прежнему переиспользуются).
        """
        super().__init__(
            client=client,
            request_pause_seconds=request_pause_seconds,
            since=since,
        )
        self._telegram_pause = max(0.0, telegram_page_pause_seconds)
        self._max_pages = max(1, max_pages)
        self._downloads = asyncio.Semaphore(MAX_CONCURRENT_DOWNLOADS)

    # ------------------------------------------------------------------
    # Discovery: публичная лента t.me/cfa_rf
    # ------------------------------------------------------------------
    async def _fetch_page(self, before: int | None) -> TelegramPage:
        """Запросить и разобрать одну страницу ленты."""
        html = await self._client.get_text(telegram_page_url(before))
        return parse_telegram_page(html)

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Собрать документы А-Токена из ленты (не более ``limit`` выпусков).

        ``limit <= 0`` — просмотреть до :data:`MAX_PAGES` страниц целиком (или
        до :data:`SINCE_MAX_PAGES` при заданной отсечке ``since``). Остановка
        раньше срока — когда уникальных документов уже достаточно (лента большая,
        а ранние страницы содержат самые свежие выпуски) или когда дата самого
        старого поста страницы становится раньше ``since``.
        """
        documents: list[AtokenDocument] = []
        seen: set[str] = set()
        seen_posts: set[int] = set()
        posts_total = 0
        pages_fetched = 0
        before: int | None = None
        max_pages = (
            max(self._max_pages, SINCE_MAX_PAGES) if self._since is not None else self._max_pages
        )

        while pages_fetched < max_pages:
            if pages_fetched:
                await asyncio.sleep(self._telegram_pause)
            page = await self._fetch_page(before)
            pages_fetched += 1
            new_posts = [post_id for post_id in page.post_ids if post_id not in seen_posts]
            seen_posts.update(page.post_ids)
            posts_total += len(new_posts)
            if not page.post_ids:
                break

            for document in page.documents:
                if document.external_id in seen:
                    continue
                seen.add(document.external_id)
                documents.append(document)

            if limit > 0 and len(documents) >= limit:
                break
            oldest = page.oldest_post_date
            if self._since is not None and oldest is not None and oldest.date() < self._since:
                logger.info(
                    "ois_atoken_since_reached",
                    pages_fetched=pages_fetched,
                    oldest_post_date=oldest.date().isoformat(),
                    since=self._since.isoformat(),
                )
                break
            next_before = page.min_post_id
            if next_before is None or next_before == before:
                break
            before = next_before

        selected = documents[:limit] if limit > 0 else documents
        logger.info(
            "ois_atoken_catalog_fetched",
            posts_total=posts_total,
            pages_fetched=pages_fetched,
            documents_total=len(documents),
            selected=len(selected),
        )
        return OisCatalog(
            source_url=TELEGRAM_WEB_URL,
            payload={
                "source_url": TELEGRAM_WEB_URL,
                "channel": TELEGRAM_CHANNEL,
                "posts_total": posts_total,
                "pages_fetched": pages_fetched,
                "documents_total": len(documents),
                "documents": [document.as_payload() for document in documents],
            },
            issues=tuple(document.to_raw_issue(self.ois_name) for document in selected),
        )

    # ------------------------------------------------------------------
    # Документы: ZIP (PDF + подписи) или прямой PDF
    # ------------------------------------------------------------------
    def _discovery_payload(self, issue: RawOisIssue) -> dict[str, Any]:
        """Метаданные discovery из ленты для `raw_payload` документа."""
        source = issue.payload if isinstance(issue.payload, dict) else {}
        keys = (
            "telegram_post_url",
            "telegram_post_date",
            "telegram_post_excerpt",
            "document_url",
            "issuer_name",
        )
        return {key: source[key] for key in keys if source.get(key) is not None}

    async def _load_document_payload(self, issue: RawOisIssue) -> tuple[bytes, str, dict[str, Any]]:
        """Скачать документ и достать PDF из ZIP, зафиксировав подписи.

        :raises AtokenDocumentError: у выпуска нет адреса или файл превышает лимит.
        :raises ArchiveError: архив битый или не содержит PDF решения.
        """
        url = issue.pdf_url
        if not url:
            msg = f"{self.slug}: у выпуска {issue.external_id} нет адреса документа"
            raise AtokenDocumentError(msg)

        async with self._downloads:
            await self._sleep_between_requests()
            data = await self._client.get_bytes(url)

        discovery = self._discovery_payload(issue)
        source_name = document_file_name(url, fallback=issue.external_id)
        if not is_archive_url(url) and not is_zip_payload(data):
            if len(data) > MAX_PDF_BYTES:
                msg = f"PDF «{source_name}» больше лимита {MAX_PDF_BYTES} байт"
                raise AtokenDocumentError(msg)
            return data, source_name, discovery

        if len(data) > MAX_ARCHIVE_BYTES:
            msg = f"Архив «{source_name}» больше лимита {MAX_ARCHIVE_BYTES} байт"
            raise AtokenDocumentError(msg)

        file_name, pdf_bytes = extract_pdf_from_zip(data)
        signatures = signature_entries(data)
        logger.info(
            "ois_atoken_archive_unpacked",
            external_id=issue.external_id,
            archive_bytes=len(data),
            pdf_bytes=len(pdf_bytes),
            signatures=len(signatures),
            file_name=file_name,
        )
        extra: dict[str, Any] = {
            **discovery,
            "archive_url": self.document_source_url(issue),
            "archive_file_name": source_name,
            "archive_size_bytes": len(data),
            "unpacked_from_zip": True,
            "signature_present": bool(signatures),
            "signature_size_bytes": signatures[0][1] if signatures else None,
            "signature_file_name": signatures[0][0] if signatures else None,
            "signature_files": [
                {"file_name": name, "size_bytes": size} for name, size in signatures
            ],
        }
        return pdf_bytes, file_name, extra

    async def fetch_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
    ) -> DocumentRef | None:
        """Скачать решение, не прерывая синхронизацию из-за одного документа.

        404/403, битый ZIP, архив без PDF или превышение лимита логируются как
        пропуск: выпуск остаётся в каталоге без документа (`needs_extraction`).

        При заданной отсечке ``since`` архив/PDF старше этой даты не скачивается
        (ZIP весит 8–33 МБ): если документ уже сохранён в ``FileStorage``, он
        переиспользуется без повторной загрузки, иначе выпуск остаётся без
        документа до прогона без отсечки.
        """
        if self._document_before_since(issue):
            existing = await self._reuse_document(session, storage, issue=issue)
            logger.info(
                "ois_atoken_document_skipped_since",
                external_id=issue.external_id,
                post_date=issue.payload.get("telegram_post_date")
                if isinstance(issue.payload, dict)
                else None,
                reused=existing is not None,
            )
            return existing
        try:
            return await super().fetch_document(session, storage, issue=issue)
        except (
            ArchiveError,
            AtokenDocumentError,
            RawDocumentError,
            MarketHttpError,
            OSError,
        ) as exc:
            logger.warning(
                "ois_atoken_document_skipped",
                external_id=issue.external_id,
                url=issue.pdf_url,
                error=type(exc).__name__,
                detail=str(exc)[:300],
            )
            return None

    def _document_before_since(self, issue: RawOisIssue) -> bool:
        """Документ опубликован раньше отсечки ``since`` (``False`` — не раньше)."""
        if self._since is None:
            return False
        payload = issue.payload if isinstance(issue.payload, dict) else {}
        raw = payload.get("telegram_post_date")
        if not isinstance(raw, str) or not raw.strip():
            return False
        try:
            moment = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError:
            return False
        return moment.date() < self._since


__all__ = [
    "DOCUMENT_HOST",
    "DOCUMENT_SUFFIXES",
    "MAX_ARCHIVE_BYTES",
    "MAX_CONCURRENT_DOWNLOADS",
    "MAX_PAGES",
    "SINCE_MAX_PAGES",
    "TELEGRAM_CHANNEL",
    "TELEGRAM_PAGE_PAUSE_SECONDS",
    "TELEGRAM_POST_URL",
    "TELEGRAM_WEB_URL",
    "AtokenConnector",
    "AtokenDocument",
    "AtokenDocumentError",
    "TelegramPage",
    "document_code",
    "external_id_from_url",
    "parse_telegram_page",
    "post_id_from_data_post",
    "telegram_page_url",
]
