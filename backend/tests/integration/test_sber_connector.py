"""Интеграционный тест коннектора ОИС «Сбер» (этап 4А): Raw, PDF и идемпотентность.

Проверяется сквозной путь: JSON-каталог витрины → карточка выпуска (когда в
элементе нет реквизитов) → PDF «Решения о выпуске» из ``multipart/form-data``
→ ``raw_documents``/``FileStorage`` → ``dfa_issues``. Повторный прогон ничего не
перекачивает и не создаёт дублей; подпись ``.sig`` фиксируется в метаданных.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import Any, cast

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import LocalFileStorage
from db.models import DfaIssue, RawDocument
from domain.types import CouponType, ExtractionStatus
from ingestion.http import MarketHttpClient
from ingestion.ois.sber import SberConnector
from ingestion.ois.sync import sync_ois_connector

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF_BYTES = (FIXTURES / "minimal.pdf").read_bytes()
ASSUMED_KEY_RATE = Decimal("16.50")
TODAY = date(2026, 12, 10)


def _page(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "data": items,
        "metadata": {"totalElements": len(items), "totalPages": 1, "page": 0, "size": 100},
    }


def _list_payload() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(
        (FIXTURES / "sber_contract_list.json").read_text(encoding="utf-8")
    )
    return payload


def _card_payload() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(
        (FIXTURES / "sber_contract_card.json").read_text(encoding="utf-8")
    )
    return payload


def _decision_multipart() -> tuple[str, bytes]:
    """Ответ decision-эндпоинта: PDF решения + отсоединённая подпись + метаданные."""
    boundary = "SberIntegrationBoundary"
    body = BytesIO()
    parts: list[tuple[str, bytes, str | None]] = [
        ("smartContractDecisionpdf", PDF_BYTES, "Решение о выпуске 036FBB6D"),
        ("smartContractDecisionsig", b"signature", None),
        ("response", b'{"decisionDocuments":[{"documentType":"smartContractDecision"}]}', None),
    ]
    for name, data, file_name in parts:
        body.write(f"--{boundary}\r\n".encode())
        disposition = f'form-data; name="{name}"'
        if file_name:
            disposition += f'; filename="{file_name}"'
        body.write(f"Content-Disposition: {disposition}\r\n\r\n".encode())
        body.write(data)
        body.write(b"\r\n")
    body.write(f"--{boundary}--\r\n".encode())
    return f"multipart/form-data; boundary={boundary}", body.getvalue()


class StubClient:
    """HTTP-клиент без сети: каталог из фикстур, карточка и PDF решения."""

    def __init__(self) -> None:
        payload = _list_payload()
        self._pages: dict[str, list[dict[str, Any]]] = {
            "OPEN": [_page([payload["data"][0]])],
            "CREATED": [_page([])],
            "RELEASED": [_page([payload["data"][1]])],
        }
        self._card = _card_payload()
        self._content_type, self._decision = _decision_multipart()
        self.calls: list[str] = []

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        self.calls.append(url)
        if "/smart-contract/list" in url:
            status = ""
            if "status=" in url:
                status = url.split("status=", 1)[1].split("&", 1)[0]
            page_index = 0
            if "page=" in url:
                page_index = int(url.split("page=", 1)[1].split("&", 1)[0])
            items = self._pages.get(status, [])
            payload = items[page_index] if page_index < len(items) else _page([])
            return json.dumps(payload, ensure_ascii=False)
        if url.endswith("/smart-contract"):
            return json.dumps(self._card, ensure_ascii=False)
        raise AssertionError(f"неожиданный URL: {url}")

    async def get_response(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        raise_for_status: bool = True,
    ) -> httpx.Response:
        self.calls.append(url)
        return httpx.Response(
            200, headers={"content-type": self._content_type}, content=self._decision
        )


async def test_sber_sync_is_idempotent(db_session: AsyncSession, tmp_path: Path) -> None:
    client = StubClient()
    storage = LocalFileStorage(tmp_path)
    connector = SberConnector(
        client=cast(MarketHttpClient, client),
        request_pause_seconds=0.0,
    )

    first = await sync_ois_connector(
        db_session,
        storage,
        connector=connector,
        limit=2,
        assumed_key_rate_percent=ASSUMED_KEY_RATE,
        today=TODAY,
    )
    second = await sync_ois_connector(
        db_session,
        storage,
        connector=connector,
        limit=2,
        assumed_key_rate_percent=ASSUMED_KEY_RATE,
        today=TODAY,
    )

    assert first.issues_fetched == 2
    assert first.documents_stored == 2
    assert first.documents_reused == 0
    assert first.documents_skipped == 0
    assert first.report.issues_created == 2
    assert first.report.needs_extraction == 2
    assert second.documents_stored == 0  # повторно PDF не скачивается
    assert second.documents_reused == 2
    assert second.report.issues_created == 0
    assert second.report.issues_updated == 2

    issues = (await db_session.scalars(select(DfaIssue).order_by(DfaIssue.external_id))).all()
    assert [issue.external_id for issue in issues] == [
        "2BEDAoibpbvChqXyZ",
        "2Xxh1a1C5mY31NKhV3ggkCrCSkv6piY4qaQmTsMmmkGPgS3Ais",
    ]
    expected = {
        "2BEDAoibpbvChqXyZ": (CouponType.FLOATER, date(2027, 6, 11)),
        "2Xxh1a1C5mY31NKhV3ggkCrCSkv6piY4qaQmTsMmmkGPgS3Ais": (CouponType.FIXED, date(2027, 6, 18)),
    }
    for issue in issues:
        coupon_type, maturity_date = expected[issue.external_id]
        assert issue.ois_name == "Сбер (Цифровые активы)"
        assert issue.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
        assert issue.document_raw_id is not None
        assert issue.issuer_inn == "7701234560"
        assert issue.coupon_type is coupon_type
        assert issue.maturity_date == maturity_date
        assert issue.source_url is not None and issue.source_url.startswith("https://dfa.sber.ru/")

    # 2 PDF + 1 снимок каталога.
    assert await db_session.scalar(select(func.count()).select_from(RawDocument)) == 3
    pdfs = (
        await db_session.scalars(
            select(RawDocument).where(RawDocument.content_type == "application/pdf")
        )
    ).all()
    assert len(pdfs) == 2
    for document in pdfs:
        assert document.source == "ois_sber"
        assert document.raw_payload["decision_signature_present"] is True
        assert document.raw_payload["decision_signature_size_bytes"] == len(b"signature")
        assert document.raw_payload["decision_response"]["decisionDocuments"][0][
            "documentType"
        ] == ("smartContractDecision")
        assert document.raw_payload["file_name"] == "Решение о выпуске 036FBB6D"
        assert "smartContractId=" in document.raw_payload["source_url"]
        stored = await storage.read(document.storage_path)
        assert stored.startswith(b"%PDF-")

    catalog = await db_session.scalar(
        select(RawDocument).where(RawDocument.content_type == "application/json")
    )
    assert catalog is not None
    assert catalog.external_id == "catalog:2026-12-10"
    assert catalog.raw_payload["document"]["issues_total"] == 2
    assert catalog.raw_payload["document"]["statuses"] == ["OPEN", "CREATED", "RELEASED"]
