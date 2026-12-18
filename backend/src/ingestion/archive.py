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

import ctypes
import io
import re
import sys
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any, Final

import py7zr
from py7zr.io import BytesIOFactory

__all__ = [
    "DOCX_SUFFIX",
    "MAX_ENTRIES",
    "MAX_PDF_BYTES",
    "RAR4_SIGNATURE",
    "RAR5_SIGNATURE",
    "SEVENZ_SIGNATURE",
    "ArchiveError",
    "EmptyArchiveError",
    "decode_entry_name",
    "extract_document_from_zip",
    "extract_pdf_from_7z",
    "extract_pdf_from_rar",
    "extract_pdf_from_zip",
    "is_7z_payload",
    "is_rar_payload",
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
#: Сигнатуры RAR4 / RAR5 (ВТБ Капитал Трейдинг публикует решения в `.rar`).
RAR4_SIGNATURE: Final[bytes] = b"Rar!\x1a\x07\x00"
RAR5_SIGNATURE: Final[bytes] = b"Rar!\x1a\x07\x01\x00"
#: Путь к встроенной библиотеке libarchive в Windows 10/11 (поддержка RAR/RAR5).
_WINDOWS_ARCHIVE_DLL: Final[Path] = Path(r"C:\Windows\System32\archiveint.dll")
#: Константы libarchive (``archive.h`` / ``archive_entry.h``).
_ARCHIVE_OK: Final[int] = 0
_ARCHIVE_EOF: Final[int] = 1
_AE_IFMT: Final[int] = 0o170000
_AE_IFREG: Final[int] = 0o100000
_RAR_READ_CHUNK_BYTES: Final[int] = 64 * 1024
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


def is_rar_payload(data: bytes) -> bool:
    """Ответ источника — RAR4 или RAR5-архив (проверка по магической сигнатуре)."""
    return data.startswith(RAR5_SIGNATURE) or data.startswith(RAR4_SIGNATURE)


def _load_windows_libarchive() -> Any:
    """Загрузить встроенный ``archiveint.dll`` (libarchive) на Windows и настроить сигнатуры."""
    if sys.platform != "win32" or not _WINDOWS_ARCHIVE_DLL.is_file():
        msg = "Распаковка RAR недоступна: Windows archiveint.dll не найден"
        raise ArchiveError(msg)
    try:
        dll = ctypes.CDLL(str(_WINDOWS_ARCHIVE_DLL))
    except OSError as exc:
        msg = f"Не удалось загрузить archiveint.dll: {exc}"
        raise ArchiveError(msg) from exc

    dll.archive_read_new.argtypes = []
    dll.archive_read_new.restype = ctypes.c_void_p
    dll.archive_read_support_format_rar.argtypes = [ctypes.c_void_p]
    dll.archive_read_support_format_rar.restype = ctypes.c_int
    dll.archive_read_support_format_rar5.argtypes = [ctypes.c_void_p]
    dll.archive_read_support_format_rar5.restype = ctypes.c_int
    dll.archive_read_support_filter_all.argtypes = [ctypes.c_void_p]
    dll.archive_read_support_filter_all.restype = ctypes.c_int
    dll.archive_read_open_memory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    dll.archive_read_open_memory.restype = ctypes.c_int
    dll.archive_read_next_header.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    dll.archive_read_next_header.restype = ctypes.c_int
    dll.archive_entry_pathname_w.argtypes = [ctypes.c_void_p]
    dll.archive_entry_pathname_w.restype = ctypes.c_wchar_p
    dll.archive_entry_pathname.argtypes = [ctypes.c_void_p]
    dll.archive_entry_pathname.restype = ctypes.c_char_p
    dll.archive_entry_filetype.argtypes = [ctypes.c_void_p]
    dll.archive_entry_filetype.restype = ctypes.c_uint
    dll.archive_entry_size.argtypes = [ctypes.c_void_p]
    dll.archive_entry_size.restype = ctypes.c_int64
    dll.archive_read_data.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
    dll.archive_read_data.restype = ctypes.c_ssize_t
    dll.archive_read_data_skip.argtypes = [ctypes.c_void_p]
    dll.archive_read_data_skip.restype = ctypes.c_int
    dll.archive_read_close.argtypes = [ctypes.c_void_p]
    dll.archive_read_close.restype = ctypes.c_int
    dll.archive_read_free.argtypes = [ctypes.c_void_p]
    dll.archive_read_free.restype = ctypes.c_int
    dll.archive_error_string.argtypes = [ctypes.c_void_p]
    dll.archive_error_string.restype = ctypes.c_char_p
    return dll


def _rar_error_text(dll: Any, archive: ctypes.c_void_p) -> str:
    raw = dll.archive_error_string(archive)
    if not raw:
        return "неизвестная ошибка libarchive"
    try:
        return bytes(raw).decode("utf-8", errors="replace")
    except Exception:
        return "ошибка libarchive"


def _rar_entry_name(dll: Any, entry: ctypes.c_void_p) -> str:
    name_w = dll.archive_entry_pathname_w(entry)
    if isinstance(name_w, str) and name_w:
        return name_w
    name_b = dll.archive_entry_pathname(entry)
    if isinstance(name_b, bytes) and name_b:
        return name_b.decode("utf-8", errors="replace")
    return ""


def _read_rar_entry_bytes(
    dll: Any,
    archive: ctypes.c_void_p,
    *,
    max_pdf_bytes: int,
) -> bytes | None:
    """Потоково прочитать запись RAR в память, не превышая ``max_pdf_bytes``."""
    chunks: list[bytes] = []
    total = 0
    buf = ctypes.create_string_buffer(_RAR_READ_CHUNK_BYTES)
    while True:
        read_len = int(dll.archive_read_data(archive, buf, _RAR_READ_CHUNK_BYTES))
        if read_len < 0:
            msg = f"Не удалось распаковать запись RAR: {_rar_error_text(dll, archive)}"
            raise ArchiveError(msg)
        if read_len == 0:
            break
        total += read_len
        if total > max_pdf_bytes:
            return None
        chunks.append(buf.raw[:read_len])
    return b"".join(chunks)


def extract_pdf_from_rar(
    archive_bytes: bytes,
    *,
    max_pdf_bytes: int = MAX_PDF_BYTES,
    max_entries: int = MAX_ENTRIES,
) -> tuple[str, bytes]:
    """Достать PDF «Решения о выпуске» из RAR4/RAR5-архива (в память, без диска).

    На Windows использует встроенную ``C:\\Windows\\System32\\archiveint.dll``
    (libarchive) через ``ctypes`` — без сторонних утилит и временных файлов.
    На других ОС (или при отсутствии DLL) бросает понятный :class:`ArchiveError`.

    Защиты:
    * лимит числа записей (``max_entries``);
    * проверка :func:`is_safe_archive_name` (нет ``..``, абсолютных путей, ``\\x00``);
    * пропуск директорий, ``__MACOSX/``, подписей и служебных файлов;
    * контроль размера до и во время потокового чтения (``max_pdf_bytes``);
    * приоритет основного PDF (без «изменения»/«приложение»/«дополнительн»),
      далее самый крупный валидный ``%PDF-``.
    """
    if not archive_bytes:
        msg = "Пустой архив: получено 0 байт"
        raise EmptyArchiveError(msg)
    if not is_rar_payload(archive_bytes):
        msg = "Данные не являются RAR-архивом"
        raise ArchiveError(msg)

    dll = _load_windows_libarchive()
    archive = dll.archive_read_new()
    if not archive:
        msg = "Не удалось инициализировать дескриптор libarchive"
        raise ArchiveError(msg)

    # Буфер обязан жить до archive_read_free — libarchive хранит сырой указатель.
    mem_buf = ctypes.create_string_buffer(archive_bytes, len(archive_bytes))
    candidates: list[tuple[bool, int, str, bytes]] = []
    entries_seen = 0
    meaningful_seen = 0
    oversized_pdf: str | None = None
    unsafe_entry: str | None = None
    try:
        dll.archive_read_support_format_rar(archive)
        dll.archive_read_support_format_rar5(archive)
        dll.archive_read_support_filter_all(archive)
        rc = int(dll.archive_read_open_memory(archive, mem_buf, len(archive_bytes)))
        if rc != _ARCHIVE_OK:
            msg = f"Не удалось открыть RAR-архив: {_rar_error_text(dll, archive)}"
            raise ArchiveError(msg)

        entry = ctypes.c_void_p()
        while True:
            rc = int(dll.archive_read_next_header(archive, ctypes.byref(entry)))
            if rc == _ARCHIVE_EOF:
                break
            if rc != _ARCHIVE_OK:
                msg = f"Ошибка чтения заголовка RAR: {_rar_error_text(dll, archive)}"
                raise ArchiveError(msg)

            entries_seen += 1
            if entries_seen > max_entries:
                msg = f"В архиве больше лимита {max_entries} записей"
                raise ArchiveError(msg)

            file_type = int(dll.archive_entry_filetype(entry))
            if (file_type & _AE_IFMT) != _AE_IFREG:
                dll.archive_read_data_skip(archive)
                continue

            name = _rar_entry_name(dll, entry)
            if not is_safe_archive_name(name):
                unsafe_entry = unsafe_entry or name
                dll.archive_read_data_skip(archive)
                continue

            lowered = name.replace("\\", "/").lower()
            if (
                lowered.startswith(MACOSX_PREFIX)
                or f"/{MACOSX_PREFIX}" in lowered
                or lowered.endswith(SIGNATURE_SUFFIXES)
                or lowered.rsplit("/", 1)[-1] in SERVICE_FILE_NAMES
            ):
                dll.archive_read_data_skip(archive)
                continue

            size_hint = int(dll.archive_entry_size(entry))
            if size_hint == 0:
                dll.archive_read_data_skip(archive)
                continue

            meaningful_seen += 1
            if size_hint > max_pdf_bytes:
                if lowered.endswith(PDF_SUFFIX) and oversized_pdf is None:
                    oversized_pdf = name
                dll.archive_read_data_skip(archive)
                continue

            if not lowered.endswith(PDF_SUFFIX):
                dll.archive_read_data_skip(archive)
                continue

            data = _read_rar_entry_bytes(dll, archive, max_pdf_bytes=max_pdf_bytes)
            if data is None:
                if oversized_pdf is None:
                    oversized_pdf = name
                continue
            if data.startswith(PDF_SIGNATURE):
                is_secondary = any(marker in lowered for marker in SECONDARY_NAME_MARKERS)
                candidates.append((is_secondary, -len(data), _normalized_name(name), data))
    finally:
        dll.archive_read_close(archive)
        dll.archive_read_free(archive)

    if candidates:
        candidates.sort(key=lambda item: (item[0], item[1]))
        return candidates[0][2], candidates[0][3]
    if oversized_pdf is not None:
        msg = f"PDF «{oversized_pdf}» больше лимита {max_pdf_bytes} байт"
        raise ArchiveError(msg)
    if unsafe_entry is not None:
        msg = f"Небезопасные пути в RAR-архиве: {unsafe_entry!r}"
        raise ArchiveError(msg)
    if meaningful_seen == 0:
        msg = "Пустой архив: нет содержательных файлов (только пустоты или подписи)"
        raise EmptyArchiveError(msg)
    msg = "В RAR-архиве не найден PDF «Решения о выпуске»"
    raise ArchiveError(msg)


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
