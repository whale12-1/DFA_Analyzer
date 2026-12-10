"""Коннектор ЕГРЮЛ ФНС (`egrul.nalog.ru`): ИНН организации по ОГРН.

Зачем нужен отдельный источник, если есть ГИР БО: поиск ГИР БО
(`/advanced-search/organizations/search`) ищет организацию **по ИНН или
названию**, но не по ОГРН — а в PDF «Решений о выпуске» часто есть только ОГРН.
ЕГРЮЛ отдаёт официальную выписку по ОГРН без капчи и без ключей API, поэтому
связка «ГИР БО (отчётность) + ЕГРЮЛ (ИНН)» закрывает сопоставление целиком.

Протокол (проверен на живом источнике 10.12.2026):

1. ``POST https://egrul.nalog.ru/`` с телом ``query=<ОГРН>``
   (``application/x-www-form-urlencoded``) → ``{"t": "<token>"}``;
2. ``GET https://egrul.nalog.ru/search-result/<token>`` →
   ``{"rows": [{"i": "<ИНН>", "o": "<ОГРН>", "n": "<наименование>"}]}``.

Слой — `ingestion`: коннектор не пишет в БД, только разбирает ответ и сохраняет
снимок в контур Raw (это делает вызывающий код).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import structlog

from domain.inn import InvalidInnError, validate_inn
from ingestion.http import MarketHttpClient

logger = structlog.get_logger(__name__)

#: Источник в `raw_documents.source`.
SOURCE_EGRUL = "egrul"
EGRUL_URL = "https://egrul.nalog.ru/"
EGRUL_RESULT_URL = "https://egrul.nalog.ru/search-result/{token}"
#: Официальная форма запроса выписки (параметр есть в веб-форме ФНС).
EGRUL_FORM = "query={query}&vyp3Check=1"


class EgrulParseError(ValueError):
    """Ответ ЕГРЮЛ не соответствует ожидаемой структуре."""


@dataclass(frozen=True, slots=True)
class EgrulOrganization:
    """Организация из выписки ЕГРЮЛ."""

    inn: str
    ogrn: str
    name: str | None


def parse_search_result(
    payload: object, *, ogrn: str | None = None
) -> tuple[EgrulOrganization, ...]:
    """Разобрать выписку ЕГРЮЛ; при заданном ``ogrn`` — только точное совпадение.

    :raises EgrulParseError: если в ответе нет массива ``rows``.
    """
    if not isinstance(payload, Mapping):
        msg = f"Ожидался объект ЕГРЮЛ, получено {type(payload).__name__}"
        raise EgrulParseError(msg)
    rows = payload.get("rows")
    if rows is None:
        # ЕГРЮЛ возвращает `{"rows": []}` для «не найдено»; отсутствие ключа —
        # признак другого ответа (ошибка формы, антибот-заглушка).
        msg = "В ответе ЕГРЮЛ нет массива `rows`"
        raise EgrulParseError(msg)
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        msg = "Поле `rows` ЕГРЮЛ не является массивом"
        raise EgrulParseError(msg)

    organizations: list[EgrulOrganization] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        raw_inn = row.get("i")
        row_ogrn = row.get("o")
        if not isinstance(raw_inn, str) or not isinstance(row_ogrn, str):
            continue
        if ogrn is not None and row_ogrn != ogrn:
            continue
        try:
            inn = validate_inn(raw_inn)
        except InvalidInnError:
            logger.warning("egrul_invalid_inn", ogrn=row_ogrn, inn=raw_inn)
            continue
        name = row.get("n")
        short_name = row.get("c")
        organizations.append(
            EgrulOrganization(
                inn=inn,
                ogrn=row_ogrn,
                name=(short_name if isinstance(short_name, str) and short_name else None)
                or (name if isinstance(name, str) and name else None),
            )
        )
    return tuple(organizations)


async def lookup_by_ogrn(
    client: MarketHttpClient,
    *,
    ogrn: str,
) -> tuple[EgrulOrganization | None, Any]:
    """Найти организацию по ОГРН в ЕГРЮЛ (два запроса: токен + результат).

    :returns: найденная организация (или ``None``) и сырой ответ выписки.
    :raises EgrulParseError: если источник не выдал токен или вернул не JSON.
    """
    answer = await client.post_text(
        EGRUL_URL,
        content=EGRUL_FORM.format(query=ogrn),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        token_payload = json.loads(answer)
    except json.JSONDecodeError as exc:
        msg = "ЕГРЮЛ вернул не JSON на запрос выписки"
        raise EgrulParseError(msg) from exc
    token = token_payload.get("t") if isinstance(token_payload, Mapping) else None
    if not isinstance(token, str) or not token:
        msg = f"ЕГРЮЛ не выдал токен выписки по ОГРН {ogrn}"
        raise EgrulParseError(msg)

    document = json.loads(await client.get_text(EGRUL_RESULT_URL.format(token=token)))
    organizations = parse_search_result(document, ogrn=ogrn)
    if not organizations:
        logger.info("egrul_organization_not_found", ogrn=ogrn)
        return None, document
    return organizations[0], document


__all__ = [
    "EGRUL_RESULT_URL",
    "EGRUL_URL",
    "SOURCE_EGRUL",
    "EgrulOrganization",
    "EgrulParseError",
    "lookup_by_ogrn",
    "parse_search_result",
]
