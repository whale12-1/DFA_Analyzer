"""Запись сырых ответов источников в контур Raw.

Правило проекта: коннекторы сохраняют **снимок ответа как есть** в
``raw_documents`` (JSONB + sha256 + путь в ``FileStorage``), а нормализованные
таблицы обновляются отдельно. Повторный запуск с тем же содержимым не создаёт
дубликат: уникальность (`source`, `external_id`, `sha256`).

XML-ответы (ЦБ РФ) упаковываются в JSON-конверт: тело сохраняется дословно,
но контур Raw остаётся единообразным (JSONB + `.json`-ключ в хранилище).

С этапа 2Б здесь же хранятся бинарные документы ОИС — PDF «Решений о выпуске».
Файл проверяется на сигнатуру ``%PDF-`` и разумный лимит размера: страница
ошибки HTML/JSON под видом PDF не должна попасть в хранилище.
"""

from __future__ import annotations

import hashlib
import zipfile
from datetime import datetime
from io import BytesIO
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage, dump_payload, make_binary_storage_key, make_storage_key
from db.models.raw import RawDocument

logger = structlog.get_logger(__name__)

#: Идентификаторы источников в `raw_documents.source`.
SOURCE_CBR_DAILY_INFO = "cbr_daily_info"
SOURCE_MOEX_SECURITIES = "moex_iss_securities"
SOURCE_MOEX_BOND = "moex_iss_bond"
SOURCE_MOEX_ZCYC = "moex_iss_zcyc"
SOURCE_OIS_TOKEON = "ois_tokeon"
SOURCE_OIS_CFAHUB = "ois_cfahub"
#: Страницы раскрытия с решениями в `.zip` (этап 3А-2).
SOURCE_OIS_SPBEXCHANGE = "ois_spbexchange"
SOURCE_OIS_VTB = "ois_vtb"
#: Открытый JSON-каталог эмиссий и zip-решения (этап 3А-4).
SOURCE_OIS_ATOMYZE = "ois_atomyze"
#: Списки PDF/ZIP-решений трёх площадок Tier 1 реестра ЦБ РФ (этап 3Г-2).
SOURCE_OIS_URALSIB = "ois_uralsib"
SOURCE_OIS_VTBCAPITAL = "ois_vtbcapital"
SOURCE_OIS_LIGHTHOUSE = "ois_lighthouse"
#: Точечные площадки реестра ЦБ РФ: таблица раскрытия + решение архивом/прямым PDF.
SOURCE_OIS_MRZ = "ois_mrz"
SOURCE_OIS_MADRIGAL = "ois_madrigal"
#: А-Токен (Альфа-Банк): документы из публичной ленты t.me/cfa_rf (этап 4Б).
SOURCE_OIS_ATOKEN = "ois_atoken"
#: Газпромбанк: Next.js SSR каталога решений и `.7z`-архивы (этап 7.2).
SOURCE_OIS_GAZPROMBANK = "ois_gazprombank"
#: РО «СТАТУС»: публичный JSON API витрины офферов (этап 7.2).
SOURCE_OIS_ROSTATUS = "ois_rostatus"
#: Мастерчейн: HTML-страница раскрытия решений и PDF (этап 7.3).
SOURCE_OIS_MASTERCHAIN = "ois_masterchain"
#: Еврофинанс Моснарбанк: HTML-архив решений (PDF/DOCX/DOC, этап 7.3).
SOURCE_OIS_EFBANK = "ois_efbank"
#: Спутник ЦФА: публичный JSON витрины выпусков (этап 7.3).
SOURCE_OIS_SPUTNIK = "ois_sputnik"
#: Агрегатор `цфа.рф`: сверка полноты и добор пробелов (этап 7.3).
SOURCE_CFARF = "cfarf"
#: ГИР БО ФНС: результат поиска организации и её годовая бухотчётность.
SOURCE_GIRBO_SEARCH = "girbo_search"
SOURCE_GIRBO_BFO = "girbo_bfo"

PDF_CONTENT_TYPE = "application/pdf"
PDF_SIGNATURE = b"%PDF-"
#: MIME-тип и сигнатура DOCX («Решения о выпуске» в WordprocessingML).
DOCX_CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
DOCX_SIGNATURE = b"PK\x03\x04"
#: Разумный предел для «Решения о выпуске»: защита от бесконечных/мусорных файлов.
MAX_PDF_BYTES = 25 * 1024 * 1024


class RawDocumentError(RuntimeError):
    """Скачанный документ не похож на валидный файл ожидаемого типа."""


def validate_pdf_document(data: bytes, *, max_bytes: int = MAX_PDF_BYTES) -> str:
    """Проверить PDF по сигнатуре и размеру, вернуть SHA-256.

    :raises RawDocumentError: пустой файл, превышен лимит или нет сигнатуры `%PDF-`.
    """
    if not data:
        msg = "Пустой ответ источника: PDF не получен"
        raise RawDocumentError(msg)
    if len(data) > max_bytes:
        msg = f"PDF больше лимита {max_bytes} байт: получено {len(data)}"
        raise RawDocumentError(msg)
    if not data.startswith(PDF_SIGNATURE):
        msg = f"Ответ не является PDF (первые байты: {data[:16]!r})"
        raise RawDocumentError(msg)
    return hashlib.sha256(data).hexdigest()


