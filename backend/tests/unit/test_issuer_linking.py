"""Тесты привязки выпусков к эмитентам по наименованию (чистые функции)."""

from __future__ import annotations

from ingestion.issuer_linking import IssuerRef, find_issuer_ref, issuer_names

VTB = IssuerRef(inn="7702070139", name="БАНК ВТБ (ПАО)", short_name="Банк ВТБ")
MTS = IssuerRef(
    inn="7702045051",
    name='Публичное акционерное общество "МТС-Банк"',
    short_name="МТС Банк",
)


def test_find_issuer_ref_matches_full_and_short_name() -> None:
    found, candidates = find_issuer_ref('ПАО "Банк ВТБ"', [VTB, MTS])
    assert candidates == 1
    assert found is not None
    assert found.inn == "7702070139"

    found, candidates = find_issuer_ref('ПАО "МТС-Банк"', [VTB, MTS])
    assert candidates == 1
    assert found is not None
    assert found.inn == "7702045051"


def test_find_issuer_ref_reports_no_match() -> None:
    found, candidates = find_issuer_ref(
        "Общество с ограниченной ответственностью «Цифровые активы»", [VTB, MTS]
    )
    assert found is None
    assert candidates == 0


def test_find_issuer_ref_is_ambiguous_with_two_candidates() -> None:
    first = IssuerRef(inn="7714835008", name='ООО "ГЛОБАЛ ФАКТОРИНГ НЕТВОРК РУС"', short_name=None)
    second = IssuerRef(inn="7708683999", name='ООО "ГЛОБАЛ ФАКТОРИНГ НЕТВОРК РУС"', short_name=None)
    found, candidates = find_issuer_ref('ООО "ГЛОБАЛ ФАКТОРИНГ НЕТВОРК РУС"', [first, second])
    assert found is None
    assert candidates == 2


def test_issuer_names_skips_blank_and_deduplicates() -> None:
    assert issuer_names(IssuerRef(inn="1", name="ПАО «Газпром»", short_name="  ")) == (
        "ПАО «Газпром»",
    )
    assert issuer_names(IssuerRef(inn="2", name="ПАО «Газпром»", short_name="Газпром")) == (
        "ПАО «Газпром»",
        "Газпром",
    )
