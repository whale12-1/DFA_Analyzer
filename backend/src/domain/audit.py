"""Чистый домен ИИ-аудита финансовых отчётов эмитента (этап 5.2).

Модуль решает три задачи **без I/O и без сети**:

1. **Целевая вырезка разделов** — :func:`extract_risk_fragments` получает
   страницы уже извлечённого текста (PDF читает `extraction.reader`, домен
   видит только текст) и оставляет фрагменты, релевантные кредитному риску:
   аудиторское заключение и *going concern*, кредиты/займы/ковенанты,
   связанные стороны, поручительства и условные обязательства, события после
   отчётной даты. Размер фрагментов и общий бюджет символов ограничены, чтобы
   не раздувать контекст `qwen2.5:14b`;
2. **Строгая схема ответа LLM** — :func:`parse_llm_audit` валидирует
   ``risk_level`` (low/medium/high/unknown), резюме, красные флаги и заметки.
   Каждый красный флаг обязан иметь цитату: домен проверяет, что цитата
   действительно встречается в переданных фрагментах, и помечает
   ``quote_verified=False`` + пояснение, если модель цитату придумала;
3. **Детерминированный fallback** — :func:`build_fallback_audit` строит тот же
   :class:`IssuerAuditContent` по правилам (LLM недоступна/отключена), находя
   цитаты в тексте сам.

Принципы те же, что у аналитических отчётов по выпускам: никакого I/O,
``Decimal``/строки вместо ``float``, стабильные структуры и строгая схема.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, cast, get_args

from domain.analyst import AnalystReportError

__all__ = [
    "AI_AUDIT_PROMPT_VERSION",
    "AUDIT_RISK_LEVELS",
    "MAX_AUDIT_FLAGS",
    "MAX_AUDIT_FRAGMENTS",
    "MAX_AUDIT_ITEM_CHARS",
    "MAX_AUDIT_NOTES",
    "MAX_AUDIT_SUMMARY_CHARS",
    "MAX_AUDIT_TOTAL_CHARS",
    "MAX_FRAGMENTS_PER_KIND",
    "MAX_FRAGMENT_CHARS",
    "SECTION_KINDS",
    "SECTION_TITLES",
    "AuditFragmentSummary",
    "AuditRedFlag",
    "AuditReportError",
    "AuditRiskLevel",
    "ExtractedFragment",
    "IssuerAuditContent",
    "SectionKind",
    "audit_content_from_payload",
    "build_audit_messages",
    "build_fallback_audit",
    "extract_risk_fragments",
    "fragment_summaries",
    "fragments_from_payload",
    "normalize_for_match",
    "parse_llm_audit",
]

#: Версия промпта ИИ-аудита — часть ключа кэша `issuer_audits`.
AI_AUDIT_PROMPT_VERSION: Final = "v1"

AuditRiskLevel = Literal["low", "medium", "high", "unknown"]
#: Допустимые уровни риска ИИ-аудита (`unknown` — модель/правила не оценили).
AUDIT_RISK_LEVELS: Final[tuple[str, ...]] = get_args(AuditRiskLevel)

SectionKind = Literal[
    "audit_opinion",
    "going_concern",
    "debt",
    "related_parties",
    "contingent_liabilities",
    "subsequent_events",
]
#: Разделы отчёта, релевантные кредитному риску (порядок — приоритет вырезки).
SECTION_KINDS: Final[tuple[str, ...]] = get_args(SectionKind)

SECTION_TITLES: Final[dict[str, str]] = {
    "audit_opinion": "Аудиторское заключение",
    "going_concern": "Непрерывность деятельности (going concern)",
    "debt": "Кредиты, займы, проценты и ковенанты",
    "related_parties": "Операции со связанными сторонами",
    "contingent_liabilities": "Поручительства, гарантии и условные обязательства",
    "subsequent_events": "События после отчётной даты",
}

#: Ключевые слова раздела (регистронезависимо, «ё» нормализуется в «е»).
SECTION_KEYWORDS: Final[dict[str, tuple[str, ...]]] = {
    "audit_opinion": (
        "аудитор",
        "аудиторск",
        "мнение аудитора",
        "немодифицированн",
        "модифицированн",
        "отказ от выражения мнения",
        "auditor",
        "audit opinion",
    ),
    "going_concern": (
        "непрерывност",
        "going concern",
        "существенная неопределенност",
        "прекращени деятельности",
        "продолжающ деятельност",
    ),
    "debt": (
        "кредит",
        "заем",
        "заимствовани",
        "loan",
        "credit facility",
        "проценты к уплате",
        "ковенант",
        "covenant",
        "график погашени",
        "облигационн",
        "просроченная задолженность",
    ),
    "related_parties": (
        "связанн сторон",
        "связанные стороны",
        "related part",
        "аффилирован",
        "сделки со связанными",
        "конечный бенефициар",
    ),
    "contingent_liabilities": (
        "поручительств",
        "выданн гаранти",
        "гарантии",
        "залог",
        "условн обязательств",
        "contingent liabilit",
        "судебн",
        "litigation",
        "иск",
        "штраф",
    ),
    "subsequent_events": (
        "после отчетной даты",
        "после отчётной даты",
        "subsequent event",
        "события после отчетной даты",
        "после 31 декабря",
    ),
}

MAX_FRAGMENT_CHARS: Final = 1200
MAX_FRAGMENTS_PER_KIND: Final = 2
MAX_AUDIT_FRAGMENTS: Final = 10
MAX_AUDIT_TOTAL_CHARS: Final = 9000
MAX_AUDIT_SUMMARY_CHARS: Final = 2000
MAX_AUDIT_ITEM_CHARS: Final = 400
MAX_AUDIT_FLAGS: Final = 8
MAX_AUDIT_NOTES: Final = 5
MIN_BLOCK_CHARS: Final = 40
MAX_BLOCK_LINES: Final = 8
MAX_BLOCK_CHARS: Final = 600


class AuditReportError(AnalystReportError):
    """Ответ LLM не соответствует схеме ИИ-аудита (или пуст)."""


@dataclass(frozen=True, slots=True)
class ExtractedFragment:
    """Фрагмент отчёта, отобранный для LLM (страница, раздел, текст)."""

    kind: SectionKind
    page: int
    text: str
    score: int = 0


@dataclass(frozen=True, slots=True)
class AuditFragmentSummary:
    """Метаданные вырезанного фрагмента (без текста) — для API и кэша."""

    kind: SectionKind
    page: int
    chars: int


@dataclass(frozen=True, slots=True)
class AuditRedFlag:
    """Красный флаг аудита с проверенной (или явно помеченной) цитатой."""

    text: str
    quote: str | None = None
    source_section: str | None = None
    page: int | None = None
    #: Цитата найдена в переданных фрагментах (цитата без источника не credible).
    quote_verified: bool = False
    #: Пояснение, если цитата не приведена или не найдена в тексте.
    note: str | None = None

    def to_payload(self) -> dict[str, Any]:
        """JSON-представление флага (для `issuer_audits.audit_json`)."""
        return {
            "text": self.text,
            "quote": self.quote,
            "source_section": self.source_section,
            "page": self.page,
            "quote_verified": self.quote_verified,
            "note": self.note,
        }


@dataclass(frozen=True, slots=True)
class IssuerAuditContent:
    """Структурированный ИИ-аудит отчёта эмитента."""

    risk_level: AuditRiskLevel
    summary: str
    red_flags: tuple[AuditRedFlag, ...] = ()
    related_party_notes: tuple[str, ...] = ()
    contingent_liabilities_notes: tuple[str, ...] = ()
    audit_opinion_notes: tuple[str, ...] = ()

    def to_payload(self) -> dict[str, Any]:
        """JSONB-представление аудита (вложено в `audit_json.report`)."""
        return {
            "risk_level": self.risk_level,
            "summary": self.summary,
            "red_flags": [flag.to_payload() for flag in self.red_flags],
            "related_party_notes": list(self.related_party_notes),
            "contingent_liabilities_notes": list(self.contingent_liabilities_notes),
            "audit_opinion_notes": list(self.audit_opinion_notes),
        }


_WHITESPACE: Final = re.compile(r"\s+")
_SENTENCE_BREAK: Final = re.compile(r"(?<=[.!?])\s+")
_FENCE_RE: Final = re.compile(r"```(?:json)?\s*(?P<body>.*?)\s*```", re.DOTALL | re.IGNORECASE)


def normalize_for_match(value: str) -> str:
    """Нормализовать текст для поиска ключевых слов и проверки цитат."""
    lowered = value.replace("ё", "е").replace("Ё", "Е").casefold()
    return _WHITESPACE.sub(" ", lowered).strip()


def _iter_blocks(page: int, text: str) -> list[tuple[int, str]]:
    """Разбить страницу на блоки строк (детерминированно, без пустых)."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    blocks: list[tuple[int, str]] = []
    current: list[str] = []
    size = 0
    for line in lines:
        if current and (size + len(line) > MAX_BLOCK_CHARS or len(current) >= MAX_BLOCK_LINES):
            blocks.append((page, "\n".join(current)))
            current = []
            size = 0
        current.append(line)
        size += len(line) + 1
    if current:
        blocks.append((page, "\n".join(current)))
    return blocks


