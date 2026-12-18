"""Безопасная распаковка `.zip` с документами выпуска (этап 3А-2).

Площадки ОИС публикуют «Решение о выпуске» архивом: рядом с PDF в нём лежит
отсоединённая подпись (`.sig`, `.p7s`) и служебные файлы, а имя файла может быть
в CP866 без флага UTF-8 (тогда `zipfile` читает его как CP437). Поэтому модуль:

* **не доверяет** ни имени файла, ни заголовку размера — лимиты проверяются
  до чтения (`info.file_size`) и по факту прочитанного (не более лимита + 1 байт);
* отбрасывает директории, `__MACOSX/`, служебные файлы и подписи;
* ищет PDF сначала по расширению `.pdf` (расширение — ASCII, поэтому сбитая
  кириллица в имени не мешает), затем по сигнатуре ``%PDF-``;
* из нескольких PDF выбирает **основной** документ: имя без слов
  «изменения»/«приложение»/«дополнение», затем самый крупный и валидный;
* возвращает нормализованное имя файла и байты PDF либо бросает
  :class:`ArchiveError`.

Модуль чистый (никакого I/O и сети): байты архива приходят снаружи, поэтому он
одинаково используется коннекторами СПБ Биржи и ВТБ и тестируется офлайн.
"""

from __future__ import annotations

import io
import re
import zipfile
from io import BytesIO
from typing import Any, Final

import py7zr
from py7zr.io import BytesIOFactory

__all__ = [
    "DOCX_SUFFIX",
    "MAX_ENTRIES",
    "MAX_PDF_BYTES",
    "SEVENZ_SIGNATURE",
    "ArchiveError",
    "EmptyArchiveError",
    "decode_entry_name",
    "extract_document_from_zip",
    "extract_pdf_from_7z",
    "extract_pdf_from_zip",
    "is_7z_payload",
    "is_safe_archive_name",
    "signature_entries",
]

#: Разумный предел размера PDF «Решения о выпуске» (как у обычного скачивания).
MAX_PDF_BYTES: Final[int] = 25 * 1024 * 1024
#: Сколько записей допустимо в архиве с документом выпуска (защита от zip-бомб).
MAX_ENTRIES: Final[int] = 50
#: Сколько кандидатов просматривается, прежде чем сдаться (ограничение чтений).
MAX_ATTEMPTS: Final[int] = 5

PDF_SIGNATURE: Final[bytes] = b"%PDF-"
PDF_SUFFIX: Final[str] = ".pdf"
DOCX_SIGNATURE: Final[bytes] = b"PK\x03\x04"
DOCX_SUFFIX: Final[str] = ".docx"
#: Сигнатура 7z-архива и его расширение (Газпромбанк публикует решения в `.7z`).
SEVENZ_SIGNATURE: Final[bytes] = b"7z\xbc\xaf'\x1c"
SEVENZ_SUFFIX: Final[str] = ".7z"
#: Отсоединённые подписи: это не документ, в архив их не читаем.
#: ``.sgn`` встречается в архивах А-Токена (подпись поручителя).
SIGNATURE_SUFFIXES: Final[tuple[str, ...]] = (".sig", ".p7s", ".p7m", ".sign", ".sgn")
#: Папка метаданных macOS, которую архиваторы добавляют в каждый архив.
MACOSX_PREFIX: Final[str] = "__macosx/"
#: Служебные файлы Windows/macOS.
SERVICE_FILE_NAMES: Final[tuple[str, ...]] = (".ds_store", "thumbs.db", "desktop.ini")
#: Признаки вторичного документа: «Изменения в решение», «Приложение», «Дополнение».
SECONDARY_NAME_MARKERS: Final[tuple[str, ...]] = ("изменени", "приложени", "дополнительн")

#: Флаг «имя записано в UTF-8» в заголовке записи zip.
_UTF8_FLAG: Final[int] = 0x800
_CYRILLIC: Final[re.Pattern[str]] = re.compile(r"[а-яА-ЯёЁ]")
_WHITESPACE: Final[re.Pattern[str]] = re.compile(r"\s+")


class ArchiveError(ValueError):
    """Архив повреждён, превышает лимиты или не содержит PDF решения."""


class EmptyArchiveError(ArchiveError):
    """Архив пуст либо содержит только директории, 0-байтные файлы или подписи."""


