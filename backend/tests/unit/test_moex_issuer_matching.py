"""Тесты сопоставления эмитентов ОИС с ИНН по индексу MOEX ISS.

Проверяется три вещи:

1. правила сравнения наименований (`domain.names`) — консервативные, без ложных
   связей;
2. разбор выгрузки доски TQCB и поиска ISS (поле ``emitent_inn``);
3. выбор ИНН при нескольких кандидатах (точное совпадение названия побеждает).
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest

from domain.names import company_names_match, normalize_company_name
from ingestion.http import MarketHttpClient
from ingestion.moex import (
    board_securities_url,
    parse_board_securities,
    parse_securities_search,
    resolve_issuer_inn,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("ПАО «Северсталь»", 'Публичное акционерное общество "Северсталь"', True),
        ("МТС Банк", 'Публичное акционерное общество "МТС-Банк"', True),
        ("АБ «РОССИЯ»", 'Акционерное общество "Акционерный Банк "РОССИЯ""', True),
        (
            "АО «ГТЛК»",
            'Акционерное общество "Государственная транспортная лизинговая компания"',
            True,
        ),
        (
            "ПАО АФК «Система»",
            'Публичное акционерное общество "Акционерная финансовая корпорация "Система"',
            True,
        ),
        ("Совкомбанк", 'Публичное акционерное общество "Совкомбанк"', True),
        ("Совкомбанк", 'Общество с ограниченной ответственностью "Совкомбанк Лизинг"', False),
        ("МТС", 'Публичное акционерное общество "МТС-Банк"', False),
        ("Газпром", 'Публичное акционерное общество "Газпром нефть"', False),
        ("", "ПАО «Северсталь»", False),
    ],
)
def test_company_names_match(left: str, right: str, expected: bool) -> None:
    assert company_names_match(left, right) is expected


def test_normalize_company_name_strips_legal_form_and_punctuation() -> None:
    assert normalize_company_name("ПАО «ГМК «Норильский никель»") == "гмк норильский никель"
    assert normalize_company_name('ООО "Ритейл Факторинг"') == "ритейл факторинг"


def test_parse_securities_search_reads_emitent_title() -> None:
    payload = json.loads((FIXTURES / "moex_securities_search.json").read_text(encoding="utf-8"))

    refs = parse_securities_search(payload)

    traded = next(ref for ref in refs if ref.secid == "RU000A10FPA5")
    assert traded.emitent_inn == "3528000597"
    assert traded.emitent_title is not None
    assert "Северсталь" in traded.emitent_title


def test_parse_board_securities_reads_maturity() -> None:
    payload = {
        "securities": {
            "columns": ["SECID", "BOARDID", "SHORTNAME", "MATDATE"],
            "data": [
                ["RU000A10FPA5", "TQCB", "ССтал2Р-01", "2028-07-06"],
                ["GAZP10", "TQCB", "Газпром10", "0000-00-00"],
                ["", "TQCB", "мусор", "2028-01-01"],
            ],
        }
    }

    bonds = parse_board_securities(payload)

    assert [bond.secid for bond in bonds] == ["RU000A10FPA5", "GAZP10"]
    assert bonds[0].board_id == "TQCB"
    assert bonds[0].maturity_date == date(2028, 7, 6)
    assert bonds[1].maturity_date is None


def test_board_securities_url_points_to_board_endpoint() -> None:
    url, params = board_securities_url(board_id="TQCB", start=100, limit=50)

    assert url.endswith("/boards/TQCB/securities.json")
    assert params["start"] == "100"
    assert params["limit"] == "50"
    assert params["iss.meta"] == "off"


class _StubClient:
    """Заглушка HTTP-клиента: отдаёт заранее подготовленный JSON по запросу."""

    def __init__(self, responses: dict[str, Any]) -> None:
        self._responses = responses

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        _ = (url, headers)
        query = (params or {}).get("q", "")
        payload = self._responses.get(query)
        if payload is None:
            payload = {"securities": {"columns": [], "data": []}}
        return json.dumps(payload)


def _search_payload(rows: list[list[Any]]) -> dict[str, Any]:
    return {
        "securities": {
            "columns": [
                "secid",
                "shortname",
                "name",
                "is_traded",
                "emitent_title",
                "emitent_inn",
                "primary_boardid",
            ],
            "data": rows,
        }
    }


async def test_resolve_issuer_inn_uses_official_index() -> None:
    payload = json.loads((FIXTURES / "moex_securities_search.json").read_text(encoding="utf-8"))
    client = cast(MarketHttpClient, _StubClient({"Северсталь": payload}))

    resolved = await resolve_issuer_inn(client, issuer_name="Северсталь")

    assert resolved is not None
    assert resolved[0] == "3528000597"


async def test_resolve_issuer_inn_prefers_exact_name() -> None:
    payload = _search_payload(
        [
            [
                "RU1",
                "Совкомбанк Лизинг",
                "Совкомбанк Лизинг",
                1,
                'ООО "Совкомбанк Лизинг"',
                "7709780434",
                "TQCB",
            ],
            ["RU2", "Совкомбанк", "Совкомбанк", 1, 'ПАО "Совкомбанк"', "4401116480", "TQCB"],
        ]
    )
    client = cast(MarketHttpClient, _StubClient({"Совкомбанк": payload}))

    resolved = await resolve_issuer_inn(client, issuer_name="Совкомбанк")

    assert resolved is not None
    assert resolved[0] == "4401116480"


async def test_resolve_issuer_inn_rejects_unknown_name() -> None:
    client = cast(MarketHttpClient, _StubClient({}))

    assert await resolve_issuer_inn(client, issuer_name="Неизвестный Эмитент") is None
