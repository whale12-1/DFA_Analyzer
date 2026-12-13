"""Юнит-тесты домена ИИ-аудита отчётов эмитента (`domain.audit`, этап 5.2).

Проверяются свойства, а не «красивые» тексты: детерминированная вырезка
целевых разделов с ограничением размера, строгая схема ответа LLM, сверка
цитат по тексту (придуманная цитата помечается, а не выдаётся за факт) и
детерминированный fallback.
"""

from __future__ import annotations

import json

import pytest

from domain.audit import (
    MAX_AUDIT_ITEM_CHARS,
    MAX_FRAGMENT_CHARS,
    SECTION_KINDS,
    AuditReportError,
    ExtractedFragment,
    audit_content_from_payload,
    build_audit_messages,
    build_fallback_audit,
    extract_risk_fragments,
    parse_llm_audit,
)

REPORT_PAGES: tuple[tuple[int, str], ...] = (
    (
        1,
        "Аудиторское заключение. По нашему мнению, отчётность отражает достоверно "
        "во всех существенных аспектах. Мнение аудитора немодифицированное.",
    ),
    (
        2,
        "Кредиты и займы. По кредитному договору № 12 действует ковенант: "
        "отношение долга к EBITDA не более 3.0. Проценты к уплате составили 12 млн руб.",
    ),
    (
        3,
        "Связанные стороны. Сделки со связанными сторонами: займы от аффилированных "
        "лиц на 50 млн руб. под 10% годовых.",
    ),
    (
        4,
        "Поручительства. Общество выдало поручительство по кредиту дочерней компании "
        "на 100 млн руб.; судебных исков нет.",
    ),
    (
        5,
        "События после отчётной даты. После отчётной даты заключён кредитный договор "
        "на 200 млн руб. для пополнения оборотных средств.",
    ),
    (
        6,
        "Непрерывность деятельности. Имеется существенная неопределённость в отношении "
        "непрерывности деятельности общества.",
    ),
    (
        7,
        "Общие сведения. Основной вид деятельности — производство электрооборудования; "
        "численность сотрудников 120 человек.",
    ),
)


def _fragments() -> tuple[ExtractedFragment, ...]:
    """Фрагменты, вырезанные из тестового отчёта."""
    return extract_risk_fragments(REPORT_PAGES)


def test_extract_risk_fragments_selects_target_sections() -> None:
    """Вырезаются все целевые разделы, нерелевантный блок отбрасывается."""
    fragments = _fragments()
    kinds = [fragment.kind for fragment in fragments]

    assert kinds == [
        "audit_opinion",
        "going_concern",
        "debt",
        "related_parties",
        "contingent_liabilities",
        "subsequent_events",
    ]
    assert all(fragment.kind in SECTION_KINDS for fragment in fragments)
    assert all(len(fragment.text) <= MAX_FRAGMENT_CHARS for fragment in fragments)
    assert all(1 <= fragment.page <= 7 for fragment in fragments)
    assert not any("численность сотрудников" in fragment.text for fragment in fragments)


def test_extract_risk_fragments_is_deterministic_and_budgeted() -> None:
    """Повторная вырезка идентична, а общий бюджет символов соблюдается."""
    first = _fragments()
    second = _fragments()

    assert first == second
    tiny = extract_risk_fragments(REPORT_PAGES, max_total_chars=120, max_fragments=2)
    assert len(tiny) <= 2
    assert sum(len(fragment.text) for fragment in tiny) <= 120