def _matched_keywords(normalized: str, kind: str) -> tuple[str, ...]:
    """Ключевые слова раздела, найденные в нормализованном тексте."""
    return tuple(keyword for keyword in SECTION_KEYWORDS[kind] if keyword in normalized)


def _best_kind(hits_by_kind: Mapping[str, tuple[str, ...]]) -> tuple[SectionKind | None, int]:
    """Раздел с наибольшим числом совпавших ключевых слов (при равенстве — приоритет)."""
    best_kind: SectionKind | None = None
    best_hits = 0
    for kind in SECTION_KINDS:
        hits = len(hits_by_kind.get(kind, ()))
        if hits > best_hits:
            best_kind = cast(SectionKind, kind)
            best_hits = hits
    return best_kind, best_hits


def extract_risk_fragments(
    pages: Sequence[tuple[int, str]],
    *,
    max_fragments_per_kind: int = MAX_FRAGMENTS_PER_KIND,
    max_fragments: int = MAX_AUDIT_FRAGMENTS,
    max_fragment_chars: int = MAX_FRAGMENT_CHARS,
    max_total_chars: int = MAX_AUDIT_TOTAL_CHARS,
) -> tuple[ExtractedFragment, ...]:
    """Вырезать из страниц отчёта фрагменты, релевантные кредитному риску.

    Детерминированный алгоритм: страница режется на блоки строк, блок получает
    раздел по числу совпавших ключевых словарей, затем по каждому разделу
    берутся лучшие блоки (score, затем страница). Фрагменты обрезаются по
    ``max_fragment_chars``, а общий текст ограничен ``max_total_chars``.
    """
    scored: dict[str, list[ExtractedFragment]] = {kind: [] for kind in SECTION_KINDS}
    for page, text in pages:
        for block_page, block in _iter_blocks(page, text):
            normalized = normalize_for_match(block)
            if len(normalized) < MIN_BLOCK_CHARS:
                continue
            hits_by_kind = {kind: _matched_keywords(normalized, kind) for kind in SECTION_KINDS}
            kind, score = _best_kind(hits_by_kind)
            if kind is None or score == 0:
                continue
            scored[kind].append(
                ExtractedFragment(kind=kind, page=block_page, text=block, score=score)
            )

    selected: list[ExtractedFragment] = []
    seen_texts: set[str] = set()
    total_chars = 0
    for section in SECTION_KINDS:
        candidates = sorted(scored[section], key=lambda item: (-item.score, item.page, item.text))[
            : max(1, max_fragments_per_kind)
        ]
        for candidate in candidates:
            normalized = normalize_for_match(candidate.text)
            if normalized in seen_texts:
                continue
            text = candidate.text[:max_fragment_chars].rstrip()
            if not text:
                continue
            if total_chars + len(text) > max_total_chars:
                continue
            if len(selected) >= max_fragments:
                return tuple(selected)
            seen_texts.add(normalized)
            selected.append(
                ExtractedFragment(
                    kind=candidate.kind,
                    page=candidate.page,
                    text=text,
                    score=candidate.score,
                )
            )
            total_chars += len(text)
    return tuple(selected)


