"""Интеграционные тесты симуляции Монте-Карло (`GET /api/v1/issues/{id}/simulation`).

Проверяются сервис (`services.simulation`) и HTTP-эндпоинт через
`httpx.ASGITransport`: 200 на действующем `complete`-выпуске, 422 на
`needs_extraction` и погашенном выпуске, 404 на несуществующем.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date, timedelta
from decimal import Decimal
from itertools import count

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.deps import get_session
from api.main import create_app
from core.config import Settings
from core.time import moscow_today
from db.models import CbrKeyRate, DfaIssue
from domain.types import ExtractionStatus
from services.simulation import SimulationUnavailableError, simulate_issue
from tests.integration.conftest import DbFactory

#: Счётчик ИНН: у каждого эмитента теста ИНН уникален (иначе нарушится `ix_issuers_inn`).
_INN_COUNTER = count(1)


async def _seed_issue(
    session: AsyncSession,
    factory: DbFactory,
    *,
    external_id: str,
    maturity_date: date,
    extraction_status: ExtractionStatus = ExtractionStatus.COMPLETE,
    gross_xirr: Decimal | None = Decimal("18.5000"),
    rating: str = "ruAA",
) -> DfaIssue:
    """Действующий выпуск с рейтингом, метриками и ключевой ставкой в БД."""
    issuer = await factory.issuer(session, inn=f"77{next(_INN_COUNTER):08d}")
    await factory.rating(session, issuer, agency="raexpert", rating=rating)
    issue = await factory.issue(
        session, issuer, external_id=external_id, maturity_date=maturity_date
    )
    issue.extraction_status = extraction_status
    await session.flush()
    await factory.metrics(session, issue, gross_xirr=gross_xirr)
    if await session.scalar(select(CbrKeyRate.effective_date).limit(1)) is None:
        await factory.key_rate(session)
    return issue


def _client(session: AsyncSession) -> httpx.AsyncClient:
    """HTTP-клиент поверх приложения с подменой зависимости сессии."""
    app = create_app(Settings(environment="ci"))

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


async def test_service_returns_simulation_for_complete_issue(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Сервис собирает вход из БД и возвращает распределение доходности."""
    issue = await _seed_issue(
        db_session,
        factory,
        external_id="SIM-OK",
        maturity_date=moscow_today() + timedelta(days=365),
    )

    data = await simulate_issue(db_session, issue.id, n_simulations=2000)

    assert data is not None
    assert data.result.n_simulations == 2000
    assert data.result.pd_anchor_source == "credit_rating"
    assert data.rating_label == "ruAA"
    assert data.result.drivers
    assert sum(item.count for item in data.result.histogram) == 2000
    assert data.result.default_probability_pct < Decimal("5")
    assert data.key_rate_pct == Decimal("14.000000")


async def test_service_rejects_unusable_issues(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """Недостаточные данные — код причины, а не выдуманные числа."""
    needs_extraction = await _seed_issue(
        db_session,
        factory,
        external_id="SIM-NEEDS",
        maturity_date=moscow_today() + timedelta(days=180),
        extraction_status=ExtractionStatus.NEEDS_EXTRACTION,
    )
    matured = await _seed_issue(
        db_session,
        factory,
        external_id="SIM-MATURED",
        maturity_date=moscow_today() - timedelta(days=1),
    )
    no_yield = await _seed_issue(
        db_session,
        factory,
        external_id="SIM-NO-YIELD",
        maturity_date=moscow_today() + timedelta(days=180),
        gross_xirr=None,
    )

    with pytest.raises(SimulationUnavailableError) as extraction_error:
        await simulate_issue(db_session, needs_extraction.id)
    with pytest.raises(SimulationUnavailableError) as matured_error:
        await simulate_issue(db_session, matured.id)
    with pytest.raises(SimulationUnavailableError) as yield_error:
        await simulate_issue(db_session, no_yield.id)

    assert extraction_error.value.code == "extraction_incomplete"
    assert matured_error.value.code == "issue_matured"
    assert yield_error.value.code == "promised_yield_missing"
    assert await simulate_issue(db_session, 999_999) is None


async def test_api_simulation_returns_200_with_distribution(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """HTTP: 200, проценты — строки, гистограмма покрывает все сценарии."""
    issue = await _seed_issue(
        db_session,
        factory,
        external_id="SIM-API-OK",
        maturity_date=moscow_today() + timedelta(days=730),
    )

    async with _client(db_session) as client:
        response = await client.get(
            f"/api/v1/issues/{issue.id}/simulation", params={"n_simulations": 1000}
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["n_simulations"] == 1000
    assert payload["seed"] == 42
    assert isinstance(payload["expected_xirr_pct"], str)
    assert Decimal(payload["promised_xirr_pct"]) == Decimal("18.5")
    assert payload["pd_anchor_source"] == "credit_rating"
    assert payload["issuer_rating"] == "ruAA"
    assert payload["drivers"]
    assert sum(item["count"] for item in payload["histogram"]) == 1000
    assert payload["generated_at"]


async def test_api_simulation_returns_422_and_404(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """HTTP: 422 с кодом причины для непригодного выпуска и 404 для несуществующего."""
    needs_extraction = await _seed_issue(
        db_session,
        factory,
        external_id="SIM-API-NEEDS",
        maturity_date=moscow_today() + timedelta(days=180),
        extraction_status=ExtractionStatus.NEEDS_EXTRACTION,
    )
    matured = await _seed_issue(
        db_session,
        factory,
        external_id="SIM-API-MATURED",
        maturity_date=moscow_today() - timedelta(days=1),
    )

    async with _client(db_session) as client:
        not_extracted = await client.get(f"/api/v1/issues/{needs_extraction.id}/simulation")
        matured_response = await client.get(f"/api/v1/issues/{matured.id}/simulation")
        missing = await client.get("/api/v1/issues/999999/simulation")

    assert not_extracted.status_code == 422
    assert not_extracted.json()["detail"]["code"] == "extraction_incomplete"
    assert matured_response.status_code == 422
    assert matured_response.json()["detail"]["code"] == "issue_matured"
    assert missing.status_code == 404
