"""Профили разбора «Решений о выпуске» по площадкам ОИС.

Пакет заменяет монолитный набор правил: у каждой площадки свой модуль, а
:mod:`extraction.deterministic` только выбирает профиль. Профиль знает подписи
полей, маркеры разделов и якоря юридических оговорок своей площадки; сборка
DTO и проверки общие (:class:`extraction.templates.common.BaseTermsProfile`).

Добавление новой площадки = новый модуль с подклассом ``BaseTermsProfile``,
строка в :data:`PROFILE_CLASSES` и (при необходимости) маркер в
``extraction.deterministic.detect_template``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from extraction.templates.atoken import AtokenProfile
from extraction.templates.atomyze import AtomyzeProfile
from extraction.templates.cfahub import CfahubProfile
from extraction.templates.common import BaseTermsProfile, TemplateProfile
from extraction.templates.efbank import EfbankProfile
from extraction.templates.gazprombank import GazprombankProfile
from extraction.templates.lighthouse import LighthouseProfile
from extraction.templates.masterchain import MasterchainProfile
from extraction.templates.sber import SberProfile
from extraction.templates.spbexchange import SpbexchangeProfile
from extraction.templates.tokeon import TokeonProfile, TokeonSpecialProfile
from extraction.templates.uralsib import UralsibProfile
from extraction.templates.vtb import VtbProfile
from extraction.templates.vtbcapital import VtbcapitalProfile

#: Профили по машинному имени шаблона (его возвращает ``detect_template``).
PROFILE_CLASSES: Final[Mapping[str, type[BaseTermsProfile]]] = MappingProxyType(
    {
        CfahubProfile.name: CfahubProfile,
        TokeonProfile.name: TokeonProfile,
        TokeonSpecialProfile.name: TokeonSpecialProfile,
        SpbexchangeProfile.name: SpbexchangeProfile,
        VtbProfile.name: VtbProfile,
        AtomyzeProfile.name: AtomyzeProfile,
        UralsibProfile.name: UralsibProfile,
        VtbcapitalProfile.name: VtbcapitalProfile,
        LighthouseProfile.name: LighthouseProfile,
        SberProfile.name: SberProfile,
        AtokenProfile.name: AtokenProfile,
        GazprombankProfile.name: GazprombankProfile,
        MasterchainProfile.name: MasterchainProfile,
        EfbankProfile.name: EfbankProfile,
    }
)

#: ОИС (``dfa_issues.ois_name``) → профиль площадки по умолчанию.
OIS_PROFILE_CLASSES: Final[Mapping[str, type[BaseTermsProfile]]] = MappingProxyType(
    {
        "Токеон": TokeonProfile,
        "ЦФА Хаб": CfahubProfile,
        "СПБ Биржа": SpbexchangeProfile,
        "ВТБ": VtbProfile,
        "Атомайз": AtomyzeProfile,
        "Банк Уралсиб": UralsibProfile,
        "ВТБ Капитал Трейдинг": VtbcapitalProfile,
        "Лайтхаус": LighthouseProfile,
        "Сбер (Цифровые активы)": SberProfile,
        "А-Токен (Альфа-Банк)": AtokenProfile,
        "Газпромбанк": GazprombankProfile,
        "Мастерчейн": MasterchainProfile,
        "Еврофинанс Моснарбанк": EfbankProfile,
        "Спутник ЦФА": BaseTermsProfile,
    }
)

#: Шаблоны, которые принадлежат площадке: детектор документа точнее площадки.
OIS_TEMPLATES: Final[Mapping[str, frozenset[str]]] = MappingProxyType(
    {
        "Токеон": frozenset({TokeonProfile.name, TokeonSpecialProfile.name}),
        "ЦФА Хаб": frozenset({CfahubProfile.name}),
        "СПБ Биржа": frozenset({SpbexchangeProfile.name}),
        "ВТБ": frozenset({VtbProfile.name}),
        "Атомайз": frozenset({AtomyzeProfile.name}),
        "Банк Уралсиб": frozenset({UralsibProfile.name}),
        "ВТБ Капитал Трейдинг": frozenset({VtbcapitalProfile.name}),
        "Лайтхаус": frozenset({LighthouseProfile.name}),
        "Сбер (Цифровые активы)": frozenset({SberProfile.name}),
        "А-Токен (Альфа-Банк)": frozenset({AtokenProfile.name}),
        "Газпромбанк": frozenset({GazprombankProfile.name}),
        "Мастерчейн": frozenset({MasterchainProfile.name}),
        "Еврофинанс Моснарбанк": frozenset({EfbankProfile.name}),
        "Спутник ЦФА": frozenset(),
    }
)

#: Слаги площадок (CLI ``--source``) → ``ois_name`` в БД.
SLUG_TO_OIS_NAME: Final[Mapping[str, str]] = MappingProxyType(
    {
        "tokeon": "Токеон",
        "cfahub": "ЦФА Хаб",
        "spbexchange": "СПБ Биржа",
        "vtb": "ВТБ",
        "atomyze": "Атомайз",
        "uralsib": "Банк Уралсиб",
        "vtbcapital": "ВТБ Капитал Трейдинг",
        "lighthouse": "Лайтхаус",
        "mrz": "МРЦ",
        "madrigal": "Мадригал ОИС",
        "sber": "Сбер (Цифровые активы)",
        "atoken": "А-Токен (Альфа-Банк)",
        "gazprombank": "Газпромбанк",
        "rostatus": "СТАТУС",
        "masterchain": "Мастерчейн",
        "efbank": "Еврофинанс Моснарбанк",
        "sputnik": "Спутник ЦФА",
    }
)


def resolve_profile_class(ois_name: str | None, template: str) -> type[BaseTermsProfile] | None:
    """Выбрать класс профиля: площадка ОИС + распознанный шаблон документа.

    Приоритет — шаблон документа, если он принадлежит той же площадке (иначе
    «Специальные условия» Токеона потеряли бы своё правило даты размещения).
    Если шаблон не распознан и площадка неизвестна — ``None`` (общий профиль).
    """
    platform = OIS_PROFILE_CLASSES.get(ois_name) if ois_name else None
    if platform is not None and template in OIS_TEMPLATES.get(ois_name or "", frozenset()):
        return PROFILE_CLASSES.get(template, platform)
    if platform is not None:
        return platform
    return PROFILE_CLASSES.get(template)


def ois_names_for_slugs(slugs: str) -> tuple[str, ...]:
    """Перевести ``--source spbexchange,vtb`` в имена ОИС (неизвестный слаг — ошибка)."""
    names: list[str] = []
    for raw in slugs.split(","):
        slug = raw.strip().lower()
        if not slug:
            continue
        name = SLUG_TO_OIS_NAME.get(slug)
        if name is None:
            msg = f"Неизвестная площадка «{slug}». Доступно: {', '.join(sorted(SLUG_TO_OIS_NAME))}"
            raise ValueError(msg)
        names.append(name)
    return tuple(names)


__all__ = [
    "OIS_PROFILE_CLASSES",
    "OIS_TEMPLATES",
    "PROFILE_CLASSES",
    "SLUG_TO_OIS_NAME",
    "AtokenProfile",
    "AtomyzeProfile",
    "BaseTermsProfile",
    "CfahubProfile",
    "EfbankProfile",
    "GazprombankProfile",
    "LighthouseProfile",
    "MasterchainProfile",
    "SberProfile",
    "SpbexchangeProfile",
    "TemplateProfile",
    "TokeonProfile",
    "TokeonSpecialProfile",
    "UralsibProfile",
    "VtbProfile",
    "VtbcapitalProfile",
    "ois_names_for_slugs",
    "resolve_profile_class",
]