def fragment_summaries(fragments: Sequence[ExtractedFragment]) -> tuple[AuditFragmentSummary, ...]:
    """Метаданные фрагментов (раздел, страница, длина) для API и кэша."""
    return tuple(
        AuditFragmentSummary(kind=fragment.kind, page=fragment.page, chars=len(fragment.text))
        for fragment in fragments
    )


def fragments_from_payload(payload: object) -> tuple[AuditFragmentSummary, ...]:
    """Восстановить метаданные фрагментов из JSONB-кэша (мусор игнорируется)."""
    if not isinstance(payload, list):
        return ()
    summaries: list[AuditFragmentSummary] = []
    for item in payload:
        if not isinstance(item, Mapping):
            continue
        kind = item.get("kind")
        page = item.get("page")
        chars = item.get("chars")
        if kind not in SECTION_KINDS or not isinstance(page, int) or not isinstance(chars, int):
            continue
        summaries.append(AuditFragmentSummary(kind=cast(SectionKind, kind), page=page, chars=chars))
    return tuple(summaries)


def _extract_json_object(raw_text: str) -> dict[str, object]:
    """Вырезать JSON-объект из ответа LLM (в том числе из ```json-обёртки)."""
    text = raw_text.strip()
    if not text:
        raise AuditReportError("LLM вернула пустой ответ")
    match = _FENCE_RE.search(text)
    if match is not None:
        text = match.group("body").strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise AuditReportError("В ответе LLM не найден JSON-объект")
    try:
        parsed: object = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise AuditReportError(f"Некорректный JSON от LLM: {exc.msg} (позиция {exc.pos})") from exc
    if not isinstance(parsed, dict):
        raise AuditReportError("Корень ответа LLM должен быть JSON-объектом")
    return parsed


