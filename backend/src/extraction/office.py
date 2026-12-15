"""Лёгкое извлечение текста из офисных документов (DOCX/DOC, этап 7.3).

Часть площадок (Еврофинанс Моснарбанк) публикует «Решение о выпуске» не PDF,
а DOCX/legacy DOC. Тяжёлые зависимости для этого не нужны:

* **DOCX** — это zip-архив с XML; текст абзацев берётся из
  ``word/document.xml`` через stdlib ``zipfile`` + ``xml.etree`` и отдаётся тем
  же текстовым экстракторам, что и PDF (:class:`extraction.reader.PdfDocument`);
* **legacy DOC** — best-effort: текст Word 97 часто лежит в файле как
  UTF-16LE-последовательности; восстанавливаются только длинные читаемые
  фрагменты. Если осмысленного текста не набралось, возвращается ``None`` —
  вызывающий код честно помечает выпуск ``needs_review`` и не падает.

Модуль не импортирует `pymupdf` (он только в :mod:`extraction.reader`) и не
делает сетевых/файловых операций — на вход приходят байты документа.
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Final

from extraction.reader import PdfDocument

#: MIME-типы офисных документов в `raw_documents.content_type`.
DOCX_CONTENT_TYPE: Final = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
DOC_CONTENT_TYPE: Final = "application/msword"

#: XML-пространство имён WordprocessingML.
WORD_NS: Final = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
#: Предел размера XML документа Word (защита от zip-бомб).
MAX_DOCUMENT_XML_BYTES: Final = 25 * 1024 * 1024
#: Предел числа абзацев (решение о выпуске — сотни абзацев, не десятки тысяч).
MAX_PARAGRAPHS: Final = 20_000
#: Минимальный объём осмысленного текста legacy DOC/RTF для разбора.
MIN_LEGACY_CHARS: Final = 200


class OfficeDocumentError(ValueError):
    """DOCX/DOC не удалось прочитать как документ Word."""


def _paragraph_text(paragraph: ET.Element) -> str:
    """Текст абзаца Word: все ``w:t`` + пробел на ``w:tab``."""
    parts: list[str] = []
    for node in paragraph.iter():
        tag = node.tag
        if tag == f"{WORD_NS}t":
            parts.append(node.text or "")
        elif tag == f"{WORD_NS}tab":
            parts.append(" ")
    return "".join(parts).strip()


def _has_page_break(paragraph: ET.Element) -> bool:
    """Абзац содержит разрыв страницы (``w:br type=page`` / lastRenderedPageBreak)."""
    for node in paragraph.iter():
        if node.tag == f"{WORD_NS}lastRenderedPageBreak":
            return True
        if node.tag == f"{WORD_NS}br" and node.get(f"{WORD_NS}type") == "page":
            return True
    return False


def read_docx(data: bytes, *, metadata: dict[str, str] | None = None) -> PdfDocument:
    """Разобрать DOCX в :class:`PdfDocument` (страницы — по разрывам страниц).

    :raises OfficeDocumentError: файл не zip, в нём нет ``word/document.xml``
        или XML повреждён.
    """
    if not data:
        msg = "Пустой DOCX: получено 0 байт"
        raise OfficeDocumentError(msg)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            if "word/document.xml" not in names:
                msg = "DOCX не содержит word/document.xml"
                raise OfficeDocumentError(msg)
            info = archive.getinfo("word/document.xml")
            if info.file_size > MAX_DOCUMENT_XML_BYTES:
                msg = f"word/document.xml больше лимита {MAX_DOCUMENT_XML_BYTES} байт"
                raise OfficeDocumentError(msg)
            xml_bytes = archive.read("word/document.xml")
    except OfficeDocumentError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError) as exc:
        msg = f"Не удалось прочитать DOCX как zip-архив: {exc}"
        raise OfficeDocumentError(msg) from exc

    try:
        # DOCX приходит из официального архива ОИС; защита от zip-бомб — лимиты выше.
        root = ET.fromstring(xml_bytes)  # noqa: S314
    except ET.ParseError as exc:
        msg = f"word/document.xml не является корректным XML: {exc}"
        raise OfficeDocumentError(msg) from exc

    pages: list[list[str]] = [[]]
    for index, paragraph in enumerate(root.iter(f"{WORD_NS}p")):
        if index >= MAX_PARAGRAPHS:
            break
        line = _paragraph_text(paragraph)
        if line:
            pages[-1].append(line)
        if _has_page_break(paragraph):
            pages.append([])
    texts = ["\n".join(items) for items in pages if items]
    if not texts:
        texts = [""]
    return PdfDocument.from_text_pages(
        texts,
        metadata={"source_format": "docx", **(metadata or {})},
    )


def extract_legacy_doc_text(data: bytes) -> str | None:
    """Best-effort текст из legacy ``.doc``/RTF.

    Бинарный Word 97 (OLE-контейнер) без внешних зависимостей чисто не
    разбирается: угадывать поля из «сырых» фрагментов нельзя. Поэтому для
    OLE-файла возвращается ``None`` — вызывающий код сохраняет метаданные
    документа в Raw и честно помечает выпуск ``needs_review``. Для RTF-файлов
    (``{\\rtf ...}``) текст извлекается простой очисткой управляющих слов.
    """
    if not data:
        return None
    if data.lstrip().startswith(b"{\\rtf"):
        decoded = data.decode("cp1251", errors="ignore")
        text = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), decoded)
        text = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", text)
        text = re.sub(r"[{}]", " ", text)
        cleaned = "\n".join(line.strip() for line in text.splitlines() if line.strip())
        cleaned = re.sub(r"[ \t]+", " ", cleaned).strip()
        if len(cleaned) >= MIN_LEGACY_CHARS and "выпуск" in cleaned.casefold():
            return cleaned
    return None


def read_legacy_doc(data: bytes, *, metadata: dict[str, str] | None = None) -> PdfDocument | None:
    """Разобрать legacy ``.doc`` в :class:`PdfDocument` (``None`` — текст не извлёкся)."""
    text = extract_legacy_doc_text(data)
    if text is None:
        return None
    return PdfDocument.from_text_pages(
        [text],
        metadata={"source_format": "doc", **(metadata or {})},
    )


__all__ = [
    "DOCX_CONTENT_TYPE",
    "DOC_CONTENT_TYPE",
    "MAX_DOCUMENT_XML_BYTES",
    "MAX_PARAGRAPHS",
    "MIN_LEGACY_CHARS",
    "WORD_NS",
    "OfficeDocumentError",
    "extract_legacy_doc_text",
    "read_docx",
    "read_legacy_doc",
]
