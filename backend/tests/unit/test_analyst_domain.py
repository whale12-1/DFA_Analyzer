"""Юнит-тесты домена аналитических отчётов (`domain.analyst`).

Проверяются свойства, а не «красивые» тексты: стабильность хэша фактов,
строгая валидация ответа LLM, детерминированность и полнота fallback-отчёта.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from domain.analyst import (
    MAX_CHECKLIST,
    MAX_ITEM_CHARS,
    MAX_PRO_LIST,
    MAX_RED_FLAGS,
    MAX_SUMMARY_CHARS,
    MAX_VERDICT_LABEL,
    MIN_CHECKLIST,
    PROMPT_VERSION,
    VERDICTS,
    AnalystFacts,
    AnalystFinancials,
    AnalystLegalTerms,
    AnalystRating,
    AnalystReportError,
    AnalystSimulation,
    build_fallback_report,
    build_ollama_messages,
    canonical_facts_json,
    compute_facts_hash,
    parse_llm_report,
    verdict_label_for,
)
from domain.types import CouponType, ExtractionStatus, RiskLevel


def _full_facts() -> AnalystFacts:
    """Выпуск с полным набором данных: рейтинг, БФО, симуляция, обеспечение."""
    return AnalystFacts(
        issue_id=42,
        ois_name="Атомайз",
        external_id="ATZ-TEST-01",
        title="Тестовый выпуск ЦФА",
        issuer_name="ООО «Тестовый эмитент»",
        issuer_inn="7701234567",
        extraction_status=ExtractionStatus.COMPLETE,
        nominal=Decimal("1000"),
        coupon_type=CouponType.FIXED,
        maturity_date=date(2027, 1, 20),
        promised_xirr_pct=Decimal("18.50"),
        risk_level=RiskLevel.LOW,
        risk_score=10,
        risk_reasons=("Долговая нагрузка в пределах нормы",),
        rating=AnalystRating(
            agency="acra",
            code="A(RU)",
            outlook="Стабильный",
            grade=5,
            rating_date=date(2026, 6, 1),
        ),
        financials=AnalystFinancials(
            year=2025,
            revenue_rub=Decimal("1000000000"),
            net_margin=Decimal("0.1000"),
            debt_to_revenue=Decimal("0.3000"),
            debt_to_equity=Decimal("0.6000"),
            cash_to_short_term_debt=Decimal("0.5000"),
            revenue_yoy_percent=Decimal("12.50"),
        ),
        legal=AnalystLegalTerms(has_collateral=True),
        simulation=AnalystSimulation(
            expected_xirr_pct=Decimal("18.10"),
            var_95_xirr_pct=Decimal("17.90"),
            default_probability_pct=Decimal("0.45"),
            pd_anchor_source="credit_rating",
            assumed_recovery_rate_pct=Decimal("20.00"),
            drivers=("Кредитный рейтинг A(RU): базовая PD",),
        ),
    )


def _empty_facts() -> AnalystFacts:
    """Выпуск без рейтинга, БФО и симуляции — данные не выдумываются."""
    return AnalystFacts(
        issue_id=7,
        ois_name="ОИС",
        external_id="NO-DATA-1",
        title="Выпуск без данных",
        issuer_name="Эмитент",
        simulation_unavailable_reason="promised_yield_missing: нет метрик",
    )


def test_facts_hash_is_stable_and_canonical() -> None:
    """Хэш не зависит от экспоненты Decimal и меняется вместе с фактами."""
    first = _full_facts()
    second = replace(first, promised_xirr_pct=Decimal("18.5"))
    assert compute_facts_hash(first) == compute_facts_hash(second)
    assert len(compute_facts_hash(first)) == 64

    changed = replace(first, promised_xirr_pct=Decimal("19.00"))
    assert compute_facts_hash(first) != compute_facts_hash(changed)

    payload = canonical_facts_json(first)
    assert '"promised_xirr_pct":"18.5"' in payload
    assert '"ois_name":"Атомайз"' in payload
    assert '"extraction_status":"complete"' in payload


def test_parse_llm_report_accepts_fenced_json_and_normalizes() -> None:
    """```json-обёртка, регистр verdict и пробелы нормализуются, списки усекаются."""
    raw = """```json
    {
      "verdict": "NEUTRAL",
      "verdict_label": "  Риск   соразмерен  доходности доходам ",
      "summary": " Первое предложение.  Второе предложение. ",
      "pros": ["Раз", "Два", "", "Три", "Четыре", "Пять", "Шесть"],
      "red_flags": [],
      "checklist": ["Один", "Два", "Три", "Четыре", "Пять"],
      "extra_key": "игнорируется"
    }
    ```"""
    content = parse_llm_report(raw)

    assert content.verdict in VERDICTS
    assert content.verdict == "neutral"
    assert content.verdict_label.startswith("Риск соразмерен")
    assert len(content.verdict_label) <= MAX_VERDICT_LABEL
    assert content.summary == "Первое предложение. Второе предложение."
    assert len(content.pros) == MAX_PRO_LIST
    assert content.pros[0] == "Раз"
    assert content.red_flags == ()
    assert len(content.checklist) == MAX_CHECKLIST
    assert content.checklist[0] == "Один"


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        ("", "пустой"),
        ("no json here", "не найден JSON"),
        ("{broken", "не найден JSON"),
        ('{"verdict": }', "Некорректный JSON"),
        ('{"verdict": "buy"}', "Недопустимый verdict"),
        (
            '{"verdict": "neutral", "verdict_label": "L", "summary": "S", "pros": [], '
            '"red_flags": [], "checklist": ["a", "b"]}',
            "pros",
        ),
        (
            '{"verdict": "neutral", "verdict_label": "L", "summary": "S", "pros": ["a"], '
            '"red_flags": [], "checklist": ["только один"]}',
            "checklist",
        ),
        (
            '{"verdict": "neutral", "verdict_label": "L", "summary": "S", "pros": ["a"], '
            '"red_flags": "не массив", "checklist": ["a", "b"]}',
            "red_flags",
        ),
    ],
)
def test_parse_llm_report_rejects_invalid(raw: str, fragment: str) -> None:
    """Пустой/битый/невалидный ответ — понятное исключение, а не тихий мусор."""
    with pytest.raises(AnalystReportError) as exc_info:
        parse_llm_report(raw)
    assert fragment in str(exc_info.value)


def test_fallback_report_for_complete_facts_is_attractive_and_deterministic() -> None:
    """Полные данные + низкая PD инвестиционного рейтинга → attractive; отчёт воспроизводим."""
    facts = _full_facts()
    first = build_fallback_report(facts)
    second = build_fallback_report(facts)

    assert first == second
    assert first.verdict == "attractive"
    assert "18.50%" in first.summary
    assert first.verdict_label
    assert 1 <= len(first.pros) <= MAX_PRO_LIST
    assert len(first.red_flags) <= MAX_RED_FLAGS
    assert MIN_CHECKLIST <= len(first.checklist) <= MAX_CHECKLIST
    assert all(len(item) <= MAX_ITEM_CHARS for item in first.pros)


def test_fallback_report_flags_missing_sources() -> None:
    """Нет рейтинга, БФО и симуляции — прямо названо в red_flags, вердикт cautious."""
    report = build_fallback_report(_empty_facts())
    flags = " ".join(report.red_flags)

    assert report.verdict == "cautious"
    assert "рейтинг" in flags
    assert "ГИР БО" in flags
    assert "Монте-Карло" in flags
    assert 1 <= len(report.pros) <= MAX_PRO_LIST
    assert MIN_CHECKLIST <= len(report.checklist) <= MAX_CHECKLIST
    assert len(report.summary) <= MAX_SUMMARY_CHARS


def test_fallback_report_high_risk_on_negative_equity() -> None:
    """Отрицательный капитал эмитента — high_risk независимо от доходности."""
    base = _full_facts()
    financials = base.financials
    assert financials is not None
    facts = replace(base, financials=replace(financials, negative_equity=True))

    assert build_fallback_report(facts).verdict == "high_risk"


def test_build_ollama_messages_contains_schema_and_facts() -> None:
    """Системный промпт перечисляет схему и запрет на выдуманные числа."""
    messages = build_ollama_messages(_full_facts())

    assert [item["role"] for item in messages] == ["system", "user"]
    system = messages[0]["content"]
    assert '"verdict"' in system
    assert "attractive" in system
    assert "red_flags" in system
    assert "Запрещено" in system
    assert "на русском языке" in system
    user = messages[1]["content"]
    assert "ATZ-TEST-01" in user
    assert PROMPT_VERSION


def test_verdict_label_is_forced_by_verdict() -> None:
    """Заголовок отчёта детерминирован: LLM не может подписать verdict чужим лейблом."""
    raw = (
        '{"verdict": "attractive", "verdict_label": "Высокий риск потерь", '
        '"summary": "Доходность выше рынка, риск умеренный.", '
        '"pros": ["Рейтинг A(RU)"], "red_flags": [], '
        '"checklist": ["Сверить график выплат.", "Оценить ликвидность."]}'
    )
    content = parse_llm_report(raw)

    assert content.verdict == "attractive"
    assert content.verdict_label == verdict_label_for("attractive")
    assert content.verdict_label == "Доходность оправдывает риск"
    assert content.verdict_label != "Высокий риск потерь"
    assert verdict_label_for("high_risk") == "Высокий риск потерь"


def test_prompt_v4_uses_full_dossier_and_separates_receivables_from_debt() -> None:
    """Промпт v4: полное досье, дебиторка — не долг, числа только из фактов."""
    assert PROMPT_VERSION == "v4"
    system = build_ollama_messages(_full_facts())[0]["content"]
    lowered = system.casefold()

    assert "receivables_to_revenue" in system
    assert "дебиторская задолженность" in lowered
    assert "не долговая нагрузка" in lowered
    assert "debt_to_revenue" in system
    assert "точным значением" in lowered
    assert "не подставляй значение по памяти" in lowered
    assert "dossier_facts" in system
    assert "рефинансирование" in lowered
    assert "всей совокупности данных" in lowered


def test_market_gspread_is_part_of_facts_and_fallback_report() -> None:
    """G-spread входит в факты (меняет хэш) и в детерминированный отчёт."""
    base = _full_facts()
    stressed = replace(base, moex_bond_gspread_bps=Decimal("750"), moex_bond_count=2)

    assert compute_facts_hash(base) != compute_facts_hash(stressed)
    assert '"moex_bond_gspread_bps":"750"' in canonical_facts_json(stressed)

    report = build_fallback_report(stressed)
    assert any("G-spread" in flag for flag in report.red_flags)
    assert "750 б.п." in report.summary