def _clean_text(value: object, *, name: str, max_chars: int) -> str:
    """Строка без лишних пробелов; пустая или не строка — ошибка схемы."""
    if not isinstance(value, str):
        raise AuditReportError(f"Поле «{name}» должно быть строкой")
    cleaned = " ".join(value.split())
    if not cleaned:
        raise AuditReportError(f"Поле «{name}» пустое")
    return cleaned[:max_chars].rstrip()


def _clean_notes(payload: Mapping[str, object], *, name: str) -> tuple[str, ...]:
    """Список строк-заметок (0..MAX_AUDIT_NOTES); отсутствие поля допустимо."""
    raw = payload.get(name)
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise AuditReportError(f"Поле «{name}» должно быть массивом строк")
    notes: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise AuditReportError(f"Элементы «{name}» должны быть строками")
        cleaned = " ".join(item.split())
        if cleaned:
            notes.append(cleaned[:MAX_AUDIT_ITEM_CHARS].rstrip())
    return tuple(notes[:MAX_AUDIT_NOTES])


def _locate_quote(
    fragments: Sequence[ExtractedFragment], quote: str
) -> tuple[int | None, SectionKind | None]:
    """Найти цитату в переданных фрагментах: ``(страница, раздел)``."""
    needle = normalize_for_match(quote)
    if not needle:
        return None, None
    for fragment in fragments:
        if needle in normalize_for_match(fragment.text):
            return fragment.page, fragment.kind
    return None, None


