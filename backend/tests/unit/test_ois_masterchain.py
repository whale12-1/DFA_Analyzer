"""Тесты коннектора ОИС «Мастерчейн» (этап 7.3).

Фикстуры повторяют реальную разметку ``masterchain.ru/disclosure/resheniya-o-vypuske/``:
карточка ``a.doc_card`` с PDF решения, рядом подпись ``.sig``, пагинация
``?PAGEN_1=2``.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import cast

from ingestion.http import MarketHttpClient
from ingestion.ois.masterchain import (
    MASTERCHAIN_BASE_URL,
    MASTERCHAIN_DISCLOSURE_URL,
    MasterchainConnector,
    issue_code,
    pagination_pages,
    parse_documents,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _page(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parse_documents_skips_signatures_and_extracts_dates() -> None:
    documents = parse_documents(_page("masterchain_disclosure_page1.html"))

    assert len(documents) == 2
    first = documents[0]
    assert first.title == "Решение о выпуске ЦФА от 24.12.2024 ПАО Банк ВТБ"
    assert first.decision_date == date(2024, 12, 24)
    assert first.published_date == date(2024, 12, 25)
    assert first.issuer_name == "ПАО Банк ВТБ"
    assert first.url.startswith(f"{MASTERCHAIN_BASE_URL}/upload/iblock/")
    assert first.url.endswith(".pdf")
    assert first.code.startswith("MCH-24122024-")
    assert all(not doc.url.endswith(".sig") for doc in documents)
    assert documents[1].issuer_name == 'АО "Экспобанк"'


def test_issue_code_is_stable_and_depends_on_url() -> None:
    url = f"{MASTERCHAIN_BASE_URL}/upload/iblock/817/a.pdf"
    first = issue_code(url, date(2024, 12, 24))
    second = issue_code(url, date(2024, 12, 24))
    other = issue_code(f"{MASTERCHAIN_BASE_URL}/upload/iblock/817/b.pdf", date(2024, 12, 24))

    assert first == second
    assert first.startswith("MCH-24122024-")
    assert first != other
    assert issue_code(url, None).startswith("MCH-")


def test_pagination_pages() -> None:
    assert pagination_pages(_page("masterchain_disclosure_page1.html")) == 2
    assert pagination_pages(_page("masterchain_disclosure_page2.html")) == 1
    assert pagination_pages("<html></html>") == 1


class _FakeClient:
    """Заглушка HTTP-клиента: отдаёт две страницы раскрытия."""

    def __init__(self, pages: dict[str, str]) -> None:
        self._pages = pages
        self.calls: list[tuple[str, dict[str, str] | None]] = []

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        _ = headers
        assert url == MASTERCHAIN_DISCLOSURE_URL
        self.calls.append((url, params))
        page = (params or {}).get("PAGEN_1", "1")
        return self._pages[page]


async def test_fetch_catalog_reads_all_pages_and_limits() -> None:
    fake = _FakeClient(
        {
            "1": _page("masterchain_disclosure_page1.html"),
            "2": _page("masterchain_disclosure_page2.html"),
        }
    )
    connector = MasterchainConnector(
        client=cast(MarketHttpClient, fake),
        request_pause_seconds=0,
    )

    catalog = await connector.fetch_catalog(limit=2)

    assert len(catalog.issues) == 2
    assert catalog.payload["issues_total"] == 3
    assert catalog.payload["pages"] == 2
    assert len(fake.calls) == 2
    assert fake.calls[1][1] == {"PAGEN_1": "2"}
    assert catalog.raw_bytes is not None
    assert b"masterchain page 2" in catalog.raw_bytes
    assert catalog.raw_content_type == "text/html"

    first = catalog.issues[0]
    assert first.ois_name == "Мастерчейн"
    assert first.external_id.startswith("MCH-24122024-")
    assert first.placement_date == date(2024, 12, 24)
    assert first.issuer_name == "ПАО Банк ВТБ"
    assert first.pdf_url is not None and first.pdf_url.endswith(".pdf")
    # Номинал/ставка/ИНН в HTML не публикуются — не выдумываются.
    assert first.nominal is None
    assert first.coupon_rate is None
    assert first.issuer_inn is None


async def test_fetch_catalog_zero_limit_returns_all_issues() -> None:
    fake = _FakeClient(
        {
            "1": _page("masterchain_disclosure_page1.html"),
            "2": _page("masterchain_disclosure_page2.html"),
        }
    )
    connector = MasterchainConnector(
        client=cast(MarketHttpClient, fake),
        request_pause_seconds=0,
    )

    catalog = await connector.fetch_catalog(limit=0)

    assert len(catalog.issues) == 3
    assert [issue.placement_date for issue in catalog.issues] == [
        date(2024, 12, 24),
        date(2024, 11, 28),
        date(2024, 10, 14),
    ]


def test_parse_documents_handles_page_without_cards() -> None:
    assert parse_documents("<html><body>нет карточек</body></html>") == ()
    assert parse_documents("<<<not html") == ()
