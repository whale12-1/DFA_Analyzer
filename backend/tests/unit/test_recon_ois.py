"""Тесты разведки площадок ОИС (`scripts.recon_ois`, этапы 3А-1 и 3Г-1).

Сеть не используется: проверяется чистая логика — распознавание формата
раскрытия, подсчёт «решений о выпуске», эвристический Tier и отбор площадок
из реестра ЦБ РФ (25 операторов, 20 из них ещё не подключены).
"""

from __future__ import annotations

import pytest

from ingestion.html import ExtractedLink
from scripts.recon_ois import (
    TARGETS,
    PdfSample,
    ReconTarget,
    TargetReport,
    UrlProbe,
    build_http_settings,
    classify_kind,
    count_json_records,
    detect_waf_marker,
    is_decision_link,
    pick_archive_link,
    pick_pdf_link,
    pick_sample_link,
    select_targets,
)


def make_link(url: str, text: str = "") -> ExtractedLink:
    """Ссылка на документ с определением типа по расширению."""
    lowered = url.lower()
    return ExtractedLink(
        url=url,
        text=text,
        is_pdf=lowered.endswith(".pdf"),
        is_archive=lowered.endswith((".zip", ".rar", ".7z")),
    )


def make_probe(
    *,
    status: int = 200,
    kind: str = "html",
    links: tuple[ExtractedLink, ...] = (),
    table_rows: int = 0,
    size_bytes: int = 100_000,
    spa_markers: tuple[str, ...] = (),
    waf_marker: str | None = None,
) -> UrlProbe:
    """Проба страницы раскрытия с заданными характеристиками."""
    return UrlProbe(
        request_url="https://ois.example.ru/disclosure",
        final_url="https://ois.example.ru/disclosure",
        status=status,
        content_type="text/html",
        size_bytes=size_bytes,
        kind=kind,
        links=links,
        table_rows=table_rows,
        spa_markers=spa_markers,
        waf_marker=waf_marker,
    )


def make_report(*probes: UrlProbe) -> TargetReport:
    """Сводка по площадке из готовых проб."""
    return TargetReport(
        target=ReconTarget("demo", "Демо ОИС", ("https://ois.example.ru/",)),
        probes=probes,
    )


def test_registry_has_25_operators_and_20_remaining() -> None:
    assert len(TARGETS) == 25
    connected = [target.slug for target in TARGETS if target.connected]
    assert connected == ["tokeon", "cfahub", "spbexchange", "vtb", "atomize"]
    assert len(select_targets((), remaining_only=True)) == 20


def test_registry_slugs_are_unique_and_urls_are_https() -> None:
    slugs = [target.slug for target in TARGETS]
    assert len(slugs) == len(set(slugs))
    for target in TARGETS:
        assert 1 <= len(target.urls) <= 2
        assert all(url.startswith("https://") for url in target.urls)


def test_select_targets_filters_and_rejects_unknown_slug() -> None:
    picked = select_targets(("uralsib", "mrz"))
    assert [target.slug for target in picked] == ["mrz", "uralsib"]
    with pytest.raises(SystemExit):
        select_targets(("no-such-platform",))


def test_classify_kind_by_content_type_and_signature() -> None:
    assert classify_kind("application/json", b"[]") == "json"
    assert classify_kind("", b'{"list": []}') == "json"
    assert classify_kind("text/html; charset=utf-8", b"<!doctype html>") == "html"
    assert classify_kind("", b"%PDF-1.7") == "pdf"
    assert classify_kind("application/octet-stream", b"\x00\x01") == "other"


def test_detect_waf_marker_flags_status_and_captcha() -> None:
    assert (
        detect_waf_marker("<html>captcha</html>", status=200, final_url="https://x.ru/")
        == "captcha"
    )
    assert detect_waf_marker("<html>ok</html>", status=403, final_url="https://x.ru/") == "http-403"
    assert (
        detect_waf_marker("<html>ok</html>", status=200, final_url="https://x.ru/login")
        == "redirect-login"
    )
    assert detect_waf_marker("<html>ok</html>", status=200, final_url="https://x.ru/") is None


def test_count_json_records_counts_top_level_items() -> None:
    assert count_json_records(b'{"list": [1, 2, 3]}') == 1
    assert count_json_records(b"[1, 2, 3]") == 3
    assert count_json_records(b"not json") is None


def test_is_decision_link_recognizes_cyrillic_latin_and_translit() -> None:
    assert is_decision_link(make_link("https://x.ru/Решение о выпуске №9.pdf"))
    # латинская «e» в кириллическом слове (реальная вёрстка Уралсиба)
    assert is_decision_link(make_link("https://x.ru/resh.pdf", "Решениe о выпуске ЦФА ИнтЛиз Д-42"))
    assert is_decision_link(
        make_link("https://x.ru/Reshenie-o-vypuske-TSFA-VTBF6-ot-07.12.2026.pdf")
    )
    assert is_decision_link(make_link("https://x.ru/issue_decision_5.pdf"))


def test_is_decision_link_ignores_regulations_and_other_decisions() -> None:
    assert not is_decision_link(
        make_link("https://x.ru/pravila.pdf", "Правила информационной системы")
    )
    assert not is_decision_link(
        make_link("https://x.ru/reglament.pdf", "Регламент принятия решения о признании инвестором")
    )
    assert not is_decision_link(make_link("https://x.ru/tarify.pdf", "Тарифы"))