def _parse_flag(item: object, fragments: Sequence[ExtractedFragment]) -> AuditRedFlag | None:
    """Разобрать один красный флаг и проверить его цитату по тексту."""
    quote: str | None = None
    source_section: str | None = None
    page: int | None = None
    if isinstance(item, str):
        text = " ".join(item.split())
    elif isinstance(item, Mapping):
        raw_text = item.get("text") or item.get("title") or item.get("flag")
        if not isinstance(raw_text, str):
            return None
        text = " ".join(raw_text.split())
        raw_quote = item.get("quote")
        if isinstance(raw_quote, str) and raw_quote.strip():
            quote = " ".join(raw_quote.split())[:MAX_AUDIT_ITEM_CHARS]
        raw_section = item.get("source_section")
        if isinstance(raw_section, str) and raw_section.strip() in SECTION_KINDS:
            source_section = raw_section.strip()
        raw_page = item.get("page")
        if isinstance(raw_page, int) and not isinstance(raw_page, bool) and raw_page > 0:
            page = raw_page
    else:
        return None
    if not text:
        return None
    text = text[:MAX_AUDIT_ITEM_CHARS].rstrip()

    if quote is None:
        return AuditRedFlag(
            text=text,
            source_section=source_section,
            page=page,
            quote_verified=False,
            note="цитата не приведена",
        )
    found_page, found_kind = _locate_quote(fragments, quote)
    if found_page is None or found_kind is None:
        return AuditRedFlag(
            text=text,
            quote=quote,
            source_section=source_section,
            page=page,
            quote_verified=False,
            note="цитата не найдена в переданных фрагментах отчёта",
        )
    return AuditRedFlag(
        text=text,
        quote=quote,
        source_section=source_section or found_kind,
        page=found_page,
        quote_verified=True,
    )


def _flag_from_stored(item: Mapping[str, object]) -> AuditRedFlag:
    """Восстановить флаг из кэша, сохранив отметку проверки цитаты."""
    text = _clean_text(item.get("text"), name="red_flags.text", max_chars=MAX_AUDIT_ITEM_CHARS)
    quote = item.get("quote")
    section = item.get("source_section")
    page = item.get("page")
    note = item.get("note")
    return AuditRedFlag(
        text=text,
        quote=quote if isinstance(quote, str) and quote.strip() else None,
        source_section=section if isinstance(section, str) and section in SECTION_KINDS else None,
        page=page if isinstance(page, int) and not isinstance(page, bool) else None,
        quote_verified=item.get("quote_verified") is True,
        note=note if isinstance(note, str) and note.strip() else None,
    )


def _risk_level(value: object) -> AuditRiskLevel:
    """Нормализовать `risk_level` ответа LLM (неизвестное значение → unknown)."""
    if isinstance(value, str) and value.strip().casefold() in AUDIT_RISK_LEVELS:
        return cast(AuditRiskLevel, value.strip().casefold())
    return "unknown"


def _parse_flags(
    payload: Mapping[str, object], fragments: Sequence[ExtractedFragment]
) -> tuple[AuditRedFlag, ...]:
    """Разобрать `red_flags`: 0..MAX_AUDIT_FLAGS с проверкой цитат."""
    raw_flags = payload.get("red_flags")
    if raw_flags is None:
        return ()
    if not isinstance(raw_flags, list):
        raise AuditReportError("Поле «red_flags» должно быть массивом")
    flags: list[AuditRedFlag] = []
    for item in raw_flags[:MAX_AUDIT_FLAGS]:
        flag = _parse_flag(item, fragments)
        if flag is not None:
            flags.append(flag)
    return tuple(flags)


def parse_llm_audit(raw_text: str, *, fragments: Sequence[ExtractedFragment]) -> IssuerAuditContent:
    """Разобрать ответ LLM и проверить цитаты по переданным фрагментам."""
    payload = _extract_json_object(raw_text)
    return IssuerAuditContent(
        risk_level=_risk_level(payload.get("risk_level")),
        summary=_clean_text(
            payload.get("summary"), name="summary", max_chars=MAX_AUDIT_SUMMARY_CHARS
        ),
        red_flags=_parse_flags(payload, fragments),
        related_party_notes=_clean_notes(payload, name="related_party_notes"),
        contingent_liabilities_notes=_clean_notes(payload, name="contingent_liabilities_notes"),
        audit_opinion_notes=_clean_notes(payload, name="audit_opinion_notes"),
    )


