"""Профили разбора документов ОИС «Токеон».

Два шаблона:

* **«РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ПРАВ»** (14–16 страниц): реквизиты эмитента в
  разделе 2 (ИНН, ОГРН), цена приобретения в 4.1, ставка (фикс или «КС +
  спред») и таблица процентных периодов в 3.6, досрочное погашение — в 6.2/6.3,
  обеспечение — в 9.1;
* **«СПЕЦИАЛЬНЫЕ УСЛОВИЯ»** — сокращённый документ долгового выпуска: цена
  приобретения и дата погашения в 2.2/2.3, «досрочное погашение по требованию
  Эмитента/инвестора» в 2.5/2.6, «Обеспечение» в 4.1, график периодов — таблица
  раздела 2.5. Дата размещения здесь — начало первого процентного периода
  (даты приёма заявок на неё не влияют).
"""

from __future__ import annotations

from typing import ClassVar

from extraction.templates.common import BaseTermsProfile

#: «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ПРАВ».
TEMPLATE_DECISION = "tokeon_decision"
#: «СПЕЦИАЛЬНЫЕ УСЛОВИЯ» долгового выпуска.
TEMPLATE_SPECIAL = "tokeon_special_conditions"


class TokeonProfile(BaseTermsProfile):
    """Правила разбора полного решения о выпуске Токеона."""

    name: ClassVar[str] = TEMPLATE_DECISION
    issuer_section_stop: ClassVar[tuple[str, ...]] = (
        r"Сведения о выпуске",
        r"Сайт Эмитента",
    )


class TokeonSpecialProfile(BaseTermsProfile):
    """Правила разбора «Специальных условий» Токеона."""

    name: ClassVar[str] = TEMPLATE_SPECIAL
    issuer_section_stop: ClassVar[tuple[str, ...]] = (
        r"Параметры ЦФА",
        r"Обеспечение",
    )
    placement_from_first_period: ClassVar[bool] = True


__all__ = ["TEMPLATE_DECISION", "TEMPLATE_SPECIAL", "TokeonProfile", "TokeonSpecialProfile"]
