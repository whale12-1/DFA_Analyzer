"""Юнит-тесты резолверов, классификатора URL, DOCX/ZIP и добора `цфа.рф` (Фаза 1).

Все сетевые вызовы строго замоканы (``httpx.MockTransport`` / фейковый клиент),
реальных запросов в сеть нет.
"""

from __future__ import annotations

import json
import zipfile
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from ingestion.aggregators.cfarf import CfarfRecord, cfarf_external_id
from ingestion.aggregators.cfarf_documents import (
    CfarfDocumentFetcher,
    parse_binary_document,
    rewrite_alfabank_mirror,
)
from ingestion.aggregators.cfarf_links import (
    DecisionUrlKind,
    SkipReason,
    classify_decision_url,
    extract_tokeon_html_pdf_url,
    sber_contract_id,
    skip_reason_for,
    tokeon_ticker,
    tokeon_ticker_index,
)
from ingestion.http import HttpSettings, MarketHttpClient
from ingestion.raw import DOCX_CONTENT_TYPE, PDF_CONTENT_TYPE
from scripts.sync_cfarf import CfarfSyncReport, select_document_targets

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF_BYTES = (FIXTURES / "minimal.pdf").read_bytes()


def _make_docx(text: str = "Решение о выпуске ЦФА") -> bytes:
    """Собрать минимальный валидный DOCX (zip с ``word/document.xml``) в памяти."""
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    ).encode()
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


