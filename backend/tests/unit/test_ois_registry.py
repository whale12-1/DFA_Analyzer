"""Тесты справочника ОИС проекта (этап 7.2).

Каждый подключённый коннектор из `CONNECTOR_TYPES` обязан быть в справочнике
`ingestion.ois.registry`, а новые площадки — с ИНН/ОГРН/URL из
`docs/ois-discovery.md`.
"""

from __future__ import annotations

from ingestion.ois import CONNECTOR_TYPES
from ingestion.ois.registry import (
    OIS_OPERATORS,
    operator_for_ois_name,
    operator_for_slug,
)


def test_every_connector_is_registered_in_directory() -> None:
    registered = {operator.slug for operator in OIS_OPERATORS}

    for connector in CONNECTOR_TYPES:
        assert connector.slug in registered
        operator = operator_for_slug(connector.slug)
        assert operator is not None
        assert operator.ois_name == connector.ois_name
        assert operator.source == connector.source
        assert operator.url.startswith("https://")


def test_gazprombank_and_rostatus_directory_fields() -> None:
    gazprombank = operator_for_slug("gazprombank")
    assert gazprombank is not None
    assert gazprombank.ois_name == "Газпромбанк"
    assert gazprombank.inn == "7744001497"
    assert gazprombank.ogrn == "1027700167110"
    assert gazprombank.url == "https://www.gazprombank.ru/personal/page/cfa/"

    rostatus = operator_for_slug("rostatus")
    assert rostatus is not None
    assert rostatus.ois_name == "СТАТУС"
    assert rostatus.inn == "7707179242"
    assert rostatus.ogrn == "1027700003924"
    assert rostatus.url == "https://www.dfa.rostatus.ru/"

    assert operator_for_ois_name("Газпромбанк") is gazprombank
    assert operator_for_ois_name("СТАТУС") is rostatus
    assert operator_for_ois_name("Нет такого") is None
