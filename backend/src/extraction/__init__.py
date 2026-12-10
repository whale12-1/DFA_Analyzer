"""Локальное извлечение параметров выпуска из PDF «Решения о выпуске».

Модули пакета:

* ``reader`` — чтение PDF через PyMuPDF (единственное место импорта ``pymupdf``);
* ``base`` — контракт ``BasePdfExtractor`` для локальных и будущих LLM-правил;
* ``schemas`` — Pydantic v2 схема результата (заготовка под Structured Outputs);
* ``text`` — чистые помощники разбора строк (суммы, даты, цитаты, отрицания);
* ``deterministic`` — правила под шаблоны ЦФА Хаб и Токеон;
* ``service`` — оркестратор: Raw → PDF → валидатор → обогащение БД.
"""

from __future__ import annotations

from extraction.base import BasePdfExtractor, PdfExtractionError
from extraction.deterministic import DeterministicPdfExtractor
from extraction.reader import PdfDocument, PdfPage, PdfReader, PdfReaderError
from extraction.schemas import ExtractedPdfResult

__all__ = [
    "BasePdfExtractor",
    "DeterministicPdfExtractor",
    "ExtractedPdfResult",
    "PdfDocument",
    "PdfExtractionError",
    "PdfPage",
    "PdfReader",
    "PdfReaderError",
]