def _is_empty_archive(infos: list[zipfile.ZipInfo]) -> bool:
    """Архив без единого содержательного файла (типичный мёртвый архив NSD/МРЦ)."""
    for info in infos:
        if info.is_dir() or info.file_size <= 0:
            continue
        name = decode_entry_name(info).lower()
        if name.startswith(MACOSX_PREFIX) or f"/{MACOSX_PREFIX}" in name:
            continue
        if name.endswith(SIGNATURE_SUFFIXES):
            continue
        if name.rsplit("/", 1)[-1] in SERVICE_FILE_NAMES:
            continue
        return False
    return True


def _is_valid_docx(data: bytes) -> bool:
    """Вложенный файл внутри zip действительно является DOCX (``word/document.xml``)."""
    if not data.startswith(DOCX_SIGNATURE):
        return False
    try:
        with zipfile.ZipFile(BytesIO(data)) as inner:
            return "word/document.xml" in inner.namelist()
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError):
        return False


def _find_named_docx(
    archive: zipfile.ZipFile,
    candidates: list[zipfile.ZipInfo],
    *,
    max_pdf_bytes: int,
) -> tuple[str, bytes] | None:
    """Найти валидный DOCX среди записей с расширением ``.docx``."""
    docx_candidates = [
        info for info in candidates if decode_entry_name(info).lower().endswith(DOCX_SUFFIX)
    ]
    docx_candidates.sort(key=_pdf_priority)
    for info in docx_candidates[:MAX_ATTEMPTS]:
        data = _read_entry(archive, info, max_pdf_bytes=max_pdf_bytes)
        if _is_valid_docx(data):
            return _normalized_name(decode_entry_name(info), suffix=DOCX_SUFFIX), data
    return None


def extract_document_from_zip(
    zip_bytes: bytes,
    *,
    max_pdf_bytes: int = MAX_PDF_BYTES,
    max_entries: int = MAX_ENTRIES,
) -> tuple[str, bytes, str]:
    """Достать основной документ решения (PDF, при отсутствии — DOCX) из zip-архива.

    :returns: ``(нормализованное имя файла, байты документа, "pdf" | "docx")``.
    :raises EmptyArchiveError: архив пуст или содержит только подписи/пустышки.
    :raises ArchiveError: архив битый/зашифрован/превышает лимиты или нет документа.
    """
    if not zip_bytes:
        msg = "Пустой архив: получено 0 байт"
        raise EmptyArchiveError(msg)

    try:
        with zipfile.ZipFile(BytesIO(zip_bytes)) as archive:
            infos = archive.infolist()
            if len(infos) > max_entries:
                msg = f"В архиве {len(infos)} записей — больше лимита {max_entries}"
                raise ArchiveError(msg)
            if _is_empty_archive(infos):
                msg = "Пустой архив: нет содержательных файлов (только пустоты или подписи)"
                raise EmptyArchiveError(msg)
            named, fallback = _split_candidates(infos, max_pdf_bytes=max_pdf_bytes)
            found = _find_named_pdf(archive, named, max_pdf_bytes=max_pdf_bytes)
            if found is None:
                found = _find_pdf_by_signature(archive, fallback, max_pdf_bytes=max_pdf_bytes)
            if found is not None:
                return found[0], found[1], "pdf"
            found_docx = _find_named_docx(archive, fallback, max_pdf_bytes=max_pdf_bytes)
            if found_docx is not None:
                return found_docx[0], found_docx[1], "docx"
            raise ArchiveError(_no_pdf_message(infos, max_pdf_bytes=max_pdf_bytes))
    except ArchiveError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, OSError, ValueError) as exc:
        msg = f"Не удалось прочитать zip-архив: {exc}"
        raise ArchiveError(msg) from exc


