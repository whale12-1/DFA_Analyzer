"""Интеграционные тесты пакетного режима `scripts.audit_issuers` (нужен PostgreSQL).

Проверяются: сортировка очереди по объёму/количеству активных выпусков, `--limit`,
пропуск эмитентов с актуальным кэшем и без данных, устойчивость к ошибке на одном
эмитенте (прогон продолжается и коммитит уже сделанное).
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from core.config import Settings
from core.storage import LocalFileStorage
from core.time import moscow_today
from db.models.issuer import Issuer
from scripts.audit_issuers import process_issuers, select_audit_issuers
from services.analyst import OllamaClient
from services.audit import generate_issuer_audit, ingest_issuer_report
from tests.integration.conftest import DbFactory

SETTINGS = Settings(
    environment="ci",
    ollama_base_url="http://ollama.test",
    ollama_model="audit-test:1b",
    ollama_timeout_sec=5.0,
)

AUDIT_PAYLOAD: dict[str, Any] = {
    "risk_level": "medium",
    "summary": "Умеренный риск по данным отчётности.",
    "red_flags": [
        {"text": "Рост долга", "quote": "кредиты и займы", "source_section": "debt", "page": 1}
    ],
    "related_party_notes": [],
    "contingent_liabilities_notes": [],
    "audit_opinion_notes": [],
}


class _FakeAuditClient(OllamaClient):
    """Заглушка Ollama: отдаёт валидный JSON аудита без сети."""

    def __init__(self, settings: Settings, *, transport: Any = None) -> None:
        self._settings = settings
        self._transport = transport

    async def chat(self, messages: Any) -> tuple[str, str]:
        """Вернуть JSON аудита и фиксированное имя модели."""
        _ = messages
        return json.dumps(AUDIT_PAYLOAD, ensure_ascii=False), "fake-audit:1b"


async def _issuer_with_data(
    session: AsyncSession,
    factory: DbFactory,
    *,
    inn: str,
    name: str,
    issues: int = 0,
    financial: bool = True,
) -> Issuer:
    """Эмитент с БФО ГИР БО и (опционально) активными выпусками ЦФА."""
    issuer = await factory.issuer(session, inn=inn, name=name, short_name=name)
    if financial:
        await factory.financial(
            session,
            issuer,
            year=2025,
            revenue=Decimal("100000000.00"),
            total_debt=Decimal("0.00"),
        )
    for index in range(issues):
        await factory.issue(
            session,
            issuer,
            external_id=f"{inn}-{index}",
            maturity_date=moscow_today() + timedelta(days=365),
            is_demo=False,
        )
    return issuer


async def test_select_audit_issuers_prioritises_volume_and_limits(
    db_session: AsyncSession, factory: DbFactory
) -> None:
    """`--all` сортирует по объёму/числу активных выпусков и уважает `--limit`."""
    big = await _issuer_with_data(db_session, factory, inn="7701000001", name="Крупный", issues=3)
    mid = await _issuer_with_data(db_session, factory, inn="7701000002", name="Средний", issues=2)
    small = await _issuer_with_data(db_session, factory, inn="7701000003", name="Малый", issues=1)
    empty = await factory.issuer(
        db_session, inn="7701000004", name="Без данных", short_name="Без данных"
    )

    queue = await select_audit_issuers(db_session, all_issuers=True, limit=0)
    assert [issuer.inn for issuer in queue][:3] == [big.inn, mid.inn, small.inn]
    assert queue[-1].inn == empty.inn

    limited = await select_audit_issuers(db_session, all_issuers=True, limit=2)
    assert [issuer.inn for issuer in limited] == [big.inn, mid.inn]


async def test_process_issuers_skips_cached_and_no_data(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """`--skip-cached`: актуальный кэш и эмитент без данных пропускаются."""
    storage = LocalFileStorage(tmp_path)
    cached_issuer = await _issuer_with_data(db_session, factory, inn="7702000001", name="С кэшем")
    fresh_issuer = await _issuer_with_data(db_session, factory, inn="7702000002", name="Без кэша")
    empty_issuer = await factory.issuer(
        db_session, inn="7702000003", name="Без данных", short_name="Без данных"
    )

    generated = await generate_issuer_audit(
        db_session, SETTINGS, storage, cached_issuer.id, client=_FakeAuditClient(SETTINGS)
    )
    assert generated is not None and generated.report is not None
    assert generated.report.cached is False

    queue = await select_audit_issuers(db_session, all_issuers=True, limit=0)
    results = await process_issuers(
        db_session,
        SETTINGS,
        storage,
        None,
        queue,
        use_llm=False,
        skip_cached=True,
        progress=False,
    )

    by_inn = {result.inn: result for result in results}
    assert by_inn[cached_issuer.inn].status == "cached"
    assert by_inn[fresh_issuer.inn].status == "ok"
    assert by_inn[fresh_issuer.inn].cached is False
    assert by_inn[fresh_issuer.inn].risk_level in {"low", "medium", "high", "unknown"}
    assert by_inn[empty_issuer.inn].status == "skipped"
    assert by_inn[empty_issuer.inn].error == "no_data"
    assert results[-1].inn == empty_issuer.inn


async def test_process_issuers_resilient_to_one_failure(
    db_session: AsyncSession, factory: DbFactory, tmp_path: Path
) -> None:
    """Ошибка на одном эмитенте не валит прогон: следующий обрабатывается."""
    storage = LocalFileStorage(tmp_path)
    ok_issuer = await _issuer_with_data(db_session, factory, inn="7703000001", name="Норма")
    broken_issuer = await factory.issuer(
        db_session, inn="7703000002", name="Битый", short_name="Битый"
    )
    ok_inn = ok_issuer.inn
    broken_inn = broken_issuer.inn
    document = await ingest_issuer_report(
        db_session,
        storage,
        broken_issuer,
        content="Аудиторское заключение. Ковенант по кредиту.".encode("utf-8"),
        file_name="broken.txt",
        kind="local_text",
        period_key="2025",
        media_type="text/plain",
    )
    await storage.delete(document.storage_path)

    queue = await select_audit_issuers(db_session, inns=[ok_inn, broken_inn])
    assert [issuer.inn for issuer in queue] == [ok_inn, broken_inn]

    results = await process_issuers(
        db_session,
        SETTINGS,
        storage,
        None,
        queue,
        use_llm=False,
        skip_cached=False,
        progress=False,
    )

    by_inn = {result.inn: result for result in results}
    assert by_inn[ok_inn].status == "ok"
    assert by_inn[broken_inn].status == "failed"
    assert "report_content_missing" in (by_inn[broken_inn].error or "")
