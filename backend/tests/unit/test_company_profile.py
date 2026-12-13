"""Тесты клиента публичной справки о компании (Wikipedia REST API).

Проверяется защита от посторонних статей по аббревиатуре, корректная справка
по названию и честный статус `unavailable` при сетевой ошибке.
"""

from __future__ import annotations

from typing import Any

import httpx

from core.config import Settings
from ingestion.company_profile import WikipediaCompanyProfileClient

SETTINGS = Settings(
    environment="ci",
    market_http_max_retries=1,
    market_http_backoff_seconds=0.0,
)


def _handler(search_pages: list[dict[str, Any]], summary: dict[str, Any]) -> httpx.MockTransport:
    """Мок-транспорт: поиск и summary отвечают заданным JSON."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/search/page"):
            return httpx.Response(200, json={"pages": search_pages})
        if "/page/summary/" in request.url.path:
            return httpx.Response(200, json=summary)
        raise AssertionError(f"Неожиданный запрос: {request.url}")

    return httpx.MockTransport(handle)


async def test_unrelated_abbreviation_is_rejected() -> None:
    """«ПАО «СТГ»» не должно превращаться в статью про самолёт Ан-12."""
    transport = _handler(
        [{"title": "Ан-12", "description": "советский военно-транспортный самолёт"}],
        {
            "title": "Ан-12",
            "extract": (
                "Ан-12 — советский военно-транспортный самолёт, разработанный в "
                "АНТК имени О. К. Антонова в 1950-х годах для военных перевозок."
            ),
        },
    )
    client = WikipediaCompanyProfileClient(SETTINGS, transport=transport)

    result = await client.lookup(["ПАО «СТГ»"], inn="9704168849")

    assert result.status == "missing"
    assert result.summary is None
    assert "не найдена" in (result.reason or "")


async def test_relevant_company_page_is_returned() -> None:
    """Страница с названием компании в заголовке принимается."""
    extract = (
        "АФК «Система» — российская инвестиционная компания, основанная в 1993 "
        "году. Главный офис расположен в Москве, компания управляет активами "
        "в телекоммуникациях, розничной торговле и финансовом секторе."
    )
    transport = _handler(
        [{"title": "АФК «Система»", "description": "российская инвестиционная компания"}],
        {"title": "АФК «Система»", "extract": extract},
    )
    client = WikipediaCompanyProfileClient(SETTINGS, transport=transport)

    result = await client.lookup(["ПАО АФК «Система»"], inn="7703104630")

    assert result.status == "ok"
    assert result.summary == extract
    assert result.source_url is not None


async def test_network_error_returns_unavailable() -> None:
    """Сетевая ошибка — статус `unavailable` с причиной, без исключения."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("источник недоступен", request=request)

    client = WikipediaCompanyProfileClient(SETTINGS, transport=httpx.MockTransport(handler))

    result = await client.lookup(["ПАО АФК «Система»"], inn="7703104630")

    assert result.status == "unavailable"
    assert result.reason is not None
    assert result.summary is None