def extract_pdf_from_zip(
    zip_bytes: bytes,
    *,
    max_pdf_bytes: int = MAX_PDF_BYTES,
    max_entries: int = MAX_ENTRIES,
) -> tuple[str, bytes]:
    """Достать PDF «Решения о выпуске» из zip-архива.

    :param zip_bytes: содержимое архива как получено от площадки.
    :param max_pdf_bytes: предел размера PDF внутри архива.
    :param max_entries: предел числа записей архива.
    :returns: ``(нормализованное имя файла, байты PDF)``.
    :raises EmptyArchiveError: архив пуст или содержит только подписи/пустышки.
    :raises ArchiveError: архив битый/зашифрован/превышает лимиты или PDF нет.
    """
    if not zip_bytes:
        msg = "Пустой архив: получено 0 байт"
        raise EmptyArchiveError(msg)

    try:
        with zipfile.ZipFile(BytesIO(zip_bytes)) as archive:
            infos = archive.infolist()
            if len(infos) > max_entries:
                msg = f"В архиве {len(infos)} записей — больше лимита {max_entries}"
                raise ArchiveError(msg)
            if _is_empty_archive(infos):
                msg = "Пустой архив: нет содержательных файлов (только пустоты или подписи)"
                raise EmptyArchiveError(msg)
            named, fallback = _split_candidates(infos, max_pdf_bytes=max_pdf_bytes)
            found = _find_named_pdf(archive, named, max_pdf_bytes=max_pdf_bytes)
            if found is None:
                found = _find_pdf_by_signature(archive, fallback, max_pdf_bytes=max_pdf_bytes)
            if found is None:
                raise ArchiveError(_no_pdf_message(infos, max_pdf_bytes=max_pdf_bytes))
            return found
    except ArchiveError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, OSError, ValueError) as exc:
        # BadZipFile — битый архив, RuntimeError — зашифрованные записи/CRC.
        msg = f"Не удалось прочитать zip-архив: {exc}"
        raise ArchiveError(msg) from exc


def signature_entries(zip_bytes: bytes) -> tuple[tuple[str, int], ...]:
    """Список отсоединённых подписей внутри архива: ``(имя, размер)``.

    А-Токен кладёт рядом с PDF решения ``.sig`` (подпись условий) и иногда
    ``.sgn`` (подпись поручителя). Файлы не читаются — только заголовки записей,
    поэтому даже 26-мегабайтная подпись не попадает в память. Битый архив даёт
    пустой результат: диагностика подписи не должна ронять сохранение PDF.
    """
    try:
        with zipfile.ZipFile(BytesIO(zip_bytes)) as archive:
            return tuple(
                (decode_entry_name(info), int(info.file_size))
                for info in archive.infolist()
                if not info.is_dir()
                and decode_entry_name(info).lower().endswith(SIGNATURE_SUFFIXES)
            )
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError):
        return ()


def is_7z_payload(data: bytes) -> bool:
    """Ответ источника — 7z-архив (проверка по сигнатуре ``7z¼¯'·``)."""
    return data.startswith(SEVENZ_SIGNATURE)


def is_safe_archive_name(name: str) -> bool:
    """Безопасно ли имя записи архива (нет выхода за пределы каталога распаковки).

    Запрещены абсолютные пути (``/``, ``C:\\``), сегменты ``..`` и нулевые байты.
    """
    if not name or "\x00" in name:
        return False
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return False
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    return bool(parts) and ".." not in parts


def _sevenz_pdf_candidates(infos: list[Any], *, max_pdf_bytes: int) -> list[Any]:
    """Записи 7z-архива, похожие на PDF решения (безопасные, в пределах лимита)."""
    candidates: list[Any] = []
    for info in infos:
        if getattr(info, "is_directory", False):
            continue
        name = str(info.filename)
        if not is_safe_archive_name(name):
            continue
        lowered = name.lower()
        if lowered.startswith(MACOSX_PREFIX) or f"/{MACOSX_PREFIX}" in lowered:
            continue
        if lowered.endswith(SIGNATURE_SUFFIXES):
            continue
        if lowered.rsplit("/", 1)[-1] in SERVICE_FILE_NAMES:
            continue
        size = int(getattr(info, "uncompressed", 0) or 0)
        if not 0 < size <= max_pdf_bytes:
            continue
        if lowered.endswith(PDF_SUFFIX):
            candidates.append(info)
    candidates.sort(
        key=lambda info: (
            any(marker in str(info.filename).lower() for marker in SECONDARY_NAME_MARKERS),
            -int(getattr(info, "uncompressed", 0) or 0),
        )
    )
    return candidates


