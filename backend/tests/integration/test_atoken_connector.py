"""Интеграционный тест коннектора ОИС «А-Токен» (этап 4Б).

Проверяется сквозной путь: публичная лента `t.me/s/cfa_rf` (HTML) → ZIP с
`alfabank.servicecdn.ru` → распаковка PDF → ``raw_documents``/``FileStorage`` →
``dfa_issues``. Повторный прогон не перекачивает ZIP и не создаёт дублей.
"""

from __future__ import annotations

import zipfile
from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import LocalFileStorage
from db.models import CashFlowRecord, DfaIssue, RawDocument
from domain.types import CouponType, ExtractionStatus
from extraction.service import extract_pending_documents
from ingestion.http import MarketHttpClient
from ingestion.ois.atoken import AtokenConnector
from ingestion.ois.sync import sync_ois_connector
from tests.pdf_helpers import ATOKEN_ALFAFACTORING, render_fixture_pdf

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
PDF_BYTES = render_fixture_pdf(ATOKEN_ALFAFACTORING)
ASSUMED_KEY_RATE = Decimal("16.50")
TODAY = date(2026, 12, 10)
ZIP_URL = (
    "https://alfabank.servicecdn.ru/site-upload/90/d3/7579/"
    "reshenie_ALFF-1-DTPB-122026-00099_4122026.zip"
)
PAGE_HTML = f"""
<html><body>
  <div class="tgme_widget_message" data-post="CFA_RF/2102">
    <div class="tgme_widget_message_text">
      <b>А-Токен</b> — 1 выпуск<br/><blockquote>
      ООО &quot;АЛЬФА-ФАКТОРИНГ&quot;<br/>
      Размещение: 04.12.2026–07.12.2026<br/>
      Hardcap: 38&nbsp;000&nbsp;000&nbsp;₽<br/>
      Ставка 14%, погашение 21.12.2026<br/>
      <a href="{ZIP_URL}">Решение о выпуске</a>
      </blockquote>
    </div>
    <time datetime="2026-12-07T07:32:24+00:00"></time>
  </div>
</body></html>
"""


def _decision_zip() -> bytes:
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("Подпись условий первичного размещения - АФ 99.sig", b"signature")
        archive.writestr(
            "Решение о выпуске ЦФА №ALFF-1-DTPB-122026-00099.pdf",
            PDF_BYTES,
        )
    return buffer.getvalue()


class StubClient:
    """HTTP-клиент без сети: одна страница ленты и один ZIP документа."""

    def __init__(self) -> None:
        self.text_calls: list[str] = []
        self.zip = _decision_zip()

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        self.text_calls.append(url)
        return PAGE_HTML

    async def get_bytes(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> bytes:
        assert url == ZIP_URL
        return self.zip


async def test_atoken_sync_is_idempotent(db_session: AsyncSession, tmp_path: Path) -> None:
    client = StubClient()
    storage = LocalFileStorage(tmp_path)
    connector = AtokenConnector(
        client=cast(MarketHttpClient, client),
        request_pause_seconds=0.0,
        telegram_page_pause_seconds=0.0,
    )

    first = await sync_ois_connector(
        db_session,
        storage,
        connector=connector,
        limit=1,
        assumed_key_rate_percent=ASSUMED_KEY_RATE,
        today=TODAY,
    )
    extraction = await extract_pending_documents(
        db_session,
        storage,
        assumed_key_rate_percent=ASSUMED_KEY_RATE,
        ois_names=(connector.ois_name,),
    )
    second = await sync_ois_connector(
        db_session,
        storage,
        connector=connector,
        limit=1,
        assumed_key_rate_percent=ASSUMED_KEY_RATE,
        today=TODAY,
    )

    assert first.issues_fetched == 1
    assert first.documents_stored == 1
    assert first.documents_reused == 0
    assert first.documents_skipped == 0
    assert first.report.issues_created == 1
    assert first.report.needs_extraction == 1
    assert extraction.complete == 1
    assert second.documents_stored == 0  # ZIP повторно не скачивается
    assert second.documents_reused == 1
    assert second.report.issues_created == 0
    assert second.report.issues_updated == 1
    # Повторный sync не сбрасывает извлечённые из PDF параметры.
    assert second.report.complete == 1
    assert second.report.needs_extraction == 0

    issue = await db_session.scalar(select(DfaIssue))
    assert issue is not None
    assert issue.ois_name == "А-Токен (Альфа-Банк)"
    assert issue.external_id == "ALFF-1-DTPB-122026-00099"
    assert issue.issuer_name == 'ООО "АЛЬФА-ФАКТОРИНГ"'
    assert issue.issuer_ogrn == "1247700598881"
    assert issue.extraction_status is ExtractionStatus.COMPLETE
    assert issue.document_raw_id is not None
    assert issue.source_url == "https://t.me/cfa_rf/2102"
    assert issue.coupon_type is CouponType.FIXED
    assert issue.coupon_rate == Decimal("14.00")
    assert issue.nominal == Decimal("1000.00")
    assert issue.maturity_date == date(2026, 12, 21)
    cashflows = (
        await db_session.scalars(select(CashFlowRecord).where(CashFlowRecord.issue_id == issue.id))
    ).all()
    assert len(cashflows) == 2  # купон + погашение в одну дату

    # 1 PDF + 1 снимок каталога; повторный прогон не добавил строк.
    assert await db_session.scalar(select(func.count()).select_from(RawDocument)) == 2
    pdf = await db_session.scalar(
        select(RawDocument).where(RawDocument.content_type == "application/pdf")
    )
    assert pdf is not None
    assert pdf.source == "ois_atoken"
    assert pdf.external_id == "ALFF-1-DTPB-122026-00099"
    assert pdf.raw_payload["unpacked_from_zip"] is True
    assert pdf.raw_payload["signature_present"] is True
    assert pdf.raw_payload["signature_size_bytes"] == len(b"signature")
    assert pdf.raw_payload["archive_url"] == ZIP_URL
    assert pdf.raw_payload["telegram_post_url"] == "https://t.me/cfa_rf/2102"
    stored = await storage.read(pdf.storage_path)
    assert stored.startswith(b"%PDF-")

    catalog = await db_session.scalar(
        select(RawDocument).where(RawDocument.content_type == "application/json")
    )
    assert catalog is not None
    assert catalog.external_id == "catalog:2026-12-10"
    assert catalog.raw_payload["document"]["documents_total"] == 1
    assert catalog.raw_payload["document"]["documents"][0]["telegram_post_url"] == (
        "https://t.me/cfa_rf/2102"
    )
