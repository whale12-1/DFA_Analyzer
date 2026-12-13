"""Тесты коннектора ОИС «А-Токен» (этап 4Б).

Фикстура `atoken_telegram_page.html` — обезличенная страница публичной ленты
`t.me/s/cfa_rf`: два поста-дайджеста с блоком «А-Токен», карточками выпусков,
стандартными именами `reshenie_<КОД>_<дата>.zip`, дубликатом ссылки, прямым PDF
без кода в имени, `.sig` и служебным `.docx`. Проверяются discovery, пагинация
`?before=`, дедупликация, генерация `external_id`, распаковка ZIP с подписями и
пропуск битых/недоступных документов без падения прогона.
"""

from __future__ import annotations

import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage, LocalFileStorage
from ingestion.archive import signature_entries
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.ois.atoken import (
    TELEGRAM_WEB_URL,
    AtokenConnector,
    document_code,
    external_id_from_url,
    parse_telegram_page,
    post_id_from_data_post,
    telegram_page_url,
)
from ingestion.ois.base import RawOisIssue

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF_BYTES = (FIXTURES / "minimal.pdf").read_bytes()
ALFF_URL = (
    "https://alfabank.servicecdn.ru/site-upload/0c/11/7579/"
    "reshenie_ALFF-1-DTPB-122026-00014_30112026.zip"
)
ALRO_URL = (
    "https://alfabank.servicecdn.ru/site-upload/48/92/7579/"
    "reshenie_ALRO-1-DTPB-052027-00002_30112026.zip"
)
EKS_URL = (
    "https://alfabank.servicecdn.ru/site-upload/65/08/7579/"
    "reshenie_EKS-1-DTPB-122026-00005_2112026.zip"
)
UNUSUAL_PDF_URL = (
    "https://alfabank.servicecdn.ru/site-upload/cc/dd/7579/Решение%20о%20выпуске%20№%2042.pdf"
)


def _page() -> str:
    return (FIXTURES / "atoken_telegram_page.html").read_text(encoding="utf-8")


