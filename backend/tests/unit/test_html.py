"""Тесты переиспользуемого HTML-разбора страниц раскрытия ОИС (`ingestion.html`).

Проверяется ровно то, на что опираются коннекторы этапа 3А-2 и разведка
(`scripts.recon_ois`): ссылки на документы, резолв относительных адресов,
дедупликация, очистка текстовых блоков, маркеры SPA и кандидаты в JSON-API.
"""

from __future__ import annotations

from ingestion.html import (
    ExtractedLink,
    detect_spa_markers,
    extract_document_links,
    extract_text_blocks,
    guess_api_endpoints,
    normalize_whitespace,
    resolve_link,
)

BASE = "https://ois.example.ru/releases/2026/"

RELEASES_HTML = """
<!doctype html>
<html lang="ru"><body>
  <h1>Выпуски ЦФА</h1>
  <table>
    <tr><th>Эмитент</th><th>Ставка</th></tr>
    <tr><td>ООО&nbsp;«Альфа»</td><td>18,5 %</td></tr>
    <tr><td>  ПАО   «Бета» </td><td>—</td></tr>
  </table>
  <a href="/files/decision-1.pdf">Решение о выпуске № 1</a>
  <a href="docs/decision-2.pdf">   Скачать   </a>
  <a href="../archive/release-3.zip">Архив выпуска 3</a>
  <a href="/files/decision-1.pdf#page=2">Дубль ссылки</a>
  <a href="/files/decision-4.p7s">Подпись</a>
  <a href="/download?doc=5">Решение о выпуске № 5</a>
  <a href="/about">О площадке</a>
  <a href="mailto:info@example.ru">Почта</a>
  <a href="javascript:void(0)">Печать</a>
  <a href="#top">Наверх</a>
</body></html>
"""


def test_extract_document_links_resolves_and_deduplicates() -> None:
    links = extract_document_links(RELEASES_HTML, BASE)
    urls = [link.url for link in links]

    assert "https://ois.example.ru/files/decision-1.pdf" in urls
    assert "https://ois.example.ru/releases/2026/docs/decision-2.pdf" in urls
    assert "https://ois.example.ru/releases/archive/release-3.zip" in urls
    assert "https://ois.example.ru/download?doc=5" in urls
    # Дубль с якорем и не-документы (about/mailto/javascript/#) отброшены.
    assert sum(1 for url in urls if url.endswith("decision-1.pdf")) == 1
    assert all("about" not in url and "mailto" not in url for url in urls)
    assert all("javascript" not in url for url in urls)


def test_extract_document_links_flags_pdf_archive_signature() -> None:
    by_name = {link.file_name: link for link in extract_document_links(RELEASES_HTML, BASE)}

    assert by_name["decision-1.pdf"].is_pdf is True
    assert by_name["decision-1.pdf"].is_archive is False
    assert by_name["decision-1.pdf"].is_signature is False
    assert by_name["release-3.zip"].is_archive is True
    assert by_name["release-3.zip"].is_pdf is False
    assert by_name["decision-4.p7s"].is_signature is True
    assert by_name["decision-4.p7s"].is_pdf is False


def test_extract_document_links_normalizes_text_and_keeps_decision_marker() -> None:
    links = {link.url: link for link in extract_document_links(RELEASES_HTML, BASE)}
    file_pdf = links["https://ois.example.ru/files/decision-1.pdf"]
    marker_pdf = links["https://ois.example.ru/download?doc=5"]

    assert file_pdf.text == "Решение о выпуске № 1"
    assert marker_pdf.text == "Решение о выпуске № 5"


def test_extract_document_links_empty_html() -> None:
    assert extract_document_links("", BASE) == []
    assert extract_document_links("<html><body>нет ссылок</body></html>", BASE) == []


def test_resolve_link_rejects_non_document_schemes() -> None:
    assert resolve_link("#top", BASE) is None
    assert resolve_link("mailto:info@example.ru", BASE) is None
    assert resolve_link("javascript:void(0)", BASE) is None
    assert resolve_link("data:text/plain,1", BASE) is None
    assert resolve_link("  ", BASE) is None
    assert resolve_link("/files/x.pdf#page=3", BASE) == "https://ois.example.ru/files/x.pdf"


def test_normalize_whitespace_collapses_nbsp_and_newlines() -> None:
    assert normalize_whitespace("  ООО\u00a0 «Альфа»\n\t18,5 %  ") == "ООО «Альфа» 18,5 %"


def test_extract_text_blocks_table_rows() -> None:
    rows = extract_text_blocks(RELEASES_HTML, "table tr")

    assert rows[0] == "Эмитент Ставка"
    assert rows[1] == "ООО «Альфа» 18,5 %"
    assert rows[2] == "ПАО «Бета» —"
    assert len(rows) == 3


def test_extract_text_blocks_invalid_selector_is_safe() -> None:
    assert extract_text_blocks(RELEASES_HTML, "table [[") == []


def test_detect_spa_markers_next_js_page() -> None:
    html = (
        '<html><body><div id="root"></div>'
        '<script id="__NEXT_DATA__" type="application/json">{"props":{}}</script>'
        "</body></html>"
    )

    markers = detect_spa_markers(html)

    assert "__NEXT_DATA__" in markers
    assert '<div id="root">' in markers


def test_detect_spa_markers_static_html_is_empty() -> None:
    assert detect_spa_markers(RELEASES_HTML) == ()


def test_detect_spa_markers_requires_container_id() -> None:
    html = '<html><body><div id="emissions-list"></div></body></html>'

    assert detect_spa_markers(html) == ()


def test_guess_api_endpoints_from_inline_script() -> None:
    html = (
        "<script>"
        'fetch("/api/emissions?page=1");'
        'const url = "https://ois.example.ru/api/dfa/42";'
        'const meta = "/static/catalog.json";'
        "</script>"
    )

    candidates = guess_api_endpoints(html)

    assert "/api/emissions?page=1" in candidates
    assert "https://ois.example.ru/api/dfa/42" in candidates
    assert "/static/catalog.json" in candidates


def test_guess_api_endpoints_respects_limit() -> None:
    html = '<script>fetch("/api/a");fetch("/api/b");fetch("/api/c");</script>'

    assert len(guess_api_endpoints(html, limit=2)) == 2
    assert guess_api_endpoints(html, limit=0) == []


def test_extracted_link_file_name_fallbacks() -> None:
    assert ExtractedLink("https://x.ru/a/b.pdf", "", True, False).file_name == "b.pdf"
    assert ExtractedLink("https://x.ru/", "", False, False).file_name == "document"