def test_parse_llm_audit_verifies_quotes_and_marks_invented_ones() -> None:
    """Цитата из текста подтверждается, придуманная — помечается явно."""
    payload = {
        "risk_level": "medium",
        "summary": "В отчёте есть ковенант по кредиту, аудиторское заключение без оговорок.",
        "red_flags": [
            {
                "text": "Ковенант по кредитному договору",
                "quote": "действует ковенант",
                "source_section": "debt",
                "page": 2,
            },
            {
                "text": "Придуманный риск",
                "quote": "этой цитаты точно нет в отчёте",
                "page": 9,
            },
            "флаг без цитаты",
        ],
        "related_party_notes": ["Сделки со связанными сторонами раскрыты"],
        "contingent_liabilities_notes": [],
        "audit_opinion_notes": ["Мнение немодифицированное"],
    }
    content = parse_llm_audit(json.dumps(payload, ensure_ascii=False), fragments=_fragments())

    assert content.risk_level == "medium"
    assert len(content.red_flags) == 3
    verified, invented, no_quote = content.red_flags
    assert verified.quote_verified is True
    assert verified.page == 2
    assert verified.source_section == "debt"
    assert invented.quote_verified is False
    assert invented.note is not None and "не найдена" in invented.note
    assert no_quote.quote is None
    assert no_quote.note == "цитата не приведена"
    assert content.related_party_notes == ("Сделки со связанными сторонами раскрыты",)
    assert content.audit_opinion_notes == ("Мнение немодифицированное",)


def test_parse_llm_audit_rejects_broken_json_and_unknown_level_becomes_unknown() -> None:
    """Битый JSON — ошибка схемы; неизвестный risk_level нормализуется в unknown."""
    with pytest.raises(AuditReportError):
        parse_llm_audit("не json", fragments=_fragments())

    payload = {
        "risk_level": "критический",
        "summary": "Резюме аудита.",
        "red_flags": [],
        "related_party_notes": [],
        "contingent_liabilities_notes": [],
        "audit_opinion_notes": [],
    }
    content = parse_llm_audit(json.dumps(payload, ensure_ascii=False), fragments=_fragments())
    assert content.risk_level == "unknown"
    assert all(len(note) <= MAX_AUDIT_ITEM_CHARS for note in content.related_party_notes)


def test_audit_content_roundtrip_preserves_quote_verification() -> None:
    """Кэш (`to_payload` → `audit_content_from_payload`) сохраняет отметку цитаты."""
    payload = {
        "risk_level": "high",
        "summary": "Есть существенная неопределённость непрерывности деятельности.",
        "red_flags": [
            {
                "text": "Неопределённость непрерывности",
                "quote": "существенная неопределённость",
                "source_section": "going_concern",
                "page": 6,
            }
        ],
        "related_party_notes": [],
        "contingent_liabilities_notes": [],
        "audit_opinion_notes": [],
    }
    content = parse_llm_audit(json.dumps(payload, ensure_ascii=False), fragments=_fragments())
    restored = audit_content_from_payload(content.to_payload())

    assert restored == content
    assert restored.red_flags[0].quote_verified is True
    assert restored.red_flags[0].page == 6


def test_fallback_audit_is_deterministic_and_finds_quotes() -> None:
    """Fallback находит признаки риска по правилам и подтверждает цитаты текстом."""
    fragments = _fragments()
    first = build_fallback_audit(fragments, reason="Ollama недоступна")
    second = build_fallback_audit(fragments, reason="Ollama недоступна")

    assert first == second
    assert first.risk_level == "medium"
    assert first.red_flags
    assert all(flag.quote_verified for flag in first.red_flags)
    assert any("непрерывност" in (flag.quote or "").casefold() for flag in first.red_flags)
    assert "Ollama недоступна" in first.summary

    empty = build_fallback_audit((), reason="нет фрагментов")
    assert empty.risk_level == "unknown"
    assert empty.red_flags == ()


def test_build_audit_messages_contains_sections_and_fragments() -> None:
    """Промпт аудита перечисляет схему и передаёт только вырезанные фрагменты."""
    fragments = _fragments()
    messages = build_audit_messages(
        issuer_name="ООО «Тестовый эмитент»",
        issuer_inn="7701234567",
        period_key="2025",
        fragments=fragments,
    )

    assert [item["role"] for item in messages] == ["system", "user"]
    system = messages[0]["content"]
    assert '"risk_level"' in system
    assert "quote" in system
    assert "Дебиторская задолженность" in system
    user = messages[1]["content"]
    assert "ООО «Тестовый эмитент»" in user
    assert "2025" in user
    assert fragments[0].text in user