def _zip(entries: dict[str, bytes]) -> bytes:
    """Собрать zip-архив в памяти (порядок записей сохраняется)."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _decision_zip(*, with_pdf: bool = True) -> bytes:
    entries: dict[str, bytes] = {"Подпись условий первичного размещения - АФ 22.sig": b"sig"}
    entries["Подпись поручителя АО ГК ОСНОВА.sgn"] = b"sgn"
    if with_pdf:
        entries["Решение о выпуске ЦФА №ALFF-1-DTPB-122026-00014.pdf"] = PDF_BYTES
    return _zip(entries)


class StubClient:
    """HTTP-клиент без сети: страницы ленты и файлы документов по адресам."""

    def __init__(
        self,
        *,
        pages: dict[int | None, str],
        files: dict[str, bytes] | None = None,
    ) -> None:
        self._pages = pages
        self._files = dict(files or {})
        self.text_calls: list[str] = []
        self.byte_calls: list[str] = []

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        self.text_calls.append(url)
        marker = "before="
        before = int(url.split(marker, 1)[1]) if marker in url else None
        if before not in self._pages:
            raise AssertionError(f"неожиданная страница ленты: {url}")
        return self._pages[before]

    async def get_bytes(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> bytes:
        self.byte_calls.append(url)
        if url not in self._files:
            raise MarketHttpError(f"GET {url} -> HTTP 404")
        return self._files[url]


def _connector(client: StubClient, **kwargs: Any) -> AtokenConnector:
    return AtokenConnector(
        client=cast(MarketHttpClient, client),
        request_pause_seconds=0.0,
        telegram_page_pause_seconds=0.0,
        **kwargs,
    )


def _issue(url: str = ALFF_URL, external_id: str = "ALFF-1-DTPB-122026-00014") -> RawOisIssue:
    return RawOisIssue(
        ois_name="А-Токен (Альфа-Банк)",
        external_id=external_id,
        title="Тестовый выпуск",
        pdf_url=url,
    )


class EmptySession:
    """Сессия без БД: сохранённого PDF нет, добавленные строки собираются в список."""

    def __init__(self) -> None:
        self.added: list[Any] = []

    async def scalar(self, *args: object, **kwargs: object) -> None:
        return None

    def add(self, instance: Any) -> None:
        self.added.append(instance)

    async def flush(self) -> None:
        return None


def test_external_id_comes_from_standard_file_name() -> None:
    assert external_id_from_url(ALFF_URL) == "ALFF-1-DTPB-122026-00014"
    assert external_id_from_url(ALRO_URL) == "ALRO-1-DTPB-052027-00002"
    assert document_code("reshenie_TERL-1-DTPU-092027-00012_26112026.zip") == (
        "TERL-1-DTPU-092027-00012"
    )
    assert document_code("/docs/Решение о выпуске.pdf") is None


def test_external_id_for_unusual_name_is_stable_and_hashed() -> None:
    first = external_id_from_url(UNUSUAL_PDF_URL)
    second = external_id_from_url(UNUSUAL_PDF_URL)
    other = external_id_from_url(UNUSUAL_PDF_URL.replace("42", "43"))

    assert first == second
    assert first != other
    assert len(first) <= 128
    assert first.startswith("ATOKEN-")


def test_post_id_and_page_url() -> None:
    assert post_id_from_data_post("CFA_RF/2095") == 2095
    assert post_id_from_data_post("cfa_rf/1") == 1
    assert post_id_from_data_post(None) is None
    assert post_id_from_data_post("без номера") is None
    assert telegram_page_url(None) == TELEGRAM_WEB_URL
    assert telegram_page_url(2088) == f"{TELEGRAM_WEB_URL}?before=2088"


def test_parse_telegram_page_discovers_and_deduplicates_documents() -> None:
    page = parse_telegram_page(_page())

    assert page.post_ids == (2102, 2095)
    assert page.min_post_id == 2095
    assert [document.external_id for document in page.documents] == [
        "ALFF-1-DTPB-122026-00014",
        "ALRO-1-DTPB-052027-00002",
        external_id_from_url(UNUSUAL_PDF_URL),
        "ALFF-1-DTPB-122026-00010",
    ]
    first, second, third, _ = page.documents
    assert first.kind == "zip"
    assert first.issuer_name == 'ООО "АЛЬФА-ФАКТОРИНГ"'
    assert first.post_url == "https://t.me/cfa_rf/2102"
    assert first.post_date is not None and first.post_date.isoformat() == (
        "2026-12-07T07:32:24+00:00"
    )
    assert "Hardcap: 38 000 000" in first.post_excerpt
    assert second.issuer_name == "ПАО Акционерная компания «АЛРОСА»"
    assert third.kind == "pdf"
    # Ссылки `.sig`, `.docx` и чужого домена в документы не попадают.
    assert all(
        "sig" not in document.url and "docx" not in document.url for document in page.documents
    )
    assert all("example.com" not in document.url for document in page.documents)


async def test_fetch_catalog_stops_early_when_limit_reached() -> None:
    client = StubClient(pages={None: _page()})
    connector = _connector(client, max_pages=8)

    catalog = await connector.fetch_catalog(limit=2)

    assert [issue.external_id for issue in catalog.issues] == [
        "ALFF-1-DTPB-122026-00014",
        "ALRO-1-DTPB-052027-00002",
    ]
    assert client.text_calls == [TELEGRAM_WEB_URL]
    assert catalog.source_url == TELEGRAM_WEB_URL
    assert catalog.payload["posts_total"] == 2
    assert catalog.payload["documents_total"] == 4
    first = catalog.issues[0]
    assert first.source_url == "https://t.me/cfa_rf/2102"
    assert first.payload["telegram_post_url"] == "https://t.me/cfa_rf/2102"
    assert first.payload["telegram_post_date"] == "2026-12-07T07:32:24+00:00"
    assert first.payload["document_url"] == ALFF_URL
    assert first.payload["document_kind"] == "zip"
    assert first.issuer_name == 'ООО "АЛЬФА-ФАКТОРИНГ"'
    # Числа из текста ленты в поля выпуска не переносятся.
    assert first.nominal is None
    assert first.coupon_type is None
    assert first.maturity_date is None


async def test_fetch_catalog_paginates_to_older_posts() -> None:
    older = f"""
    <div class="tgme_widget_message" data-post="CFA_RF/2067">
      <div class="tgme_widget_message_text">
        <b>А-Токен</b> — 1 выпуск<br/><blockquote>
        АО "Группа компаний «ЕКС"<br/>Размещение: 03.11.2026–09.11.2026<br/>
        Hardcap: 500 000 000 ₽<br/>Ставка 15%, погашение 09.06.2027<br/>
        <a href="{EKS_URL}">Решение о выпуске</a>
        </blockquote>
      </div>
      <time datetime="2026-11-08T18:56:24+00:00"></time>
    </div>
    """
    client = StubClient(pages={None: _page(), 2095: older})
    connector = _connector(client, max_pages=2)

    catalog = await connector.fetch_catalog(limit=0)

    assert client.text_calls == [TELEGRAM_WEB_URL, f"{TELEGRAM_WEB_URL}?before=2095"]
    assert [issue.external_id for issue in catalog.issues] == [
        "ALFF-1-DTPB-122026-00014",
        "ALRO-1-DTPB-052027-00002",
        external_id_from_url(UNUSUAL_PDF_URL),
        "ALFF-1-DTPB-122026-00010",
        "EKS-1-DTPB-122026-00005",
    ]
    assert catalog.payload["posts_total"] == 3
    assert catalog.payload["pages_fetched"] == 2


def test_signature_entries_lists_sig_and_sgn_sizes() -> None:
    entries = signature_entries(_decision_zip())

    names = [name for name, _ in entries]
    sizes = dict(entries)
    assert any(name.endswith(".sig") for name in names)
    assert any(name.endswith(".sgn") for name in names)
    assert sizes["Подпись условий первичного размещения - АФ 22.sig"] == len(b"sig")
    assert signature_entries(b"not a zip") == ()


async def test_fetch_document_unpacks_pdf_and_records_signatures(tmp_path: Path) -> None:
    client = StubClient(pages={}, files={ALFF_URL: _decision_zip()})
    connector = _connector(client)
    storage: FileStorage = LocalFileStorage(tmp_path)
    session = EmptySession()

    result = await connector.fetch_document(
        cast(AsyncSession, session),
        storage,
        issue=_issue(),
    )

    assert result is not None
    assert result.reused is False
    assert client.byte_calls == [ALFF_URL]
    document = session.added[-1]
    payload = document.raw_payload
    assert document.source == "ois_atoken"
    assert document.external_id == "ALFF-1-DTPB-122026-00014"
    assert payload["unpacked_from_zip"] is True
    assert payload["signature_present"] is True
    assert payload["signature_size_bytes"] == len(b"sig")
    assert payload["signature_file_name"].endswith(".sig")
    assert len(payload["signature_files"]) == 2
    assert payload["archive_url"] == ALFF_URL
    assert payload["archive_size_bytes"] > 0
    assert payload["file_name"].endswith(".pdf")
    stored = await storage.read(document.storage_path)

    assert stored == PDF_BYTES


async def test_fetch_document_supports_direct_pdf(tmp_path: Path) -> None:
    client = StubClient(pages={}, files={UNUSUAL_PDF_URL: PDF_BYTES})
    connector = _connector(client)
    storage: FileStorage = LocalFileStorage(tmp_path)
    session = EmptySession()

    result = await connector.fetch_document(
        cast(AsyncSession, session),
        storage,
        issue=_issue(UNUSUAL_PDF_URL, external_id="ATOKEN-TEST"),
    )

    assert result is not None
    assert session.added[-1].raw_payload.get("unpacked_from_zip") is None


@pytest.mark.parametrize(
    "payload",
    [
        b"not a zip at all",  # битый архив
        _decision_zip(with_pdf=False),  # архив без PDF
        b"<!DOCTYPE html><html>404</html>",  # HTML-страница ошибки
    ],
)
async def test_fetch_document_skips_broken_or_empty_archives(
    tmp_path: Path, payload: bytes
) -> None:
    client = StubClient(pages={}, files={ALFF_URL: payload})
    connector = _connector(client)

    result = await connector.fetch_document(
        cast(AsyncSession, EmptySession()),
        LocalFileStorage(tmp_path),
        issue=_issue(),
    )

    assert result is None


async def test_fetch_document_skips_http_404(tmp_path: Path) -> None:
    client = StubClient(pages={}, files={})
    connector = _connector(client)

    result = await connector.fetch_document(
        cast(AsyncSession, EmptySession()),
        LocalFileStorage(tmp_path),
        issue=_issue(),
    )

    assert result is None
    assert client.byte_calls == [ALFF_URL]


async def test_fetch_document_skips_issue_without_url(tmp_path: Path) -> None:
    client = StubClient(pages={})
    connector = _connector(client)

    result = await connector.fetch_document(
        cast(AsyncSession, EmptySession()),
        LocalFileStorage(tmp_path),
        issue=RawOisIssue(ois_name="А-Токен (Альфа-Банк)", external_id="X", title="X"),
    )

    assert result is None
    assert client.byte_calls == []


# ---------------------------------------------------------------------------
# Отсечка `--since` (этап 4В)
# ---------------------------------------------------------------------------
def _dated_issue(post_date: str) -> RawOisIssue:
    """Документ в ленте с известной датой поста (для проверки отсечки)."""
    return RawOisIssue(
        ois_name="А-Токен (Альфа-Банк)",
        external_id="ALFF-1-DTPB-122026-00014",
        title="Старый выпуск",
        pdf_url=ALFF_URL,
        payload={"telegram_post_date": post_date},
    )


class _ExistingSession:
    """Сессия без БД: у выпуска уже есть сохранённый PDF."""

    def __init__(self, document: Any) -> None:
        self._document = document

    async def scalar(self, *args: object, **kwargs: object) -> Any:
        return self._document


class _ExistingStorage:
    """Хранилище без файлов: «файл уже сохранён»."""

    async def exists(self, path: str) -> bool:
        return True


class _StoredDoc:
    """Минимальный RawDocument для проверки переиспользования."""

    def __init__(self) -> None:
        self.id = 7
        self.sha256 = "abcdef1234567890"
        self.storage_path = "raw/ois_atoken/ab/abcdef1234567890.pdf"


async def test_fetch_catalog_since_pages_deeper_and_stops_by_date() -> None:
    older = f"""
    <div class="tgme_widget_message" data-post="CFA_RF/2067">
      <div class="tgme_widget_message_text">
        <b>А-Токен</b> — 1 выпуск<br/><blockquote>
        АО "Группа компаний «ЕКС"<br/>Размещение: 03.11.2026–09.11.2026<br/>
        Hardcap: 500 000 000 ₽<br/>Ставка 15%, погашение 09.06.2027<br/>
        <a href="{EKS_URL}">Решение о выпуске</a>
        </blockquote>
      </div>
      <time datetime="2026-11-08T18:56:24+00:00"></time>
    </div>
    """
    client = StubClient(pages={None: _page(), 2095: older})
    # max_pages=1 без отсечки остановил бы обход на первой странице; `since`
    # разрешает листать глубже, а дата поста 2026-11-08 (< 2026-11-15) — стоп.
    connector = _connector(client, max_pages=1, since=date(2026, 11, 15))

    catalog = await connector.fetch_catalog(limit=0)

    assert client.text_calls == [TELEGRAM_WEB_URL, f"{TELEGRAM_WEB_URL}?before=2095"]
    assert catalog.payload["pages_fetched"] == 2
    assert "EKS-1-DTPB-122026-00005" in [issue.external_id for issue in catalog.issues]


async def test_fetch_document_skips_old_zip_with_since(tmp_path: Path) -> None:
    client = StubClient(pages={}, files={ALFF_URL: _decision_zip()})
    connector = _connector(client, since=date(2026, 6, 1))

    result = await connector.fetch_document(
        cast(AsyncSession, EmptySession()),
        LocalFileStorage(tmp_path),
        issue=_dated_issue("2026-01-05T00:00:00+00:00"),
    )

    # Архив старше отсечки не скачивается (8–33 МБ экономии), сохранённого нет.
    assert result is None
    assert client.byte_calls == []


async def test_fetch_document_downloads_recent_zip_with_since(tmp_path: Path) -> None:
    client = StubClient(pages={}, files={ALFF_URL: _decision_zip()})
    connector = _connector(client, since=date(2026, 6, 1))

    result = await connector.fetch_document(
        cast(AsyncSession, EmptySession()),
        LocalFileStorage(tmp_path),
        issue=_dated_issue("2026-12-07T07:32:24+00:00"),
    )

    assert result is not None
    assert client.byte_calls == [ALFF_URL]


async def test_fetch_document_reuses_stored_old_zip_with_since() -> None:
    client = StubClient(pages={}, files={ALFF_URL: _decision_zip()})
    connector = _connector(client, since=date(2026, 6, 1))

    result = await connector.fetch_document(
        cast(AsyncSession, _ExistingSession(_StoredDoc())),
        cast(FileStorage, _ExistingStorage()),
        issue=_dated_issue("2026-01-05T00:00:00+00:00"),
    )

    # Старый документ уже в FileStorage — переиспользуется без перекачки.
    assert result is not None
    assert result.reused is True
    assert client.byte_calls == []
