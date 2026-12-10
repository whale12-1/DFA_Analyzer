"""Чтение PDF «Решения о выпуске» через PyMuPDF (локально, без сети и LLM).

Модуль — единственное место, где проект импортирует ``pymupdf``. Домен получает
уже нормализованный текст и признаки документа.

Нормализация текста нужна потому, что PDF-вёрстка рвёт предложения переносами:
в шаблонах ЦФА Хаб и Токеон подпись («Полное наименование») и значение стоят
на разных строках таблицы. Поэтому пробелы схлопываются, пустые строки
удаляются, а переносы строк сохраняются (они разделяют поля таблиц).

``is_scanned = True`` — документ без текстового слоя (скан/картинки): извлекать
параметры нечем, валидатор домена переводит такой выпуск в ``needs_review``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

import pymupdf

#: Минимум символов на страницу, чтобы считать, что текстовый слой есть.
MIN_TEXT_CHARS = 40
#: Защита от «PDF-бомб»: больше 400 страниц решения о выпуске не бывает.
MAX_PAGES = 400

_WHITESPACE = re.compile(r"[ \t\u00a0\u2007\u202f]+")
_MULTIPLE_BREAKS = re.compile(r"\n{2,}")


class PdfReaderError(ValueError):
    """PDF не удалось открыть или он повреждён."""


@dataclass(frozen=True, slots=True)
class PdfPage:
    """Текст одной страницы (нумерация с 1, как в документе)."""

    page_number: int
    text: str


@dataclass(frozen=True, slots=True)
class PdfDocument:
    """Текстовое представление PDF, пригодное для правил и для LLM."""

    pages: tuple[PdfPage, ...] = ()
    is_scanned: bool = False
    total_chars: int = 0
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def page_count(self) -> int:
        """Количество страниц документа."""
        return len(self.pages)

    def page_text(self, page_number: int) -> str:
        """Текст страницы по номеру (с 1); пустая строка, если страницы нет."""
        for page in self.pages:
            if page.page_number == page_number:
                return page.text
        return ""

    def joined_text(self) -> str:
        """Все страницы одним текстом (разделитель — перевод строки)."""
        return "\n".join(page.text for page in self.pages)

    @classmethod
    def from_text_pages(
        cls, texts: Sequence[str], *, metadata: dict[str, str] | None = None
    ) -> PdfDocument:
        """Собрать документ из готовых текстов (тесты, LLM-путь, OCR)."""
        pages = tuple(
            PdfPage(page_number=index + 1, text=normalize_text(text))
            for index, text in enumerate(texts)
        )
        total = sum(len(page.text) for page in pages)
        is_scanned = all(len(page.text) < MIN_TEXT_CHARS for page in pages) if pages else True
        return cls(
            pages=pages,
            is_scanned=is_scanned,
            total_chars=total,
            metadata=dict(metadata or {}),
        )


def normalize_text(value: str) -> str:
    """Схлопнуть пробелы, убрать пустые строки, сохранить разбиение по строкам."""
    lines: list[str] = []
    for raw_line in value.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = _WHITESPACE.sub(" ", raw_line).strip()
        if line:
            lines.append(line)
    return _MULTIPLE_BREAKS.sub("\n", "\n".join(lines)).strip()


class PdfReader:
    """Читает PDF постранично и определяет, есть ли текстовый слой."""

    def __init__(self, *, min_text_chars: int = MIN_TEXT_CHARS) -> None:
        self._min_text_chars = min_text_chars

    def read(self, data: bytes) -> PdfDocument:
        """Разобрать PDF из байтов (файл уже прочитан из ``FileStorage``)."""
        if not data.startswith(b"%PDF-"):
            msg = "Ответ не является PDF (нет сигнатуры %PDF-)"
            raise PdfReaderError(msg)
        try:
            document = pymupdf.open(stream=data, filetype="pdf")
        except Exception as exc:  # pragma: no cover - защита от битых файлов
            msg = f"PyMuPDF не смог открыть PDF: {type(exc).__name__}: {exc}"
            raise PdfReaderError(msg) from exc

        try:
            pages = tuple(
                PdfPage(
                    page_number=index + 1,
                    text=normalize_text(document[index].get_text("text")),
                )
                for index in range(min(document.page_count, MAX_PAGES))
            )
            metadata = {
                str(key): str(value) for key, value in (document.metadata or {}).items() if value
            }
        finally:
            document.close()

        total_chars = sum(len(page.text) for page in pages)
        is_scanned = not pages or all(len(page.text) < self._min_text_chars for page in pages)
        return PdfDocument(
            pages=pages,
            is_scanned=is_scanned,
            total_chars=total_chars,
            metadata=metadata,
        )


__all__ = [
    "MAX_PAGES",
    "MIN_TEXT_CHARS",
    "PdfDocument",
    "PdfPage",
    "PdfReader",
    "PdfReaderError",
    "normalize_text",
]