def _no_pdf_message_7z(infos: list[Any], *, max_pdf_bytes: int) -> str:
    """Понятная причина: PDF нет, превышает лимит или путь небезопасен."""
    oversized = [
        str(info.filename)
        for info in infos
        if not getattr(info, "is_directory", False)
        and is_safe_archive_name(str(info.filename))
        and str(info.filename).lower().endswith(PDF_SUFFIX)
        and int(getattr(info, "uncompressed", 0) or 0) > max_pdf_bytes
    ]
    if oversized:
        return f"PDF «{oversized[0]}» больше лимита {max_pdf_bytes} байт"
    unsafe = [
        str(info.filename)
        for info in infos
        if not getattr(info, "is_directory", False) and not is_safe_archive_name(str(info.filename))
    ]
    if unsafe:
        return f"Небезопасные пути в 7z-архиве: {unsafe[0]!r}"
    return "В 7z-архиве не найден PDF «Решения о выпуске»"


def extract_pdf_from_7z(
    archive_bytes: bytes,
    *,
    max_pdf_bytes: int = MAX_PDF_BYTES,
    max_entries: int = MAX_ENTRIES,
) -> tuple[str, bytes]:
    """Достать PDF «Решения о выпуске» из 7z-архива (в память, без диска).

    Архив распаковывается через ``py7zr`` в :class:`py7zr.io.BytesIOFactory`:
    на диск ничего не пишется, читается только выбранный PDF; подписи
    ``.sig`` и служебные файлы игнорируются, небезопасные пути (``..``,
    абсолютные) отбрасываются, размер проверяется до и после распаковки.

    :returns: ``(нормализованное имя файла, байты PDF)``.
    :raises ArchiveError: архив битый/зашифрован/превышает лимиты или PDF нет.
    """
    if not archive_bytes:
        msg = "Пустой архив: получено 0 байт"
        raise ArchiveError(msg)
    try:
        with py7zr.SevenZipFile(io.BytesIO(archive_bytes), mode="r") as archive:
            infos = list(archive.list())
            if len(infos) > max_entries:
                msg = f"В архиве {len(infos)} записей — больше лимита {max_entries}"
                raise ArchiveError(msg)
            candidates = _sevenz_pdf_candidates(infos, max_pdf_bytes=max_pdf_bytes)
            if not candidates:
                raise ArchiveError(_no_pdf_message_7z(infos, max_pdf_bytes=max_pdf_bytes))
            for attempt, info in enumerate(candidates[:MAX_ATTEMPTS]):
                if attempt:
                    archive.reset()
                factory = BytesIOFactory(limit=max_pdf_bytes + 1)
                archive.extract(targets=[str(info.filename)], factory=factory)
                product = factory.get(str(info.filename))  # type: ignore[no-untyped-call]
                product.seek(0)
                data = product.read(max_pdf_bytes + 1)
                if len(data) > max_pdf_bytes:
                    continue
                if len(data) != int(getattr(info, "uncompressed", len(data)) or 0):
                    continue
                if data.startswith(PDF_SIGNATURE):
                    return _normalized_name(str(info.filename)), data
            raise ArchiveError("В 7z-архиве не найден PDF «Решения о выпуске»")
    except ArchiveError:
        raise
    except Exception as exc:  # любые ошибки py7zr → ArchiveError
        msg = f"Не удалось прочитать 7z-архив: {exc}"
        raise ArchiveError(msg) from exc


def decode_entry_name(info: zipfile.ZipInfo) -> str:
    """Имя файла из записи архива с попыткой восстановить сбитую кодировку.

    Российские архиваторы часто пишут имена в CP866 без флага UTF-8: `zipfile`
    декодирует такие байты как CP437 и получает «кракозябры». ASCII-имена
    возвращаются как есть, остальные перекодируются обратно (CP866, затем CP1251).
    """
    name = info.filename
    if name.isascii() or info.flag_bits & _UTF8_FLAG:
        return name
    try:
        raw = name.encode("cp437")
    except UnicodeEncodeError:  # pragma: no cover - имя уже корректное
        return name
    for encoding in ("cp866", "cp1251"):
        try:
            candidate = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if _CYRILLIC.search(candidate):
            return candidate
    return name


def _no_pdf_message(infos: list[zipfile.ZipInfo], *, max_pdf_bytes: int) -> str:
    """Понятная причина: PDF нет вовсе или он не влез в лимит размера."""
    oversized = [
        decode_entry_name(info)
        for info in infos
        if not info.is_dir()
        and info.file_size > max_pdf_bytes
        and decode_entry_name(info).lower().endswith(PDF_SUFFIX)
    ]
    if oversized:
        return f"PDF «{oversized[0]}» больше лимита {max_pdf_bytes} байт"
    return "В zip-архиве не найден PDF «Решения о выпуске»"