def _make_zip(entries: dict[str, bytes]) -> bytes:
    """Собрать zip-архив в памяти."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _sber_multipart(pdf_data: bytes, *, boundary: str = "----SberBoundary") -> tuple[str, bytes]:
    """Сформировать ``multipart/form-data`` в формате decision-эндпоинта Сбера."""
    body = (
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="smartContractDecisionpdf"; '
            'filename="decision.pdf"\r\n'
            "Content-Type: application/pdf\r\n\r\n"
        ).encode()
        + pdf_data
        + (
            f"\r\n--{boundary}\r\n"
            'Content-Disposition: form-data; name="smartContractDecisionsig"; '
            'filename="decision.sig"\r\n'
            "Content-Type: application/octet-stream\r\n\r\nSIG"
            f"\r\n--{boundary}--\r\n"
        ).encode()
    )
    return f"multipart/form-data; boundary={boundary}", body


def _record(
    ordinal: str,
    platform: str = "ЦФА ХАБ",
    *,
    record_date: date | None = date(2026, 12, 15),
    decision_url: str | None = "https://img.cfahub.ru/files/1/dec.pdf",
) -> CfarfRecord:
    return CfarfRecord(
        ordinal=ordinal,
        platform=platform,
        record_date=record_date,
        issuer="ООО «Тест»",
        softcap=None,
        hardcap=None,
        rate_text="18%",
        rate=None,
        floater_spread=None,
        placement_start=record_date,
        placement_end=None,
        maturity=date(2027, 12, 15),
        cfa_type=None,
        conditions=None,
        decision_url=decision_url,
        state=None,
    )


@pytest.mark.parametrize(
    ("url", "expected_kind", "expected_skip"),
    [
        (None, DecisionUrlKind.EMPTY_URL, SkipReason.EMPTY_URL),
        ("   ", DecisionUrlKind.EMPTY_URL, SkipReason.EMPTY_URL),
        ("17,25%", DecisionUrlKind.EMPTY_URL, SkipReason.EMPTY_URL),
        (
            "https://gw.atomyze.ru/bff-platform/v1/files/64740b8b-4a4d-4a9a-adbb-2400ef48c6eb/stream?h=abc",
            DecisionUrlKind.EXPIRED_ATOMYZE_STREAM,
            SkipReason.EXPIRED_ATOMYZE_STREAM,
        ),
        (
            "https://цфа.рф/reshenie/12022026/Reshenie-o-vypuske-TsFA-1/",
            DecisionUrlKind.CFARF_FLIPBOOK,
            None,
        ),
        (
            "https://xn--80a3bf.xn--p1ai/reshenie/26032026/Reshenie-244/",
            DecisionUrlKind.CFARF_FLIPBOOK,
            None,
        ),
        (
            "https://www.vtbcapital.ru/upload/reshenie.rar",
            DecisionUrlKind.DIRECT,
            None,
        ),
        (
            "https://example.org/files/decision.doc",
            DecisionUrlKind.UNSUPPORTED_EXTENSION,
            SkipReason.UNSUPPORTED_EXTENSION,
        ),
        (
            "https://example.org/files/decision.sig",
            DecisionUrlKind.UNSUPPORTED_EXTENSION,
            SkipReason.UNSUPPORTED_EXTENSION,
        ),
        (
            "https://dfa.sber.ru/dfa/view/AcGKZrz6VW8DhGxtYK8A7mAAwYktwimNGQvXRCjYFdCF",
            DecisionUrlKind.SBER_VIEWER,
            None,
        ),
        (
            "https://tokeon.ru/vypuski/PSB29",
            DecisionUrlKind.TOKEON_PAGE,
            None,
        ),
        (
            "https://tokeon.ru/vypuski/ПТ-6",
            DecisionUrlKind.TOKEON_PAGE,
            None,
        ),
        (
            "https://tokeon.ru/vypuski/dfa/LUDING-12",
            DecisionUrlKind.TOKEON_PAGE,
            None,
        ),
        (
            "https://userapi.tokeon.ru/files/shared/uuid-1/MslZlPuz.pdf",
            DecisionUrlKind.DIRECT,
            None,
        ),
        (
            "https://img.cfahub.ru/files/emission/99742/Decision.docx",
            DecisionUrlKind.DIRECT,
            None,
        ),
        (
            "https://alfabank.servicecdn.ru/site-upload/57/31/7579/reshenie.zip",
            DecisionUrlKind.DIRECT,
            None,
        ),
    ],
)
def test_classify_decision_url_covers_all_patterns(
    url: str | None,
    expected_kind: DecisionUrlKind,
    expected_skip: SkipReason | None,
) -> None:
    kind = classify_decision_url(url)
    assert kind is expected_kind
    assert skip_reason_for(kind) is expected_skip


def test_sber_and_tokeon_extractors() -> None:
    assert (
        sber_contract_id(
            "https://dfa.sber.ru/dfa/view/AcGKZrz6VW8DhGxtYK8A7mAAwYktwimNGQvXRCjYFdCF"
        )
        == "AcGKZrz6VW8DhGxtYK8A7mAAwYktwimNGQvXRCjYFdCF"
    )
    assert tokeon_ticker("https://tokeon.ru/vypuski/PSB29") == "PSB29"
    assert tokeon_ticker("https://tokeon.ru/vypuski/dfa/LUDING-12/") == "LUDING-12"
    assert tokeon_ticker("https://tokeon.ru/vypuski/%D0%9F%D0%A2-6") == "ПТ-6"

    index = tokeon_ticker_index(
        [
            {"ticker": "PSB29", "dfa_id": "id-1", "state": "redeemed"},
            {"ticker": "ПТ-6", "dfa_id": "id-2", "state": "issued"},
        ]
    )
    assert index["PSB29"] == "id-1"
    assert index["ПТ-6"] == "id-2"

    html = (
        '<a href="https://userapi.tokeon.ru/files/shared/id-1/rules.pdf">Правила</a>'
        r'{"url":"https:\/\/userapi.tokeon.ru\/files\/shared\/id-1\/decision.pdf"}'
    )
    assert (
        extract_tokeon_html_pdf_url(html)
        == "https://userapi.tokeon.ru/files/shared/id-1/decision.pdf"
    )


def test_parse_binary_document_handles_pdf_docx_zip_empty_and_html() -> None:
    docx_bytes = _make_docx()

    # Прямой DOCX
    direct_docx = parse_binary_document(
        docx_bytes, resolved_url="https://img.cfahub.ru/files/1/dec.docx"
    )
    assert direct_docx.document is not None
    assert direct_docx.document.content_type == DOCX_CONTENT_TYPE
    assert direct_docx.document.suffix == "docx"
    payload = direct_docx.document.build_raw_payload(
        source_url="https://img.cfahub.ru/files/1/dec.docx",
        platform="ЦФА ХАБ",
        ordinal="100",
    )
    assert payload["content_kind"] == "docx"
    assert payload["cfarf_ordinal"] == "100"

    # ZIP с PDF + подписью
    zip_pdf = _make_zip({"Решение.pdf": PDF_BYTES, "Решение.pdf.sig": b"SIG"})
    from_zip_pdf = parse_binary_document(zip_pdf, resolved_url="https://alfabank.st/a.zip")
    assert from_zip_pdf.document is not None
    assert from_zip_pdf.document.content_type == PDF_CONTENT_TYPE
    assert from_zip_pdf.document.extra_payload["unpacked_from_zip"] is True

    # ZIP с DOCX внутри (fallback при отсутствии PDF)
    zip_docx = _make_zip({"Решение.docx": docx_bytes, "подпись.p7s": b"SIG"})
    from_zip_docx = parse_binary_document(zip_docx, resolved_url="https://example.org/b.zip")
    assert from_zip_docx.document is not None
    assert from_zip_docx.document.content_type == DOCX_CONTENT_TYPE
    assert from_zip_docx.document.suffix == "docx"

    # Пустой / подписной архив НРД/МРЦ → EMPTY_ARCHIVE
    empty_zip = _make_zip({"подпись.sig": b"SIG", "empty.pdf": b""})
    from_empty = parse_binary_document(empty_zip, resolved_url="https://www.nsd.ru/dead.zip")
    assert from_empty.document is None
    assert from_empty.skip_reason is SkipReason.EMPTY_ARCHIVE
    assert from_empty.error is None

    # HTML-заглушка под видом PDF → HTML_RESPONSE
    html_resp = parse_binary_document(
        b"<!DOCTYPE html><html><body>Not found</body></html>",
        resolved_url="https://example.org/missing.pdf",
    )
    assert html_resp.skip_reason is SkipReason.HTML_RESPONSE
    assert html_resp.error is None


async def test_fetcher_early_skips_make_zero_http_requests() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(500)

    client = MarketHttpClient(
        HttpSettings(max_retries=1, backoff_seconds=0.0),
        transport=httpx.MockTransport(handler),
    )
    async with client:
        fetcher = CfarfDocumentFetcher(client, pause_seconds=0.0)
        for bad_url, expected in (
            (None, SkipReason.EMPTY_URL),
            (
                "https://gw.atomyze.ru/bff-platform/v1/files/abc/stream?h=1",
                SkipReason.EXPIRED_ATOMYZE_STREAM,
            ),
            ("https://example.org/upload/legacy.doc", SkipReason.UNSUPPORTED_EXTENSION),
            ("https://example.org/upload/sign.sig", SkipReason.UNSUPPORTED_EXTENSION),
        ):
            outcome = await fetcher.fetch(bad_url)
            assert outcome.http_attempted is False
            assert outcome.skip_reason is expected
            assert outcome.document is None
    assert calls == []


async def test_fetcher_sber_viewer_resolver_pdf_and_unavailable() -> None:
    content_type, multipart_body = _sber_multipart(PDF_BYTES)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v2/smart-contract/decision/public"
        contract_id = request.url.params.get("smartContractId")
        if contract_id == "ContractValid12345":
            return httpx.Response(
                200, headers={"content-type": content_type}, content=multipart_body
            )
        return httpx.Response(400, json={"errorCode": "SCIDS_BCH_0002"})

    client = MarketHttpClient(
        HttpSettings(max_retries=1, backoff_seconds=0.0),
        transport=httpx.MockTransport(handler),
    )
    async with client:
        fetcher = CfarfDocumentFetcher(client, pause_seconds=0.0)
        ok = await fetcher.fetch("https://dfa.sber.ru/dfa/view/ContractValid12345")
        assert ok.http_attempted is True
        assert ok.document is not None
        assert ok.document.data == PDF_BYTES
        assert "smartContractId=ContractValid12345" in ok.document.resolved_url

        unavailable = await fetcher.fetch("https://dfa.sber.ru/dfa/view/ContractClosed9999")
        assert unavailable.http_attempted is True
        assert unavailable.document is None
        assert unavailable.skip_reason is SkipReason.SBER_UNAVAILABLE
        assert unavailable.error is None


async def test_fetcher_tokeon_resolver_caches_catalog_and_falls_back_to_html() -> None:
    catalog_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal catalog_calls
        url = str(request.url)
        if url == "https://partnerapi.tokeon.ru/dfa":
            catalog_calls += 1
            return httpx.Response(
                200,
                text=json.dumps(
                    [
                        {"ticker": "PSB29", "dfa_id": "uuid-psb", "state": "redeemed"},
                        {"ticker": "AGRO6", "dfa_id": "uuid-agro", "state": "redeemed"},
                    ]
                ),
            )
        if url == "https://partnerapi.tokeon.ru/dfa/uuid-psb":
            return httpx.Response(
                200,
                text=json.dumps({"dfa_id": "uuid-psb", "data_text": {"issue_decision": "dec.pdf"}}),
            )
        if url == "https://partnerapi.tokeon.ru/dfa/uuid-agro":
            return httpx.Response(
                200,
                text=json.dumps(
                    {"dfa_id": "uuid-agro", "data_text": {"issue_decision": "agro.pdf"}}
                ),
            )
        if url in (
            "https://userapi.tokeon.ru/files/shared/uuid-psb/dec.pdf",
            "https://userapi.tokeon.ru/files/shared/uuid-agro/agro.pdf",
            "https://userapi.tokeon.ru/files/shared/uuid-html/from_html.pdf",
        ):
            return httpx.Response(200, content=PDF_BYTES)
        if url == "https://tokeon.ru/vypuski/HTMLONLY":
            return httpx.Response(
                200,
                text='<a href="https://userapi.tokeon.ru/files/shared/uuid-html/from_html.pdf">PDF</a>',
            )
        if url == "https://tokeon.ru/vypuski/MISSING":
            return httpx.Response(404)
        return httpx.Response(404)

    client = MarketHttpClient(
        HttpSettings(max_retries=1, backoff_seconds=0.0),
        transport=httpx.MockTransport(handler),
    )
    async with client:
        fetcher = CfarfDocumentFetcher(client, pause_seconds=0.0)
        first = await fetcher.fetch("https://tokeon.ru/vypuski/PSB29")
        second = await fetcher.fetch("https://tokeon.ru/vypuski/AGRO6")
        html_fallback = await fetcher.fetch("https://tokeon.ru/vypuski/HTMLONLY")
        missing = await fetcher.fetch("https://tokeon.ru/vypuski/MISSING")

    assert catalog_calls == 1
    assert first.document is not None and first.document.data == PDF_BYTES
    assert second.document is not None and second.document.data == PDF_BYTES
    assert html_fallback.document is not None and html_fallback.document.data == PDF_BYTES
    assert missing.document is None
    assert missing.skip_reason is SkipReason.TOKEON_NO_PDF


async def test_fetcher_alfabank_st_403_falls_back_to_servicecdn_mirror() -> None:
    original_url = "https://alfabank.st/site-upload/57/31/7579/reshenie.zip"
    mirror_url = "https://alfabank.servicecdn.ru/site-upload/57/31/7579/reshenie.zip"
    assert rewrite_alfabank_mirror(original_url) == mirror_url
    assert rewrite_alfabank_mirror("https://www.alfabank.st/a/b.zip?x=1") == (
        "https://alfabank.servicecdn.ru/a/b.zip?x=1"
    )
    assert rewrite_alfabank_mirror("https://img.cfahub.ru/files/a.pdf") is None

    zip_pdf = _make_zip({"Решение.pdf": PDF_BYTES, "Решение.pdf.sig": b"SIG"})
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen.append(url)
        if url == original_url:
            return httpx.Response(403, text="Forbidden")
        if url == mirror_url:
            return httpx.Response(200, content=zip_pdf)
        return httpx.Response(404)

    client = MarketHttpClient(
        HttpSettings(max_retries=1, backoff_seconds=0.0),
        transport=httpx.MockTransport(handler),
    )
    async with client:
        fetcher = CfarfDocumentFetcher(client, pause_seconds=0.0)
        outcome = await fetcher.fetch(original_url)

    assert seen == [original_url, mirror_url]
    assert outcome.http_attempted is True
    assert outcome.document is not None
    assert outcome.document.content_type == PDF_CONTENT_TYPE
    assert outcome.document.resolved_url == mirror_url
    assert outcome.document.extra_payload["unpacked_from_zip"] is True

    # Если и зеркало отдаёт 403 — честный HTTP_FORBIDDEN.
    client_403 = MarketHttpClient(
        HttpSettings(max_retries=1, backoff_seconds=0.0),
        transport=httpx.MockTransport(lambda _req: httpx.Response(403, text="Forbidden")),
    )
    async with client_403:
        fetcher_403 = CfarfDocumentFetcher(client_403, pause_seconds=0.0)
        denied = await fetcher_403.fetch(original_url)
    assert denied.document is None
    assert denied.skip_reason is SkipReason.HTTP_FORBIDDEN


def test_select_document_targets_merges_new_and_existing_without_duplicates() -> None:
    r_new = _record("101", "ЦФА ХАБ", record_date=date(2026, 12, 18))
    r_existing = _record("102", "Токеон", record_date=date(2026, 12, 10))
    r_other = _record("103", "Атомайз", record_date=date(2026, 12, 12))

    targets = select_document_targets(
        [r_existing, r_other, r_new],
        created_keys={(r_new.ois_name, cfarf_external_id(r_new))},
        existing_without_doc={
            (r_existing.ois_name, cfarf_external_id(r_existing)): 42,
            (r_new.ois_name, cfarf_external_id(r_new)): 99,
        },
    )
    assert [external_id for _, external_id in targets] == ["CFARF-101", "CFARF-102"]


def test_cfarf_report_formats_skip_breakdown() -> None:
    report = CfarfSyncReport(
        snapshot=None,
        reconcile=None,
        backfilled=2,
        docs_candidates=10,
        docs_reused=1,
        pdfs_downloaded=4,
        docx_downloaded=1,
        pdfs_errors=1,
        skipped_by_reason=(("empty_url", 3), ("cfarf_flipbook", 1)),
        backfill=True,
    )
    lines = report.as_lines()
    assert report.skipped_total == 4
    assert any("PDF 3, DOCX 1" in line for line in lines)
    assert any("empty_url=3, cfarf_flipbook=1" in line for line in lines)
    _ = cast(Any, report.skipped_dict)
