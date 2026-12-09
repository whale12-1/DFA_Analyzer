"""Выдача сохранённого PDF «Решения о выпуске» из `FileStorage`.

Документ лежит в контуре Raw (`raw_documents`), нормализованный выпуск хранит
только ссылку `dfa_issues.document_raw_id`. Слой API не знает о путях
хранилища: он получает готовые байты и безопасное имя файла.

Защита от path traversal двойная: ключ проверяется здесь (должен начинаться с
`raw/` и не содержать `..`), а `LocalFileStorage` дополнительно не выпускает
чтение за пределы своей корневой папки.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage, StorageError
from db.models.issue import DfaIssue
from db.models.raw import RawDocument

logger = structlog.get_logger(__name__)

PDF_MEDIA_TYPE = "application/pdf"
SAFE_KEY_PREFIX = "raw/"
_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True, slots=True)
class IssueDocument:
    """Готовый к выдаче документ выпуска."""

    file_name: str
    media_type: str
    content: bytes


def is_safe_storage_key(key: str) -> bool:
    """Проверить, что ключ хранилища не выходит за пределы контура Raw."""
    if not key or key.startswith(("/", "\\")) or ":" in key:
        return False
    if ".." in key.split("/"):
        return False
    return key.startswith(SAFE_KEY_PREFIX)


def safe_file_name(value: str | None, *, fallback: str) -> str:
    """Безопасное ASCII-имя файла для `Content-Disposition`."""
    candidate = _UNSAFE_FILENAME.sub("-", (value or "").strip()).strip("-.")
    if not candidate:
        candidate = fallback
    if not candidate.lower().endswith(".pdf"):
        candidate = f"{candidate}.pdf"
    return candidate[:120]


async def fetch_issue_document(
    session: AsyncSession,
    storage: FileStorage,
    *,
    issue_id: int,
) -> IssueDocument | None:
    """Прочитать PDF решения о выпуске.

    :returns: ``None``, если выпуска нет, у него нет документа или файл
        отсутствует в хранилище (для API это 404).
    """
    issue = await session.scalar(select(DfaIssue).where(DfaIssue.id == issue_id))
    if issue is None or issue.document_raw_id is None:
        return None

    document = await session.scalar(
        select(RawDocument).where(RawDocument.id == issue.document_raw_id)
    )
    if document is None:
        return None

    if not is_safe_storage_key(document.storage_path):
        logger.warning(
            "issue_document_unsafe_path",
            issue_id=issue_id,
            storage_path=document.storage_path,
        )
        return None

    try:
        content = await storage.read(document.storage_path)
    except StorageError:
        logger.warning(
            "issue_document_missing_file",
            issue_id=issue_id,
            storage_path=document.storage_path,
        )
        return None

    raw_name = None
    if isinstance(document.raw_payload, dict):
        stored_name = document.raw_payload.get("file_name")
        raw_name = str(stored_name) if stored_name else None
    file_name = safe_file_name(raw_name, fallback=f"issue-{issue.id}-decision")

    return IssueDocument(file_name=file_name, media_type=PDF_MEDIA_TYPE, content=content)