def audit_content_from_payload(payload: Mapping[str, object]) -> IssuerAuditContent:
    """Строгая валидация аудита из разобранного JSON (LLM или кэш)."""
    raw_flags = payload.get("red_flags")
    stored_flags: list[AuditRedFlag] = []
    if isinstance(raw_flags, list):
        for item in raw_flags[:MAX_AUDIT_FLAGS]:
            if isinstance(item, Mapping) and "quote_verified" in item:
                stored_flags.append(_flag_from_stored(item))
    flags = tuple(stored_flags) if stored_flags else _parse_flags(payload, ())
    return IssuerAuditContent(
        risk_level=_risk_level(payload.get("risk_level")),
        summary=_clean_text(
            payload.get("summary"), name="summary", max_chars=MAX_AUDIT_SUMMARY_CHARS
        ),
        red_flags=flags,
        related_party_notes=_clean_notes(payload, name="related_party_notes"),
        contingent_liabilities_notes=_clean_notes(payload, name="contingent_liabilities_notes"),
        audit_opinion_notes=_clean_notes(payload, name="audit_opinion_notes"),
    )


_AUDIT_SYSTEM_PROMPT: Final = """\
Ты — кредитный аналитик, который проверяет финансовую отчётность эмитента ЦФА \
по вырезкам разделов. Твоя задача — найти признаки кредитного риска и честно \
отметить, чего в тексте нет.

Жёсткие правила:
1. Единственный источник — фрагменты отчёта в сообщении пользователя. Запрещено \
выдумывать числа, даты, суммы, ковенанты, события, контрагентов и названия \
аудиторов, которых нет в тексте.
2. Каждый красный флаг обязан содержать `quote` — ТОЧНУЮ подстроку из \
переданного фрагмента (без пересказа и без кавычек), `source_section` и \
`page`. Если цитаты в тексте нет — не добавляй флаг.
3. Если в переданных фрагментах нет информации об аудиторском заключении, \
связанных сторонах или условных обязательствах — прямо напиши «в переданных \
фрагментах не найдено» в соответствующем поле заметок. Не делай выводов из \
отсутствия данных.
4. Дебиторская задолженность — это расчёты с покупателями и оборачиваемость, \
а не кредитный долг. Долг — это кредиты, займы, облигации, проценты и \
ковенанты.
5. Числа приводи только те, что есть в тексте; не пересчитывай и не округляй.
6. Пиши строго на русском языке, без инвестиционных рекомендаций.

Верни ТОЛЬКО валидный JSON без markdown-обёртки, строго по схеме:
{
  "risk_level": "low" | "medium" | "high" | "unknown",
  "summary": "2-4 предложения: что показал аудит отчёта",
  "red_flags": [
    {"text": "короткая формулировка риска",
     "quote": "точная подстрока из фрагмента",
     "source_section": "audit_opinion | going_concern | debt | related_parties | \
contingent_liabilities | subsequent_events",
     "page": 1}
  ],
  "related_party_notes": ["0-5 наблюдений по связанным сторонам"],
  "contingent_liabilities_notes": ["0-5 наблюдений по поручительствам и условным обязательствам"],
  "audit_opinion_notes": ["0-5 наблюдений по аудиторскому заключению"]
}
`risk_level`: low — явных признаков не найдено; medium — есть ограничения или \
вопросы; high — есть признаки серьёзного риска; unknown — данных недостаточно.\
"""


