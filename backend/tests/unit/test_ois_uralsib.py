"""Тесты коннектора ОИС «Банк Уралсиб»: каталог прямых PDF решений.

Фикстура `uralsib_cfa_page.html` — реальная страница `uralsib.ru/investicii/cfa`
(573 КБ, 233 ссылки), урезанная до нужных разбору ссылок: три решения прямыми
PDF, «Правила ИС» и «Согласие на обработку ПД» (не выпуски) и две
отсоединённые подписи `.sig`.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import cast
from urllib.parse import unquote

import pytest

from domain.types import ExtractionStatus
from ingestion.http import MarketHttpClient
from ingestion.ois.normalizer import normalize_raw_issue
from ingestion.ois.uralsib import (
    URALSIB_CFA_URL,
    UralsibConnector,
    clean_caption,
    document_code,
    fix_latin_lookalikes,
    group_documents,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ASSUMED_KEY_RATE = Decimal("16.50")


@pytest.fixture
def connector() -> UralsibConnector:
    """Коннектор без HTTP-клиента: тестируются только чистые парсеры."""
    return UralsibConnector(client=cast(MarketHttpClient, None))


def _page() -> str:
    return (FIXTURES / "uralsib_cfa_page.html").read_text(encoding="utf-8")


def test_parse_catalog_keeps_only_issue_decisions(connector: UralsibConnector) -> None:
    issues = connector.parse_catalog(_page())

    assert [issue.external_id for issue in issues] == [
        "INTLIZ-D-42",  # 09.12.2026 — свежее решение
        "INTLIZ-D-41",
        "URALSIB-D-1",  # 25.05.2026 — собственный выпуск банка
    ]
    first = issues[0]
    assert first.ois_name == "Банк Уралсиб"
    assert first.source_url == URALSIB_CFA_URL
    assert unquote(first.pdf_url or "").endswith("rov-intliz-d-42_7yjrwesh.pdf")
    assert first.placement_date is not None
    assert first.placement_date.isoformat() == "2026-12-09"
    # Числа и ИНН на странице не публикуются — не выдумываем.
    assert first.nominal is None
    assert first.issuer_inn is None
    assert first.coupon_type is None
    assert first.payload["document_kind"] == "pdf"


def test_rules_consent_and_signatures_are_not_issues(connector: UralsibConnector) -> None:
    issues = connector.parse_catalog(_page())
    haystack = " ".join(issue.pdf_url or "" for issue in issues).lower()

    assert "pravila-cfa" not in haystack  # «Правила ИС» — не выпуск
    assert "soglasie" not in haystack  # «Согласие на обработку ПД» — не выпуск
    assert ".sig" not in haystack  # отсоединённые подписи пропускаются
    assert len(issues) == 3


def test_title_is_cleaned_and_fixes_latin_lookalike(connector: UralsibConnector) -> None:
    title = connector.parse_catalog(_page())[0].title

    # Вёрстка печатает «Решениe» с латинской `e` и хвост «09.12.2026 / 522 КБ / PDF».
    assert title.startswith("Решение о выпуске цифровых финансовых активов")
    assert "Решениe" not in title
    assert "КБ" not in title
    assert title == "Решение о выпуске цифровых финансовых активов ИнтЛиз Д-42"


def test_document_code_is_stable_against_reupload() -> None:
    original = "https://uralsib.ru/api/directory-engine/files/rates/rov-intliz-d-42_7yjrwesh.pdf"
    reuploaded = "https://uralsib.ru/api/directory-engine/files/rates/rov-intliz-d-42_aabbccdd.pdf"

    assert document_code(original) == "INTLIZ-D-42"
    assert document_code(reuploaded) == "INTLIZ-D-42"
    assert (
        document_code(
            "https://uralsib.ru/api/directory-engine/files/rates/rov-uralsib-d-1-_bgoyi598.pdf"
        )
        == "URALSIB-D-1"
    )
    # Имени без кода нет — код выводится из адреса детерминированно (не падаем).
    fallback = document_code("https://uralsib.ru/api/directory-engine/files/rates/_7yjrwesh.pdf")
    assert fallback.startswith("URALSIB-")
    assert fallback == document_code(
        "https://uralsib.ru/api/directory-engine/files/rates/_7yjrwesh.pdf"
    )


def test_caption_and_lookalike_helpers() -> None:
    assert clean_caption("Решениe о выпуске Д-42 09.12.2026 / 522 КБ / PDF") == (
        "Решение о выпуске Д-42"
    )
    # Чисто латинские слова не «исправляются».
    assert fix_latin_lookalikes("Решениe ЦФА VTB18 (PDF)") == "Решение ЦФА VTB18 (PDF)"


def test_duplicate_code_prefers_single_document() -> None:
    page = """
    <html><body>
      <a href="/f/rov-test-d-9_aaaa.pdf">Решение о выпуске Тест Д-9 01.02.2026 / 1 МБ / PDF</a>
      <a href="/f/rov-test-d-9_aaaa.pdf">Решение о выпуске Тест Д-9 01.02.2026 / 1 МБ / PDF</a>
      <a href="/f/podpis-test-d-9_bbbb.sig">Подпись условий Тест Д-9</a>
    </body></html>
    """

    documents = group_documents(page, URALSIB_CFA_URL)

    assert len(documents) == 1
    assert documents[0].code == "TEST-D-9"
    assert documents[0].decision_date is not None
    assert documents[0].decision_date.isoformat() == "2026-02-01"


def test_uralsib_issue_requires_extraction(connector: UralsibConnector) -> None:
    issue = connector.parse_catalog(_page())[0]

    normalized = normalize_raw_issue(issue, assumed_key_rate_percent=ASSUMED_KEY_RATE)

    assert normalized.extraction_status is ExtractionStatus.NEEDS_EXTRACTION
    assert normalized.cashflows == ()
    assert normalized.coupon_type is None
    assert normalized.maturity_date is None