def test_report_counts_decisions_pdfs_and_archives() -> None:
    report = make_report(
        make_probe(
            links=(
                make_link("https://x.ru/decision-1.pdf", "Решение о выпуске № 1"),
                make_link("https://x.ru/decision-2.zip", "Решение о выпуске № 2"),
                make_link("https://x.ru/pravila.pdf", "Правила ИС"),
                make_link("https://x.ru/decision-1.pdf.sig", "Подпись"),
            ),
            table_rows=5,
        )
    )
    assert report.pdf_count == 2
    assert report.archive_count == 1
    assert report.signature_count == 1
    assert report.decision_count == 2
    assert report.decision_pdf_count == 1


def test_detected_format_for_json_api_and_waf() -> None:
    json_report = make_report(make_probe(kind="json", links=()))
    assert json_report.detected_format() == "JSON API"
    assert json_report.suggested_tier() == "Tier 1 (JSON API)"

    blocked = make_report(make_probe(status=403, size_bytes=1200))
    assert blocked.detected_format() == "WAF/Auth"
    assert blocked.suggested_tier() == "Tier 4 (WAF/Auth)"


def test_auth_marker_without_content_means_waf_but_not_on_public_page() -> None:
    gated = make_report(make_probe(waf_marker="auth-required", size_bytes=3_000))
    assert gated.auth_gated is True

    public = make_report(
        make_probe(
            waf_marker="auth-form",
            table_rows=7,
            links=(make_link("https://x.ru/pravila.pdf", "Правила"),),
        )
    )
    assert public.auth_gated is False
    assert public.detected_format() == "Static HTML (правила/прочее)"


def test_detected_format_for_pdf_decisions_and_archives() -> None:
    pdf_zip = make_report(
        make_probe(
            links=(
                make_link("https://x.ru/decision-9.pdf", "Решение о выпуске № 9"),
                make_link("https://x.ru/decision-10.zip", "Решение о выпуске № 10"),
            )
        )
    )
    assert pdf_zip.detected_format() == "HTML + PDF/ZIP решений"
    assert pdf_zip.suggested_tier() == "Tier 1 (HTML + PDF решений)"

    zip_only = make_report(
        make_probe(links=(make_link("https://x.ru/upload/cfa/Элемент_Лизинг.zip"),))
    )
    assert zip_only.detected_format() == "HTML + ZIP"
    assert zip_only.suggested_tier() == "Tier 2 (HTML + архивы)"

    word_only = make_report(
        make_probe(
            links=(make_link("https://x.ru/release.doc", "Решение о выпуске цифровых активов"),)
        )
    )
    assert word_only.detected_format() == "HTML + DOCX"
    assert word_only.suggested_tier() == "Tier 2 (HTML + Word/другие форматы)"


def test_detected_format_for_spa_stub_and_empty_page() -> None:
    stub = make_report(make_probe(size_bytes=2_150))
    assert stub.detected_format() == "JS SPA (стаб)"
    assert stub.suggested_tier() == "Tier 4 (0 публичных выпусков)"

    spa = make_report(make_probe(size_bytes=52_000, spa_markers=('<div id="app">',)))
    assert spa.detected_format() == "JS SPA (каталог за JS)"
    assert spa.suggested_tier() == "Tier 3 (JS SPA)"

    empty = make_report(make_probe(size_bytes=120_000))
    assert empty.detected_format() == "Пусто (0 документов)"


def test_pick_links_prefers_decisions() -> None:
    plain = make_link("https://x.ru/upload/pravila.pdf", "Правила")
    decision = make_link("https://x.ru/upload/decision-3.pdf", "Решение о выпуске № 3")
    assert pick_pdf_link((plain, decision)) is decision
    assert pick_pdf_link((plain,)) is plain
    assert pick_pdf_link(()) is None

    archive = make_link("https://x.ru/spitzmar.zip")
    decision_zip = make_link("https://x.ru/Решение о выпуске №10.zip")
    assert pick_archive_link((archive, decision_zip)) is decision_zip
    assert pick_archive_link((plain,)) is None


def test_pick_sample_link_prefers_decision_documents() -> None:
    rules = make_link("https://x.ru/upload/tarify.pdf", "Тарифы ИС")
    decision_pdf = make_link("https://x.ru/upload/decision-3.pdf", "Решение о выпуске № 3")
    decision_zip = make_link("https://mrz.ru/upload/cfa/Элемент_Лизинг.zip")

    only_rules = make_report(make_probe(links=(rules,)))
    assert pick_sample_link(only_rules) == ("pdf", rules)

    rules_with_zip = make_report(make_probe(links=(rules, decision_zip)))
    assert pick_sample_link(rules_with_zip) == ("zip", decision_zip)

    decision_and_zip = make_report(make_probe(links=(decision_pdf, decision_zip)))
    assert pick_sample_link(decision_and_zip) == ("pdf", decision_pdf)

    empty = make_report(make_probe())
    assert pick_sample_link(empty) is None


def test_pdf_sample_defaults_to_direct_pdf_source() -> None:
    sample = PdfSample(url="https://x.ru/decision.pdf", size_bytes=1024, ok=True)
    assert sample.source == "pdf"
    assert sample.entry_name is None


def test_build_http_settings_disables_retries_and_keeps_tls() -> None:
    class FakeSettings:
        resolved_market_ca_bundle = None
        market_http_user_agent = "DFA-Analyzer/test"
        market_http_verify_tls = True

    http_settings = build_http_settings(
        FakeSettings(),  # type: ignore[arg-type]
        timeout_seconds=15.0,
    )
    assert http_settings.timeout_seconds == 15.0
    assert http_settings.max_retries == 1
    assert http_settings.backoff_seconds == 0.0
    assert http_settings.verify_tls is True