def xml_payload(*, source_url: str, body: str) -> dict[str, Any]:
    """JSON-конверт для XML-ответа: тело сохраняется дословно."""
    return {"source_url": source_url, "content_kind": "xml", "body": body}


def json_payload(*, source_url: str, document: Any) -> dict[str, Any]:
    """JSON-конверт для JSON-ответа источника."""
    return {"source_url": source_url, "content_kind": "json", "document": document}


def is_docx_bytes(data: bytes) -> bool:
    """Проверить, является ли zip-контейнер документом WordprocessingML (DOCX)."""
    if not data.startswith(DOCX_SIGNATURE):
        return False
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            return "word/document.xml" in archive.namelist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError):
        return False


def validate_docx_document(data: bytes, *, max_bytes: int = MAX_PDF_BYTES) -> str:
    """Проверить DOCX по сигнатуре, наличию ``word/document.xml`` и размеру.

    :returns: SHA-256 hex digest байтов документа.
    :raises RawDocumentError: пустой файл, превышен лимит или невалидный DOCX.
    """
    if not data:
        msg = "Пустой ответ источника: DOCX не получен"
        raise RawDocumentError(msg)
    if len(data) > max_bytes:
        msg = f"DOCX больше лимита {max_bytes} байт: получено {len(data)}"
        raise RawDocumentError(msg)
    if not data.startswith(DOCX_SIGNATURE):
        msg = f"Ответ не является DOCX (первые байты: {data[:16]!r})"
        raise RawDocumentError(msg)
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            if "word/document.xml" not in archive.namelist():
                msg = "DOCX не содержит word/document.xml"
                raise RawDocumentError(msg)
    except RawDocumentError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError) as exc:
        msg = f"DOCX не открывается как zip-архив: {exc}"
        raise RawDocumentError(msg) from exc
    return hashlib.sha256(data).hexdigest()


def docx_payload(
    *, source_url: str, file_name: str, sha256: str, size_bytes: int
) -> dict[str, Any]:
    """JSON-конверт для бинарного DOCX-документа: метаданные + адрес в источнике."""
    return {
        "source_url": source_url,
        "content_kind": "docx",
        "file_format": "docx",
        "file_name": file_name,
        "sha256": sha256,
        "size_bytes": size_bytes,
    }


def pdf_payload(*, source_url: str, file_name: str, sha256: str, size_bytes: int) -> dict[str, Any]:
    """JSON-конверт для бинарного документа: метаданные + адрес в источнике."""
    return {
        "source_url": source_url,
        "content_kind": "pdf",
        "file_name": file_name,
        "sha256": sha256,
        "size_bytes": size_bytes,
    }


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


async def find_raw_document(
    session: AsyncSession,
    *,
    source: str,
    external_id: str,
    content_type: str | None = None,
) -> RawDocument | None:
    """Найти последний сохранённый документ источника по (`source`, `external_id`)."""
    statement = (
        select(RawDocument)
        .where(RawDocument.source == source, RawDocument.external_id == external_id)
        .order_by(RawDocument.id.desc())
        .limit(1)
    )
    if content_type is not None:
        statement = statement.where(RawDocument.content_type == content_type)
    return await session.scalar(statement)


async def store_raw_binary_document(
    session: AsyncSession,
    storage: FileStorage,
    *,
    source: str,
    external_id: str,
    content_type: str,
    data: bytes,
    payload: dict[str, Any],
    fetched_at: datetime,
    suffix: str = "pdf",
) -> RawDocument:
    """Идемпотентно сохранить бинарный документ (PDF) и вернуть строку Raw.

    Файл адресуется по SHA-256, поэтому повторный запуск с тем же содержимым
    не создаёт ни нового объекта в хранилище, ни новой строки в ``raw_documents``.
    """
    digest = hashlib.sha256(data).hexdigest()
    storage_key = make_binary_storage_key(source=source, payload=data, suffix=suffix)
    if not await storage.exists(storage_key):
        await storage.save(storage_key, data)

    existing = await session.scalar(
        select(RawDocument).where(
            RawDocument.source == source,
            RawDocument.external_id == external_id,
            RawDocument.sha256 == digest,
        )
    )
    if existing is not None:
        return existing

    document = RawDocument(
        source=source,
        external_id=external_id,
        sha256=digest,
        storage_path=storage_key,
        content_type=content_type,
        raw_payload=payload,
        fetched_at=fetched_at,
    )
    session.add(document)
    await session.flush()
    logger.info(
        "raw_binary_document_stored",
        source=source,
        external_id=external_id,
        sha256=digest[:12],
        bytes=len(data),
    )
    return document
