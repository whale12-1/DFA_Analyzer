"""Профиль разбора «Решения о выпуске цифровых финансовых активов» (ЦФА Хаб).

Документ — «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ № N» (13 страниц):
эмитент и ОГРН в разделе 2, количество ЦФА в 5.1, цена приобретения в 5.4,
дата начала размещения в 5.6, ставка и график — в 8–9, ответственность — в 11.

ИНН в этом шаблоне публикуется только у **рейтингового агентства** (раздел
после «Кредитный рейтинг»), поэтому раздел реквизитов обрезается до этого
маркера: принимать ИНН агентства за ИНН эмитента нельзя.
"""

from __future__ import annotations

from typing import ClassVar

from extraction.templates.common import BaseTermsProfile

#: Машинное имя шаблона (``ExtractedIssueTerms.source_template``).
TEMPLATE = "cfahub_decision"


class CfahubProfile(BaseTermsProfile):
    """Правила разбора документов каталога ЦФА Хаб (включая ОЗОН Капитал)."""

    name: ClassVar[str] = TEMPLATE
    issuer_section_stop: ClassVar[tuple[str, ...]] = (
        r"Сведения об Операторе",
        r"Сведения о лице, подписавшем",
    )


__all__ = ["TEMPLATE", "CfahubProfile"]