def _split_candidates(
    infos: list[zipfile.ZipInfo],
    *,
    max_pdf_bytes: int,
) -> tuple[list[zipfile.ZipInfo], list[zipfile.ZipInfo]]:
    """Разделить записи на «похожие на PDF» и остальные (для проверки сигнатуры)."""
    named: list[zipfile.ZipInfo] = []
    fallback: list[zipfile.ZipInfo] = []
    for info in infos:
        if info.is_dir():
            continue
        if not 0 < info.file_size <= max_pdf_bytes:
            # Нулевой или заведомо огромный файл не читаем вообще.
            continue
        name = decode_entry_name(info).lower()
        if name.startswith(MACOSX_PREFIX) or f"/{MACOSX_PREFIX}" in name:
            continue
        if name.endswith(SIGNATURE_SUFFIXES):
            continue
        if name.rsplit("/", 1)[-1] in SERVICE_FILE_NAMES:
            continue
        (named if name.endswith(PDF_SUFFIX) else fallback).append(info)
    named.sort(key=_pdf_priority)
    fallback.sort(key=lambda info: info.file_size, reverse=True)
    return named, fallback


def _pdf_priority(info: zipfile.ZipInfo) -> tuple[bool, int]:
    """Порядок выбора PDF: сначала основной документ, затем самый крупный."""
    name = decode_entry_name(info).lower()
    return (any(marker in name for marker in SECONDARY_NAME_MARKERS), -info.file_size)


def _find_named_pdf(
    archive: zipfile.ZipFile,
    candidates: list[zipfile.ZipInfo],
    *,
    max_pdf_bytes: int,
) -> tuple[str, bytes] | None:
    """Найти валидный PDF среди записей с расширением `.pdf`."""
    for info in candidates[:MAX_ATTEMPTS]:
        data = _read_entry(archive, info, max_pdf_bytes=max_pdf_bytes)
        if data.startswith(PDF_SIGNATURE):
            return _normalized_name(decode_entry_name(info)), data
    return None


def _find_pdf_by_signature(
    archive: zipfile.ZipFile,
    candidates: list[zipfile.ZipInfo],
    *,
    max_pdf_bytes: int,
) -> tuple[str, bytes] | None:
    """Найти PDF по сигнатуре ``%PDF-`` (например, файл без расширения)."""
    for info in candidates[:MAX_ATTEMPTS]:
        head = _read_entry(
            archive,
            info,
            max_pdf_bytes=max_pdf_bytes,
            prefix_bytes=len(PDF_SIGNATURE),
        )
        if not head.startswith(PDF_SIGNATURE):
            continue
        data = _read_entry(archive, info, max_pdf_bytes=max_pdf_bytes)
        return _normalized_name(decode_entry_name(info)), data
    return None


def _read_entry(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    max_pdf_bytes: int,
    prefix_bytes: int | None = None,
) -> bytes:
    """Прочитать запись, не превышая лимит (читается не более «лимит + 1» байт)."""
    if info.file_size > max_pdf_bytes:
        msg = f"PDF «{decode_entry_name(info)}» больше лимита {max_pdf_bytes} байт"
        raise ArchiveError(msg)
    budget = max_pdf_bytes if prefix_bytes is None else prefix_bytes
    with archive.open(info) as handle:
        data = handle.read(budget + 1)
    if len(data) <= budget:
        return data
    if prefix_bytes is not None:
        return data[:prefix_bytes]
    # Заголовок соврал о размере: содержимое не влезло в лимит.
    msg = f"PDF «{decode_entry_name(info)}» больше лимита {max_pdf_bytes} байт"
    raise ArchiveError(msg)


def _normalized_name(name: str, *, suffix: str = PDF_SUFFIX) -> str:
    """Имя файла без путей и управляющих символов; всегда с ожидаемым расширением."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = _WHITESPACE.sub(" ", "".join(ch for ch in base if ch.isprintable())).strip()
    if not base:
        return f"decision{suffix}"
    if not base.lower().endswith(suffix):
        base = f"{base}{suffix}"
    return base[:200]
