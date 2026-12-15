"""Тесты транслитерации латиницы в матчере эмитентов (этап 7.2).

Латинские бренды в анонсах Telegram/Cbonds (`Termoland`) должны стабильно
сопоставляться с русскими записями `issuers` (`ООО "УК "ТЕРМОЛЭНД"`), но
короткие токены/аббревиатуры (`TB`, `AB`, `МТС`) не должны давать ложных
совпадений.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from domain.names import (
    company_names_match,
    normalize_company_name,
    transliteration_variants,
)
from domain.upcoming import (
    IssuerCandidate,
    match_issuer,
    parse_announcement,
)

NOW = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
PUBLISHED = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def test_transliteration_variants_for_termoland() -> None:
    variants = transliteration_variants("Termoland")

    assert "термолэнд" in variants
    assert "термоленд" in variants
    assert "термоланд" in variants


def test_termoland_matches_russian_uk_termolend() -> None:
    assert normalize_company_name('ООО "УК "ТЕРМОЛЭНД"') == "термолэнд"
    assert company_names_match("Termoland", 'ООО "УК "ТЕРМОЛЭНД"') is True
    assert company_names_match('ООО "УК "ТЕРМОЛЭНД"', "Termoland") is True
    assert company_names_match("Termoland", "ООО «УК «Термоленд»") is True


def test_short_tokens_and_abbreviations_do_not_match_falsely() -> None:
    assert company_names_match("TB", "ТБ") is False
    assert company_names_match("AB", "АБ") is False
    # Существующее правило точности сохраняется: один короткий/общий токен
    # не связывает разные юрлица.
    assert company_names_match("МТС", "МТС Банк") is False
    assert company_names_match("Газпром", "Газпром нефть") is False


def test_match_issuer_matches_termoland_post() -> None:
    text = (
        "Termoland снова выходит на рынок ЦФА. "
        "22,5 % годовых, сбор заявок на платформе А-Токен — "
        "с 27 ноября, 10:00 МСК, до 2 декабря, 15:00 МСК."
    )
    parsed = parse_announcement(text, published_at=PUBLISHED, now=NOW)
    assert parsed is not None
    assert parsed.issuer_name_raw == "Termoland"
    candidates = [
        IssuerCandidate(id=1, inn="7707083893", name="ПАО Сбербанк"),
        IssuerCandidate(id=3, inn="9719007379", name='ООО "УК "ТЕРМОЛЭНД"'),
    ]

    match = match_issuer(parsed, text=text, candidates=candidates)

    assert match is not None
    assert match.issuer.id == 3
    assert match.confidence >= Decimal("0.750")
