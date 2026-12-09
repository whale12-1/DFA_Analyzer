"""Запись сырых ответов источников в контур Raw.

Правило проекта: коннекторы сохраняют **снимок ответа как есть** в
``raw_documents`` (JSONB + sha256 + путь в ``FileStorage``), а нормализованные
таблицы обновляются отдельно. Повторный запуск с тем же содержимым не создаёт
дубликат: уникальность (`source`, `external_id`, `sha256`).

XML-ответы (ЦБ РФ) упаковываются в JSON-конверт: тело сохраняется дословно,
но контур Raw остаётся единообразным (JSONB + `.json`-ключ в хранилище).
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage, dump_payload, make_storage_key
from db.models.raw import RawDocument

logger = structlog.get_logger(__name__)

#: Идентификаторы источников в `raw_documents.source`.
SOURCE_CBR_DAILY_INFO = "cbr_daily_info"
SOURCE_MOEX_SECURITIES = "moex_iss_securities"
SOURCE_MOEX_BOND = "moex_iss_bond"
SOURCE_MOEX_ZCYC = "moex_iss_zcyc"


def xml_payload(*, source_url: str, body: str) -> dict[str, Any]:
    """JSON-конверт для XML-ответа: тело сохраняется дословно."""
    return {"source_url": source_url, "content_kind": "xml", "body": body}


def json_payload(*, source_url: str, document: Any) -> dict[str, Any]:
    """JSON-конверт для JSON-ответа источника."""
    return {"source_url": source_url, "content_kind": "json", "document": document}


async def store_raw_document(
    session: AsyncSession,
    storage: FileStorage,
    *,
    source: str,
    external_id: str,
    content_type: str,
    payload: dict[str, Any],
    fetched_at: datetime,
) -> bool:
    """Идемпотентно сохранить снимок ответа источника.

    :returns: ``True``, если создана новая строка; ``False`` — снимок уже был.
    """
    payload_bytes = dump_payload(payload)
    digest = hashlib.sha256(payload_bytes).hexdigest()
    storage_key = make_storage_key(source=source, external_id=external_id, payload=payload_bytes)
    if not await storage.exists(storage_key):
        await storage.save(storage_key, payload_bytes)

    existing = await session.scalar(
        select(RawDocument.id).where(
            RawDocument.source == source,
            RawDocument.external_id == external_id,
            RawDocument.sha256 == digest,
        )
    )
    if existing is not None:
        logger.debug(
            "raw_document_unchanged", source=source, external_id=external_id, sha256=digest
        )
        return False

    session.add(
        RawDocument(
            source=source,
            external_id=external_id,
            sha256=digest,
            storage_path=storage_key,
            content_type=content_type,
            raw_payload=payload,
            fetched_at=fetched_at,
        )
    )
    await session.flush()
    logger.info("raw_document_stored", source=source, external_id=external_id, sha256=digest[:12])
    return True
