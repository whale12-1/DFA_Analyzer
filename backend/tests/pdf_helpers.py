"""Общие помощники тестов: текстовые фикстуры решений о выпуске и их PDF-рендер.

Текстовые фикстуры лежат в ``tests/fixtures/*.txt`` и разделены маркером
``=== PAGE ===``. Для проверки полного PDF-пути текст рендерится в настоящий
PDF встроенным шрифтом PyMuPDF (``cjk`` — покрывает кириллицу).
"""

from __future__ import annotations

from pathlib import Path

import pymupdf

from extraction.reader import PdfDocument

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PAGE_SEPARATOR = "=== PAGE ==="

#: PDF-фикстуры решений о выпуске (реалистичные фрагменты двух ОИС).
CFAHUB_COMPLETE = "cfahub_decision_wbi.txt"
CFAHUB_OZON = "cfahub_decision_ozon.txt"
CFAHUB_BROKEN = "cfahub_decision_broken.txt"
TOKEON_FLOATER = "tokeon_decision_gtlk.txt"
TOKEON_SPECIAL = "tokeon_special_medbank.txt"
#: Урезанные фрагменты реальных PDF СПБ Биржи и ВТБ (этап 3А-3).
SPBEXCHANGE_AKBF = "spbexchange_decision_akbf.txt"
SPBEXCHANGE_URUS = "spbexchange_decision_urus.txt"
VTB_VTBFI9 = "vtb_decision_vtbfi9.txt"
#: Урезанные фрагменты реальных PDF Атомайза (этап 3А-5).
ATOMYZE_ANTTEK = "atomyze_decision_anttek.txt"
ATOMYZE_TBANK = "atomyze_decision_tbank.txt"
#: Урезанные фрагменты реальных PDF Банка Уралсиб, ВТБ Капитал Трейдинга и
#: Лайтхауса (этап 3Г-3).
URALSIB_INTLIZ_D42 = "uralsib_decision_intliz_d42.txt"
URALSIB_INTLIZ_D27 = "uralsib_decision_intliz_d27.txt"
VTBCAPITAL_VTB11 = "vtbcapital_decision_vtb11.txt"
LIGHTHOUSE_GRADIENT = "lighthouse_decision_gradient.txt"
LIGHTHOUSE_VTBF = "lighthouse_decision_vtbf.txt"
#: Обезличенные фрагменты PDF «Решения о выпуске» витрины Сбера (этап 4А):
#: однопериодный график и таблица купонных периодов, разорванная страницей.
SBER_DECISION_KIB = "sber_decision_kib.txt"
SBER_DECISION_SPLIT = "sber_decision_split.txt"
#: Обезличенные фрагменты PDF А-Токена (этап 4Б): фикс, амортизация, флоатер.
ATOKEN_ALFAFACTORING = "atoken_decision_alfafactoring.txt"
ATOKEN_TERMOLAND = "atoken_decision_termoland_amortizing.txt"
ATOKEN_ALROSA = "atoken_decision_alrosa.txt"


def load_pages(name: str) -> list[str]:
    """Страницы текстовой фикстуры (разделитель ``=== PAGE ===``)."""
    raw = (FIXTURES / name).read_text(encoding="utf-8")
    return [chunk.strip("\n") for chunk in raw.split(PAGE_SEPARATOR)]


def load_document(name: str) -> PdfDocument:
    """PdfDocument из текстовой фикстуры (без реального PDF)."""
    return PdfDocument.from_text_pages(load_pages(name))


def render_pdf(pages: list[str]) -> bytes:
    """Отрендерить страницы в PDF встроенным шрифтом с поддержкой кириллицы."""
    font = pymupdf.Font("cjk")
    document = pymupdf.open()
    try:
        for text in pages:
            page = document.new_page()
            page.insert_font(fontname="F0", fontbuffer=font.buffer)
            page.insert_textbox(
                pymupdf.Rect(40, 40, 540, 800),
                text,
                fontname="F0",
                fontsize=10,
            )
        return bytes(document.tobytes())
    finally:
        document.close()


def render_fixture_pdf(name: str) -> bytes:
    """PDF-байты фикстуры (текст → PDF)."""
    return render_pdf(load_pages(name))


__all__ = [
    "ATOKEN_ALFAFACTORING",
    "ATOKEN_ALROSA",
    "ATOKEN_TERMOLAND",
    "ATOMYZE_ANTTEK",
    "ATOMYZE_TBANK",
    "CFAHUB_BROKEN",
    "CFAHUB_COMPLETE",
    "CFAHUB_OZON",
    "FIXTURES",
    "LIGHTHOUSE_GRADIENT",
    "LIGHTHOUSE_VTBF",
    "PAGE_SEPARATOR",
    "SBER_DECISION_KIB",
    "SBER_DECISION_SPLIT",
    "SPBEXCHANGE_AKBF",
    "SPBEXCHANGE_URUS",
    "TOKEON_FLOATER",
    "TOKEON_SPECIAL",
    "URALSIB_INTLIZ_D27",
    "URALSIB_INTLIZ_D42",
    "VTBCAPITAL_VTB11",
    "VTB_VTBFI9",
    "load_document",
    "load_pages",
    "render_fixture_pdf",
    "render_pdf",
]
