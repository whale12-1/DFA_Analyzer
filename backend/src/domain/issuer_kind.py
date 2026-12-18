"""Тип эмитента: ``bank`` / ``spv`` / ``leasing`` / ``corporate`` (чистый домен).

Зачем модуль: «промышленные» пороги долг/капитал, долг/выручка, дебиторка и
объём ЦФА к капиталу применимы только к обычному корпоративному балансу.
У банка отчётность по форме Банка России, у SPV капитал символический, а
выручки может не быть вовсе, у лизинговой компании долг и дебиторка — это её
бизнес-модель. Без явной классификации такие эмитенты получают ``high`` за
формальное срабатывание порогов, не имеющих к ним отношения.

Классификация детерминированная и объяснимая:

1. **явное переопределение** (``override``) — приоритет выше любых правил;
2. **справочник ИНН** известных банков, лизинговых и SPV-структур;
3. **название / краткое наименование**: «лизинг», «банк»/«НКО»/«КИБ»,
   «Финанс»/«Капитал»/«SPV»/«ипотечный агент»;
4. иначе — ``corporate``.

Модуль не знает ни про ORM, ни про API: на вход приходят ИНН и название.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

__all__ = [
    "BANK_INNS",
    "ISSUER_KIND_LABELS",
    "LEASING_INNS",
    "SPV_INNS",
    "IssuerKind",
    "IssuerKindClassification",
    "classify_issuer",
    "issuer_kind",
    "parse_issuer_kind",
]


class IssuerKind(StrEnum):
    """Тип эмитента для выбора применимых порогов скоринга."""

    BANK = "bank"
    SPV = "spv"
    LEASING = "leasing"
    CORPORATE = "corporate"


#: Человекочитаемые названия типа эмитента (для объяснимых факторов).
ISSUER_KIND_LABELS: Final[dict[IssuerKind, str]] = {
    IssuerKind.BANK: "банк / кредитная организация",
    IssuerKind.SPV: "SPV / структура фондирования",
    IssuerKind.LEASING: "лизинговая компания",
    IssuerKind.CORPORATE: "корпоративный эмитент",
}

#: Справочник ИНН кредитных организаций (уточняет классификацию по названию).
BANK_INNS: Final[frozenset[str]] = frozenset(
    {
        "0274062111",  # ПАО «БАНК УРАЛСИБ»
        "1653001805",  # АКБ «АК БАРС»
        "4346013603",  # АО КБ «ХЛЫНОВ»
        "4401116480",  # ПАО «Совкомбанк»
        "7702045051",  # ПАО «МТС-Банк»
        "7702070139",  # БАНК ВТБ (ПАО)
        "7703115760",  # АО АКБ «МОСНАРБАНК»
        "7707083893",  # ПАО Сбербанк
        "7708397772",  # АО «Экспобанк»
        "7709129705",  # ПАО «ТРАНСКАПИТАЛБАНК»
        "7710048970",  # АО «СБЕРБАНК КИБ»
        "7710140679",  # АО «ТБанк»
        "7736153344",  # АО «Всероссийский банк развития регионов»
        "7831000122",  # АО «Акционерный Банк «РОССИЯ»»
    }
)

#: Справочник ИНН лизинговых компаний.
LEASING_INNS: Final[frozenset[str]] = frozenset(
    {
        "6164218952",  # ООО «МСБ-Лизинг»
        "7720261827",  # АО «Государственная транспортная лизинговая компания»
        "7802131219",  # ООО «ИНТЕРЛИЗИНГ»
        "7826705374",  # ООО «Балтийский лизинг»
    }
)

#: Справочник ИНН SPV / структур фондирования.
SPV_INNS: Final[frozenset[str]] = frozenset(
    {
        "6949003359",  # ООО «ОЗОН КАПИТАЛ»
        "7705619586",  # АО «Эталон-Финанс»
        "9706046074",  # ООО «ГПБ Финанс»
    }
)

_LEASING_NAME_RE: Final = re.compile(r"лизинг", re.IGNORECASE)
#: «банк» в конце слова покрывает «МТС-Банк», «Сбербанк», «Совкомбанк»;
#: «АКБ» и «АО/ПАО/ООО КБ» — коммерческие банки (но не «АО "КБ ..."» в кавычках).
#: Бренд «ВТБ» сам по себе НЕ признак банка (иначе «ООО ВТБ ЦИФРОВЫЕ ПРОДУКТЫ»
#: ложно попадает в банки); сам Банк ВТБ (7702070139) закреплён в BANK_INNS.
_BANK_NAME_RE: Final = re.compile(
    r"(банк\b|\bаб\b|\bакб\b|\b(?:ао|пао|ооо)\s+кб\b|\bнко\b|\bкиб\b)",
    re.IGNORECASE,
)
#: Дочерние структуры банка и некоммерческие фонды — не кредитная организация
#: (страхование, товарный бизнес, факторинг, фонды). Отрицательный просмотр
#: ``(?!банк)`` не ломает слитные названия банков («ТРАНСКАПИТАЛБАНК»), а границы
#: ``\bфонд\b`` не задевают «Фондсервисбанк».
_NON_BANK_NAME_RE: Final = re.compile(
    r"(товарн|факторинг|страхован|лизинг|капитал(?!банк)|финанс(?!банк)|\bфонд\b)",
    re.IGNORECASE,
)
_SPV_NAME_RE: Final = re.compile(
    r"(\bspv\b|\bспв\b|спец\.?\s*депозитар|ипотечный\s+агент|\bфинанс\b|\bкапитал\b)",
    re.IGNORECASE,
)
#: Холдинги и управляющие компании — корпоративный эмитент, а не SPV.
_HOLDING_NAME_RE: Final = re.compile(
    r"(корпорац|холдинг|управляющ|инвестиц|страхован)", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class IssuerKindClassification:
    """Результат классификации: тип эмитента и объяснение правила."""

    kind: IssuerKind
    reason: str


def parse_issuer_kind(value: IssuerKind | str | None) -> IssuerKind | None:
    """Разобрать явное переопределение типа эмитента.

    ``None`` и пустая строка → ``None`` (переопределения нет). Неизвестное
    значение — ошибка домена (:class:`ValueError`): молча подменять тип
    эмитента на ``corporate`` нельзя.
    """
    if value is None:
        return None
    if isinstance(value, IssuerKind):
        return value
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    try:
        return IssuerKind(cleaned)
    except ValueError as exc:
        allowed = ", ".join(kind.value for kind in IssuerKind)
        msg = f"issuer_kind: неизвестный тип эмитента {value!r} (допустимо: {allowed})"
        raise ValueError(msg) from exc


def _join_names(name: str, short_name: str | None) -> str:
    """Название и краткое наименование одной строкой для поиска признаков."""
    return f"{name} {short_name or ''}".strip()


def classify_issuer(
    *,
    inn: str | None = None,
    name: str = "",
    short_name: str | None = None,
    override: IssuerKind | str | None = None,
) -> IssuerKindClassification:
    """Определить тип эмитента по переопределению, ИНН и названию.

    :param inn: ИНН эмитента (может отсутствовать);
    :param name: полное наименование;
    :param short_name: краткое наименование (необязательно);
    :param override: явное переопределение типа эмитента;
    :returns: тип и человекочитаемое объяснение, почему он выбран.
    """
    explicit = parse_issuer_kind(override)
    if explicit is not None:
        return IssuerKindClassification(explicit, f"тип задан явно: {explicit.value}")

    normalized_inn = (inn or "").strip()
    if normalized_inn:
        if normalized_inn in BANK_INNS:
            return IssuerKindClassification(
                IssuerKind.BANK, f"ИНН {normalized_inn} в справочнике кредитных организаций"
            )
        if normalized_inn in LEASING_INNS:
            return IssuerKindClassification(
                IssuerKind.LEASING, f"ИНН {normalized_inn} в справочнике лизинговых компаний"
            )
        if normalized_inn in SPV_INNS:
            return IssuerKindClassification(
                IssuerKind.SPV, f"ИНН {normalized_inn} в справочнике SPV / структур фондирования"
            )

    haystack = _join_names(name, short_name)
    if _LEASING_NAME_RE.search(haystack):
        return IssuerKindClassification(
            IssuerKind.LEASING, "наименование указывает на лизинговую компанию"
        )
    if _BANK_NAME_RE.search(haystack) and not _NON_BANK_NAME_RE.search(haystack):
        return IssuerKindClassification(
            IssuerKind.BANK, "наименование указывает на банк / кредитную организацию"
        )
    if _SPV_NAME_RE.search(haystack) and not _HOLDING_NAME_RE.search(haystack):
        return IssuerKindClassification(
            IssuerKind.SPV, "наименование указывает на SPV / структуру фондирования"
        )
    return IssuerKindClassification(
        IssuerKind.CORPORATE, "признаков банка, SPV или лизинга в названии и ИНН нет"
    )


def issuer_kind(
    *,
    inn: str | None = None,
    name: str = "",
    short_name: str | None = None,
    override: IssuerKind | str | None = None,
) -> IssuerKind:
    """Короткая форма :func:`classify_issuer` — только тип эмитента."""
    return classify_issuer(inn=inn, name=name, short_name=short_name, override=override).kind
