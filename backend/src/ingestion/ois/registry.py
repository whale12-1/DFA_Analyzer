"""Справочник подключённых ОИС проекта: ИНН, официальное имя оператора, URL.

Один источник правды для метаданных площадок: слаг коннектора, имя ОИС в
``dfa_issues.ois_name``, идентификатор источника в Raw/`sync_runs`,
официальное наименование оператора из реестра ЦБ РФ, его ИНН/ОГРН и публичный
URL раскрытия. Коннектор обязан быть зарегистрирован здесь (проверяется
тестом): так документация разведки (`docs/ois-discovery.md`) и код не
расходятся.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final


@dataclass(frozen=True, slots=True)
class OisOperator:
    """Оператор информационной системы (ОИС) в справочнике проекта."""

    slug: str
    ois_name: str
    source: str
    operator_name: str
    url: str
    inn: str | None = None
    ogrn: str | None = None


#: Подключённые ОИС (этапы 2Б–7.2). `inn`/`ogrn` — из реестра ЦБ РФ и
#: документов раскрытия; `None` означает «не публикуется в открытых источниках».
OIS_OPERATORS: Final[tuple[OisOperator, ...]] = (
    OisOperator(
        slug="tokeon",
        ois_name="Токеон",
        source="ois_tokeon",
        operator_name="ООО «Токены»",
        url="https://partnerapi.tokeon.ru/dfa",
    ),
    OisOperator(
        slug="cfahub",
        ois_name="ЦФА Хаб",
        source="ois_cfahub",
        operator_name="ООО «Блокчейн Хаб»",
        url="https://cfahub.ru/api/Emission",
    ),
    OisOperator(
        slug="spbexchange",
        ois_name="СПБ Биржа",
        source="ois_spbexchange",
        operator_name="ПАО «СПБ Биржа»",
        url="https://ois.spbexchange.ru/",
        inn="7801268965",
        ogrn="1097800000440",
    ),
    OisOperator(
        slug="vtb",
        ois_name="ВТБ",
        source="ois_vtb",
        operator_name="Банк ВТБ (ПАО)",
        url="https://www.vtb.ru/ir/disclosure/dfa/",
        ogrn="1027739609391",
    ),
    OisOperator(
        slug="atomyze",
        ois_name="Атомайз",
        source="ois_atomyze",
        operator_name="ООО «Атомайз»",
        url="https://atomyze.ru/oper-docs/releases",
        ogrn="1207700427714",
    ),
    OisOperator(
        slug="uralsib",
        ois_name="Банк Уралсиб",
        source="ois_uralsib",
        operator_name="ПАО «Банк Уралсиб»",
        url="https://uralsib.ru/investicii/cfa",
    ),
    OisOperator(
        slug="vtbcapital",
        ois_name="ВТБ Капитал Трейдинг",
        source="ois_vtbcapital",
        operator_name="ООО «ВТБ Капитал Трейдинг»",
        url="https://www.vtbcapital.ru/about/information-disclosure/dfa/",
        ogrn="1107746692822",
    ),
    OisOperator(
        slug="lighthouse",
        ois_name="Лайтхаус",
        source="ois_lighthouse",
        operator_name="ООО «Лайтхаус»",
        url="https://www.cfa.digital/disclosure",
        inn="9723031631",
        ogrn="1177746670089",
    ),
    OisOperator(
        slug="mrz",
        ois_name="МРЦ",
        source="ois_mrz",
        operator_name="АО «Межрегиональный регистраторский центр»",
        url="https://mrz.ru/company/raskrytie-informatsii-o-platforme-tsfa/",
    ),
    OisOperator(
        slug="madrigal",
        ois_name="Мадригал ОИС",
        source="ois_madrigal",
        operator_name="ООО «Мадригал ОИС»",
        url="https://xn----7sbbaof2a0ad6bzbx.xn--p1ai/disclosure",
    ),
    OisOperator(
        slug="sber",
        ois_name="Сбер (Цифровые активы)",
        source="ois_sber",
        operator_name="ПАО Сбербанк",
        url="https://dfa.sber.ru",
        inn="7707083893",
        ogrn="1027700132195",
    ),
    OisOperator(
        slug="atoken",
        ois_name="А-Токен (Альфа-Банк)",
        source="ois_atoken",
        operator_name="АО «Альфа-Банк»",
        url="https://alfabank.ru/corporate/a-token/",
        inn="7728168971",
        ogrn="1027700067328",
    ),
    OisOperator(
        slug="gazprombank",
        ois_name="Газпромбанк",
        source="ois_gazprombank",
        operator_name="«Газпромбанк» (АО)",
        url="https://www.gazprombank.ru/personal/page/cfa/",
        inn="7744001497",
        ogrn="1027700167110",
    ),
    OisOperator(
        slug="rostatus",
        ois_name="СТАТУС",
        source="ois_rostatus",
        operator_name="АО «Регистраторское общество «СТАТУС»",
        url="https://www.dfa.rostatus.ru/",
        inn="7707179242",
        ogrn="1027700003924",
    ),
    OisOperator(
        slug="masterchain",
        ois_name="Мастерчейн",
        source="ois_masterchain",
        operator_name="ООО «Системы распределенного реестра»",
        url="https://www.masterchain.ru/disclosure/resheniya-o-vypuske/",
        inn="9704063885",
        ogrn="1217700216360",
    ),
    OisOperator(
        slug="efbank",
        ois_name="Еврофинанс Моснарбанк",
        source="ois_efbank",
        operator_name="АО АКБ «Еврофинанс Моснарбанк»",
        url="https://efbank.ru/finassets/release_dfa/",
        inn="7703115760",
        ogrn="1027700565970",
    ),
    OisOperator(
        slug="sputnik",
        ois_name="Спутник ЦФА",
        source="ois_sputnik",
        operator_name="ООО «Спутник ЦФА»",
        url="https://sputnik-cfa.ru/",
        inn="9716000248",
        ogrn="1247700609166",
    ),
)

#: Справочник по слагу коннектора.
OIS_OPERATORS_BY_SLUG: Final[Mapping[str, OisOperator]] = MappingProxyType(
    {operator.slug: operator for operator in OIS_OPERATORS}
)


def operator_for_slug(slug: str) -> OisOperator | None:
    """Оператор по слагу коннектора (``None`` — не зарегистрирован)."""
    return OIS_OPERATORS_BY_SLUG.get(slug.strip().lower())


def operator_for_ois_name(ois_name: str) -> OisOperator | None:
    """Оператор по имени ОИС в ``dfa_issues.ois_name``."""
    for operator in OIS_OPERATORS:
        if operator.ois_name == ois_name:
            return operator
    return None


__all__ = [
    "OIS_OPERATORS",
    "OIS_OPERATORS_BY_SLUG",
    "OisOperator",
    "operator_for_ois_name",
    "operator_for_slug",
]
