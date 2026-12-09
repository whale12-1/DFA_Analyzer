"""Абстракция файлового хранилища.

Слой `core` — инфраструктурный: домен о хранилище ничего не знает.
В dev-режиме используется `LocalFileStorage` (папка `./storage`, в .gitignore).
Прод-реализация (S3/MinIO) добавляется отдельным классом без изменения вызывающего кода.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from core.config import Settings


class StorageError(RuntimeError):
    """Ошибка файлового хранилища."""


@runtime_checkable
class FileStorage(Protocol):
    """Контракт хранилища сырых файлов (документов ОИС, PDF, JSON-ответов API)."""

    async def save(self, key: str, data: bytes) -> str:
        """Сохранить данные по ключу, вернуть фактический путь/URI."""
        ...

    async def read(self, key: str) -> bytes:
        """Прочитать данные по ключу."""
        ...

    async def exists(self, key: str) -> bool:
        """Проверить наличие объекта."""
        ...

    async def delete(self, key: str) -> None:
        """Удалить объект (no-op, если объекта нет)."""
        ...


class LocalFileStorage:
    """Файловое хранилище в локальной папке (dev / тесты)."""

    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        """Корневая папка хранилища."""
        return self._root

    def _resolve(self, key: str) -> Path:
        candidate = (self._root / key).resolve()
        root = self._root.resolve()
        if not candidate.is_relative_to(root):
            msg = f"Ключ выходит за пределы хранилища: {key!r}"
            raise StorageError(msg)
        return candidate

    async def save(self, key: str, data: bytes) -> str:
        """Записать файл (создаёт промежуточные папки)."""
        target = self._resolve(key)

        def _write() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        await asyncio.to_thread(_write)
        return target.as_posix()

    async def read(self, key: str) -> bytes:
        """Прочитать файл."""
        target = self._resolve(key)
        if not target.is_file():
            msg = f"Объект не найден: {key!r}"
            raise StorageError(msg)
        return await asyncio.to_thread(target.read_bytes)

    async def exists(self, key: str) -> bool:
        """Проверить наличие файла."""
        return await asyncio.to_thread(self._resolve(key).is_file)

    async def delete(self, key: str) -> None:
        """Удалить файл, если он есть."""
        target = self._resolve(key)
        if target.is_file():
            await asyncio.to_thread(target.unlink)


def make_storage_key(*, source: str, external_id: str, payload: bytes) -> str:
    """Детерминированный ключ хранения JSON-снимка: `raw/<source>/<sha256[:2]>/<sha256>.json`."""
    digest = hashlib.sha256(payload).hexdigest()
    return f"raw/{source}/{digest[:2]}/{digest}.json"


def make_binary_storage_key(*, source: str, payload: bytes, suffix: str) -> str:
    """Ключ хранения бинарного документа (PDF «Решение о выпуске»).

    Адресация по содержимому: одинаковый файл никогда не сохраняется дважды,
    а путь детерминирован — `raw/<source>/<sha256[:2]>/<sha256>.pdf`.
    """
    digest = hashlib.sha256(payload).hexdigest()
    return f"raw/{source}/{digest[:2]}/{digest}.{suffix.lstrip('.')}"


def dump_payload(payload: dict[str, Any]) -> bytes:
    """Сериализовать JSON-пейлоад в стабильном виде (для воспроизводимого sha256)."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2).encode("utf-8")


def get_file_storage(settings: Settings) -> FileStorage:
    """Фабрика хранилища по настройкам (единственная точка выбора реализации)."""
    if settings.storage_backend == "local":
        return LocalFileStorage(settings.resolved_storage_dir)
    msg = f"Неизвестный STORAGE_BACKEND: {settings.storage_backend}"
    raise StorageError(msg)