def build_audit_messages(
    *,
    issuer_name: str,
    issuer_inn: str | None,
    period_key: str,
    fragments: Sequence[ExtractedFragment],
) -> list[dict[str, str]]:
    """Системный и пользовательский промпты ИИ-аудита (фрагменты — единственный вход)."""
    lines = [
        f"Эмитент: {issuer_name}",
        f"ИНН: {issuer_inn or 'не указан'}",
        f"Период отчётности: {period_key}",
        "Фрагменты отчёта (единственный источник данных):",
    ]
    for index, fragment in enumerate(fragments, start=1):
        title = SECTION_TITLES.get(fragment.kind, fragment.kind)
        lines.append(f"[{index}] Раздел «{title}» ({fragment.kind}), страница {fragment.page}:")
        lines.append(fragment.text)
    return [
        {"role": "system", "content": _AUDIT_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(lines)},
    ]


#: Ключевые слова fallback-правил: раздел → (слова, формулировка риска).
_FALLBACK_RULES: Final[dict[str, tuple[tuple[str, ...], str]]] = {
    "going_concern": (
        ("существенная неопределенност", "прекращени деятельности", "непрерывност"),
        "В отчёте упоминается неопределённость непрерывности деятельности",
    ),
    "audit_opinion": (
        ("модифицированн", "отрицательн", "отказ от выражения мнения", "сомнен"),
        "Аудиторское заключение содержит ограничение или модификацию мнения",
    ),
    "debt": (
        ("просроч", "неисполнени", "ковенант", "дефолт", "штрафн"),
        "В долговых разделах отчёта упоминаются нарушения или ковенанты",
    ),
    "contingent_liabilities": (
        ("судебн", "иск", "поручительств", "залог"),
        "В отчёте упоминаются судебные споры или обеспечения",
    ),
}


def _sentence_with(text: str, keyword: str) -> str | None:
    """Предложение с ключевым словом (или окно вокруг него), до MAX_AUDIT_ITEM_CHARS."""
    for sentence in _SENTENCE_BREAK.split(text):
        if keyword in normalize_for_match(sentence):
            return sentence.strip()[:MAX_AUDIT_ITEM_CHARS].rstrip()
    position = normalize_for_match(text).find(keyword)
    if position < 0:
        return None
    start = max(0, position - 120)
    return text[start : start + MAX_AUDIT_ITEM_CHARS].strip()


def build_fallback_audit(
    fragments: Sequence[ExtractedFragment], *, reason: str
) -> IssuerAuditContent:
    """Детерминированный аудит по правилам — без LLM, честно и воспроизводимо."""
    flags: list[AuditRedFlag] = []
    for kind in SECTION_KINDS:
        rule = _FALLBACK_RULES.get(kind)
        if rule is None:
            continue
        keywords, title = rule
        for fragment in fragments:
            if fragment.kind != kind:
                continue
            matched: str | None = None
            for keyword in keywords:
                matched = _sentence_with(fragment.text, keyword)
                if matched is not None:
                    break
            if matched is None:
                continue
            flags.append(
                AuditRedFlag(
                    text=title,
                    quote=matched,
                    source_section=fragment.kind,
                    page=fragment.page,
                    quote_verified=True,
                )
            )
            break
    sections = sorted({fragment.kind for fragment in fragments}, key=SECTION_KINDS.index)
    titles = ", ".join(SECTION_TITLES.get(kind, kind) for kind in sections) or "нет"
    risk_level: AuditRiskLevel = "medium" if flags else "unknown"
    verdict_text = (
        "Обнаружены потенциальные признаки кредитного риска (см. red_flags)."
        if flags
        else "Явных признаков кредитного риска правила не нашли."
    )
    summary = (
        f"Детерминированный аудит без LLM: {reason}. "
        f"Проанализировано фрагментов: {len(fragments)} (разделы: {titles}). {verdict_text}"
    )
    return IssuerAuditContent(
        risk_level=risk_level,
        summary=summary[:MAX_AUDIT_SUMMARY_CHARS].rstrip(),
        red_flags=tuple(flags[:MAX_AUDIT_FLAGS]),
    )
