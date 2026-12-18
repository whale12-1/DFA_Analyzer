"""Юнит-тесты строгой дедупликации CFARF-*, RAR5 guard и HTML5-флипбуков (Блок 1)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest

from api.schemas.market import MarketMetaResponse
from extraction.service import read_document
from ingestion.aggregators.cfarf import CfarfRecord, ExistingIssue, reconcile_records
from ingestion.aggregators.cfarf_dedup import DedupCandidate, find_strict_duplicates
from ingestion.aggregators.cfarf_documents import TEXT_CONTENT_TYPE, CfarfDocumentFetcher
from ingestion.aggregators.cfarf_links import SkipReason, extract_flipbook_text
from ingestion.archive import (
    RAR4_SIGNATURE,
    RAR5_SIGNATURE,
    ArchiveError,
    EmptyArchiveError,
    extract_pdf_from_rar,
    is_rar_payload,
)
from ingestion.http import HttpSettings, MarketHttpClient


def _cand(
    issue_id: int,
    ois_name: str,
    external_id: str,
    *,
    issuer_inn: str | None = None,
    issuer_name: str | None = 'ПАО "Совкомбанк"',
    placement_date: date | None = date(2025, 3, 11),
    maturity_date: date | None = None,
    coupon_rate: Decimal | None = None,
    floater_spread: Decimal | None = None,
    has_document: bool = False,
) -> DedupCandidate:
    return DedupCandidate(
        issue_id=issue_id,
        ois_name=ois_name,
        external_id=external_id,
        issuer_inn=issuer_inn,
        issuer_name=issuer_name,
        placement_date=placement_date,
        maturity_date=maturity_date,
        coupon_rate=coupon_rate,
        floater_spread=floater_spread,
        has_document=has_document,
    )


def test_find_strict_duplicates_prefers_official_and_blocks_serial_collisions() -> None:
    issues = [
        # Официальный выпуск СПБ Биржи с известной ставкой и погашением.
        _cand(
            1,
            "СПБ Биржа",
            "SPD100000050",
            issuer_name="ПАО «Совкомбанк»",
            placement_date=date(2025, 3, 11),
            maturity_date=date(2025, 6, 11),
            coupon_rate=Decimal("21.30"),
            has_document=True,
        ),
        # Другой серийный транш той же даты, но с другой ставкой 21.50%.
        _cand(
            2,
            "СПБ Биржа",
            "SPD100000052",
            issuer_name="ПАО «Совкомбанк»",
            placement_date=date(2025, 3, 11),
            maturity_date=date(2025, 6, 11),
            coupon_rate=Decimal("21.50"),
            has_document=True,
        ),
        # Строгий дубль к SPD100000050 (совпадает ставка 21.30% и окно 5 дн.).
        _cand(
            10,
            "СПБ Биржа",
            "CFARF-1094",
            issuer_name='ПАО "Совкомбанк"№40',
            placement_date=date(2025, 3, 6),
            maturity_date=None,
            coupon_rate=Decimal("21.30"),
            has_document=False,
        ),
        # Уникальный транш со ставкой 21.80% — НЕ должен склеиться!
        _cand(
            11,
            "СПБ Биржа",
            "CFARF-1099",
            issuer_name='ПАО "Совкомбанк"№45',
            placement_date=date(2025, 3, 11),
            maturity_date=None,
            coupon_rate=Decimal("21.80"),
            has_document=False,
        ),
        # Два CFARF с одинаковой датой и ставкой: один с PDF, второй без.
        _cand(
            20,
            "ЦФА Хаб",
            "CFARF-3627",
            issuer_name='ООО "МТС ФИНТЕХ"',
            placement_date=date(2026, 1, 28),
            maturity_date=date(2026, 4, 28),
            coupon_rate=Decimal("18.00"),
            has_document=True,
        ),
        _cand(
            21,
            "ЦФА Хаб",
            "CFARF-1676",
            issuer_name='ООО "МТС ФИНТЕХ"',
            placement_date=date(2026, 1, 28),
            maturity_date=None,
            coupon_rate=Decimal("18.00"),
            has_document=False,
        ),
    ]

    matches = find_strict_duplicates(issues)
    by_dup = {m.duplicate_external_id: m for m in matches}

    assert set(by_dup) == {"CFARF-1094", "CFARF-1676"}
    assert by_dup["CFARF-1094"].canonical_external_id == "SPD100000050"
    assert by_dup["CFARF-1094"].rule == "C_issuer_pdate7_rate"
    assert by_dup["CFARF-1676"].canonical_external_id == "CFARF-3627"


def test_find_strict_duplicates_handles_alphanumeric_serial_and_ambiguous_targets() -> None:
    issues = [
        _cand(
            1,
            "Сбер (Цифровые активы)",
            "CFARF-4589",
            issuer_name='ООО "СПЕЦИАЛИЗИРОВАННЫЙ ЗАСТРОЙЩИК "ЭВОЛЮЦИЯ"',
            placement_date=date(2026, 4, 10),
            maturity_date=date(2027, 1, 28),
            coupon_rate=Decimal("19.00"),
            has_document=True,
        ),
        _cand(
            2,
            "Сбер (Цифровые активы)",
            "CFARF-1900",
            issuer_name='ООО "СЗ "Эволюция" №82D2FE4E',
            placement_date=date(2026, 4, 10),
            maturity_date=date(2027, 1, 28),
            coupon_rate=Decimal("19.00"),
            has_document=False,
        ),
        # Два неотличимых официальных транша ОЗОН Капитал с одинаковой датой и ставкой:
        # неоднозначность → дубль не удаляется.
        _cand(
            3,
            "ЦФА Хаб",
            "OZON-A",
            issuer_name='ООО "ОЗОН Капитал"',
            placement_date=date(2025, 6, 13),
            coupon_rate=Decimal("21.50"),
            has_document=True,
        ),
        _cand(
            4,
            "ЦФА Хаб",
            "OZON-B",
            issuer_name='ООО "ОЗОН Капитал"',
            placement_date=date(2025, 6, 13),
            coupon_rate=Decimal("21.50"),
            has_document=True,
        ),
        _cand(
            5,
            "ЦФА Хаб",
            "CFARF-833",
            issuer_name='ООО "ОЗОН Капитал" №19',
            placement_date=date(2025, 6, 10),
            coupon_rate=Decimal("21.50"),
            has_document=False,
        ),
    ]

    matches = find_strict_duplicates(issues)
    assert len(matches) == 1
    assert matches[0].duplicate_external_id == "CFARF-1900"
    assert matches[0].canonical_external_id == "CFARF-4589"
    assert matches[0].rule == "A_issuer_pdate5_mdate_rate"


def test_reconcile_records_matches_deleted_duplicate_via_rate_window() -> None:
    record = CfarfRecord(
        ordinal="1094",
        platform="СПБ Биржа",
        record_date=date(2025, 3, 5),
        issuer='ПАО "Совкомбанк"№40',
        softcap=None,
        hardcap=None,
        rate_text="21,3%",
        rate=Decimal("21.30"),
        floater_spread=None,
        placement_start=date(2025, 3, 5),
        placement_end=None,
        maturity=None,
        cfa_type=None,
        conditions=None,
        decision_url=None,
        state=None,
    )
    official = ExistingIssue(
        issue_id=1,
        ois_name="СПБ Биржа",
        external_id="SPD100000050",
        issuer_name="ПАО «Совкомбанк»",
        placement_date=date(2025, 3, 11),
        maturity_date=date(2025, 6, 11),
        coupon_rate=Decimal("21.30"),
    )
    # 6 дней разницы (больше DATE_MATCH_WINDOW_DAYS=5), но ставка совпадает → matched!
    report = reconcile_records([record], [official])
    assert report.matched_total == 1
    assert report.missing_total == 0


def test_rar_helpers_detect_and_guard_inputs() -> None:
    assert is_rar_payload(RAR5_SIGNATURE + b"\x00\x01") is True
    assert is_rar_payload(RAR4_SIGNATURE + b"\x00\x01") is True
    assert is_rar_payload(b"%PDF-1.7") is False
    with pytest.raises(EmptyArchiveError):
        extract_pdf_from_rar(b"")
    with pytest.raises(ArchiveError):
        extract_pdf_from_rar(b"not-a-rar")


def test_extract_flipbook_text_and_read_plain_document() -> None:
    body_text = "Решение о выпуске ЦФА №82D2FE4E. " + ("Условия выпуска и ставка 19%. " * 15)
    html = (
        '<html><body><div id="text-container">'
        f"<h1>Заголовок</h1><p>{body_text}</p></div></body></html>"
    )
    extracted = extract_flipbook_text(html)
    assert extracted is not None
    assert "82D2FE4E" in extracted
    assert len(extracted) >= 200

    doc = read_document(extracted.encode("utf-8"), content_type=TEXT_CONTENT_TYPE)
    assert doc is not None
    assert "82D2FE4E" in doc.pages[0].text
    assert doc.metadata["source_format"] == "flipbook_text"

    assert extract_flipbook_text("<html><body>нет контейнера</body></html>") is None
    assert extract_flipbook_text('<div id="text-container">коротко</div>') is None


async def test_fetcher_handles_flipbook_403_and_empty_200() -> None:
    body_text = "Решение о выпуске ЦФА. " + ("Ставка 19% годовых. Номинал 1000 руб. " * 12)
    flip_html = f'<html><body><div id="text-container"><p>{body_text}</p></div></body></html>'

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/reshenie/ok/" in url:
            return httpx.Response(200, text=flip_html, headers={"content-type": "text/html"})
        if "/reshenie/empty/" in url:
            return httpx.Response(200, text="<html><body>empty</body></html>")
        if "forbidden.example" in url:
            return httpx.Response(403, text="<html>Forbidden</html>")
        if "empty.example" in url:
            return httpx.Response(200, content=b"")
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    async with MarketHttpClient(HttpSettings(max_retries=1), transport=transport) as client:
        fetcher = CfarfDocumentFetcher(client)

        ok = await fetcher.fetch("https://xn--80a3bf.xn--p1ai/reshenie/ok/")
        assert ok.document is not None
        assert ok.document.suffix == "txt"
        assert ok.document.content_type == TEXT_CONTENT_TYPE

        empty_fb = await fetcher.fetch("https://xn--80a3bf.xn--p1ai/reshenie/empty/")
        assert empty_fb.document is None
        assert empty_fb.skip_reason is SkipReason.CFARF_FLIPBOOK

        forbidden = await fetcher.fetch("https://forbidden.example/file.zip")
        assert forbidden.document is None
        assert forbidden.skip_reason is SkipReason.HTTP_FORBIDDEN

        empty_bin = await fetcher.fetch("https://empty.example/dead.zip")
        assert empty_bin.document is None
        assert empty_bin.skip_reason is SkipReason.EMPTY_ARCHIVE


def test_market_meta_response_exposes_granular_counts() -> None:
    from datetime import UTC, datetime

    resp = MarketMetaResponse(
        needs_extraction_count=1272,
        awaiting_document_count=50,
        parser_gap_count=318,
        non_debt_count=220,
        document_unavailable_count=684,
        generated_at=datetime.now(tz=UTC),
    )
    assert (
        resp.awaiting_document_count
        + resp.parser_gap_count
        + resp.non_debt_count
        + resp.document_unavailable_count
        == resp.needs_extraction_count
    )
