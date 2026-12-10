"""Контракт PDF-экстрактора: единый интерфейс для локальных и будущих LLM-правил.

Слой ``extraction`` — прикладной: он читает PDF из ``FileStorage`` (через
сервис), но **не пишет** в аналитические таблицы сам по себе. Домен получает
только уже извлечённые значения (:class:`domain.extraction.ExtractedIssueTerms`),
поэтому `fitz`/`pymupdf` не протекает в ``domain``.

Интерфейс намеренно минимален: реализация может быть детерминированной
(правила под шаблоны ЦФА Хаб и Токеон) или LLM-based со Structured Outputs —
для вызывающего кода это неважно.
"""

from __future__ import annotations

import abc
from typing import ClassVar

from domain.extraction import ExtractedIssueTerms
from extraction.reader import PdfDocument


class PdfExtractionError(ValueError):
    """Документ не удалось разобрать (битый файл, неизвестный шаблон)."""


class BasePdfExtractor(abc.ABC):
    """Базовый класс экстрактора «Решения о выпуске»."""

    #: Машинное имя реализации (попадает в ``ExtractedIssueTerms.source_template``).
    slug: ClassVar[str] = "base"

    @abc.abstractmethod
    def extract(self, document: PdfDocument, *, ois_name: str | None = None) -> ExtractedIssueTerms:
        """Извлечь кандидатные параметры выпуска и юридические оговорки.

        Реализация обязана вернуть DTO с ``document_pages``/``document_chars``/
        ``is_scanned``: валидатор домена опирается на них, чтобы отличить скан
        от документа с текстовым слоем.

        :param ois_name: информационная система из каталога (``dfa_issues.ois_name``).
            Реализации, у которых правила зависят от площадки (детерминированный
            экстрактор), выбирают по нему профиль разбора; остальным он не нужен.
        """


__all__ = ["BasePdfExtractor", "PdfExtractionError"]
