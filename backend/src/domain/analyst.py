"""Чистый домен аналитических отчётов по выпускам ЦФА (без I/O, БД и сети).

Шаг 3В-3: отчёт отвечает на вопрос «каково соотношение доходности и риска
этого выпуска», оставаясь **честным к данным**. Сервис собирает
:class:`AnalystFacts` из нормализованных таблиц, LLM получает **только**
канонический JSON фактов и не имеет права придумывать числа. Если Ollama
недоступна или вернула невалидный ответ, используется детерминированный
:func:`build_fallback_report`: он строит тот же :class:`AnalystReportContent`
по правилам — без галлюцинаций и за микросекунды.

Принципы:

* **никакого I/O** — модуль не знает про ORM, HTTP, файлы и настройки;
* **только Decimal** для денег и процентов (``float`` в домене запрещён);
* **стабильный хэш** — :func:`compute_facts_hash` считается от канонического
  JSON (``sort_keys=True``), поэтому порядок ключей не влияет на ключ кэша
  `issue_reports`;
* **строгая схема** — :func:`parse_llm_report` нормализует и валидирует все
  поля ответа LLM; невалидный JSON не попадает в кэш.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from hashlib import sha256
from typing import TYPE_CHECKING, Any, Final, Literal, cast, get_args

from domain.ratings import GRADE_INVESTMENT_MAX
from domain.types import CouponType, ExtractionStatus, RiskLevel

if TYPE_CHECKING:  # pragma: no cover - только аннотации, без циклического импорта
    from domain.dossier import DossierIssue

__all__ = [
    "MAX_CHECKLIST",
    "MAX_ISSUES_OVERVIEW",
    "MAX_ITEM_CHARS",
    "MAX_PRO_LIST",
    "MAX_RED_FLAGS",
    "MAX_SUMMARY_CHARS",
    "MAX_VERDICT_LABEL",
    "MIN_CHECKLIST",
    "PROMPT_VERSION",
    "VERDICTS",
    "VERDICT_LABELS",
    "AnalystAuditSummary",
    "AnalystCompanyProfile",
    "AnalystDossierFact",
    "AnalystFacts",
    "AnalystFinancialYear",
    "AnalystFinancials",
    "AnalystIssueBrief",
    "AnalystIssueShare",
    "AnalystIssuesAggregate",
    "AnalystLegalTerms",
    "AnalystMoexBond",
    "AnalystRating",
    "AnalystReportContent",
    "AnalystReportError",
    "AnalystSimulation",
    "Verdict",
    "build_fallback_report",
    "build_ollama_messages",
    "canonical_facts_json",
    "compute_facts_hash",
    "parse_llm_report",
    "report_content_from_payload",
    "select_issue_briefs",
    "verdict_label_for",
]

#: Версия промпта и схемы отчёта — часть ключа кэша (`issue_reports`).
#: v4: полное досье эмитента (справка/история, выпуски, финансовые годы, аудит,
#: рейтинги, облигации MOEX и наблюдаемые факты) и требование взвешивать всю
#: совокупность данных, а не суммировать формальные совпадения дат.
PROMPT_VERSION: Final = "v4"

Verdict = Literal["attractive", "neutral", "cautious", "high_risk"]
#: Допустимые значения `verdict` (порядок — от лучшего к худшему).
VERDICTS: Final[tuple[str, ...]] = get_args(Verdict)

MAX_VERDICT_LABEL: Final = 60
MAX_SUMMARY_CHARS: Final = 1500
MAX_ITEM_CHARS: Final = 400
MAX_PRO_LIST: Final = 5
MAX_RED_FLAGS: Final = 5
MIN_CHECKLIST: Final = 2
MAX_CHECKLIST: Final = 4
#: Сколько выпусков эмитента попадает в промпт **детально**. Остальные видны
#: только через компактную сводку :class:`AnalystIssuesAggregate`: у крупных
#: эмитентов (Т-Банк, Сбер) десятки выпусков раздувают промпт и время генерации.
MAX_ISSUES_OVERVIEW: Final = 12


@dataclass(frozen=True, slots=True)
class AnalystRating:
    """Кредитный рейтинг эмитента (действующий или отозванный)."""

    agency: str
    code: str
    outlook: str | None = None
    grade: int | None = None
    has_negative_outlook: bool = False
    rating_date: date | None = None
    #: Рейтинг отозван: остаётся в досье как история, но не действует.
    is_withdrawn: bool = False
    #: Группа качества (`investment_prime` / `investment_mid` / ...).
    quality: str | None = None


@dataclass(frozen=True, slots=True)
class AnalystFinancials:
    """Ключевые мультипликаторы ГИР БО по последнему раскрытому году."""

    year: int | None = None
    revenue_rub: Decimal | None = None
    net_margin: Decimal | None = None
    debt_to_revenue: Decimal | None = None
    debt_to_equity: Decimal | None = None
    cash_to_short_term_debt: Decimal | None = None
    negative_equity: bool = False
    revenue_yoy_percent: Decimal | None = None
    #: Покрытие процентов (EBIT / проценты к уплате), x.
    interest_coverage: Decimal | None = None
    #: Доля краткосрочного долга в совокупном, 0..1.
    short_term_debt_share: Decimal | None = None
    #: Дебиторская задолженность к выручке, доля.
    receivables_to_revenue: Decimal | None = None
    #: Динамика дебиторской задолженности год к году, %.
    receivables_yoy_percent: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AnalystLegalTerms:
    """Юридические оговорки из PDF «Решение о выпуске»."""

    has_collateral: bool | None = None
    has_call_option: bool = False
    has_put_option: bool | None = None
    other_clauses: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AnalystSimulation:
    """Результат базовой симуляции Монте-Карло (только готовые числа)."""

    expected_xirr_pct: Decimal
    var_95_xirr_pct: Decimal
    default_probability_pct: Decimal
    pd_anchor_source: str
    assumed_recovery_rate_pct: Decimal
    drivers: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AnalystCompanyProfile:
    """Краткая справка/история компании из отчёта или публичного источника."""

    summary: str | None = None
    history: tuple[str, ...] = ()
    source: str = "none"
    source_url: str | None = None
    status: str = "missing"
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class AnalystFinancialYear:
    """Одна строка финансовой отчётности эмитента за год (только для досье)."""

    year: int
    revenue_rub: Decimal | None = None
    net_profit_rub: Decimal | None = None
    total_debt_rub: Decimal | None = None
    equity_rub: Decimal | None = None
    cash_rub: Decimal | None = None
    interest_expense_rub: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AnalystIssueBrief:
    """Краткая карточка другого выпуска эмитента (для контекста досье)."""

    external_id: str
    ois_name: str
    coupon_type: CouponType | None = None
    coupon_rate: Decimal | None = None
    placement_date: date | None = None
    maturity_date: date | None = None
    issue_volume: Decimal | None = None
    has_collateral: bool | None = None
    has_call_option: bool | None = None
    promised_xirr_pct: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AnalystIssueShare:
    """Одна группа сводки: сколько выпусков (тип купона или площадка ОИС)."""

    label: str
    count: int


@dataclass(frozen=True, slots=True)
class AnalystIssuesAggregate:
    """Компактная сводка по всей программе выпусков эмитента.

    Заменяет передачу десятков отдельных карточек в LLM: модель видит масштаб
    программы (выпуски, объёмы, диапазон ставок, распределение по типам купона
    и площадкам), а детали получает только по :data:`MAX_ISSUES_OVERVIEW` самым
    свежим/крупным выпускам в ``issues_overview``.
    """

    total: int = 0
    active: int = 0
    upcoming: int = 0
    matured: int = 0
    qualified_only: int = 0
    total_volume: Decimal | None = None
    min_coupon_rate: Decimal | None = None
    max_coupon_rate: Decimal | None = None
    by_coupon_type: tuple[AnalystIssueShare, ...] = ()
    by_ois: tuple[AnalystIssueShare, ...] = ()


@dataclass(frozen=True, slots=True)
class AnalystMoexBond:
    """Облигация эмитента на Мосбирже с ликвидностью и спредом к ОФЗ."""

    secid: str
    short_name: str
    ytm_percent: Decimal
    maturity_date: date
    liquidity_tier: str
    is_traded: bool = True
    turnover_rub: Decimal | None = None
    num_trades: int | None = None
    spread_to_ofz_bps: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AnalystDossierFact:
    """Наблюдаемый факт досье: код, серьёзность, источник и параметры."""

    code: str
    severity: str
    title: str
    detail: str
    source: str = "detector"
    params: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AnalystAuditSummary:
    """Сохранённый ИИ-аудит отчётности: уровень, резюме и красные флаги."""

    risk_level: str
    summary: str
    red_flags: tuple[str, ...] = ()
    source: str = "ollama"
    model_name: str = ""


@dataclass(frozen=True, slots=True)
class AnalystFacts:
    """Полный снимок досье эмитента и выпуска — единственный вход генерации отчёта."""

    issue_id: int
    ois_name: str
    external_id: str
    title: str
    issuer_name: str
    issuer_inn: str | None = None
    extraction_status: ExtractionStatus = ExtractionStatus.COMPLETE
    nominal: Decimal | None = None
    coupon_type: CouponType | None = None
    maturity_date: date | None = None
    promised_xirr_pct: Decimal | None = None
    risk_level: RiskLevel | None = None
    risk_score: int | None = None
    risk_reasons: tuple[str, ...] = ()
    rating: AnalystRating | None = None
    financials: AnalystFinancials | None = None
    legal: AnalystLegalTerms = field(default_factory=AnalystLegalTerms)
    simulation: AnalystSimulation | None = None
    simulation_unavailable_reason: str | None = None
    #: Медианный G-spread биржевых облигаций эмитента к кривой ОФЗ, б.п.
    moex_bond_gspread_bps: Decimal | None = None
    #: Сколько облигаций участвовало в расчёте рыночного спреда.
    moex_bond_count: int | None = None
    #: Полное досье: справка/история компании.
    company_profile: AnalystCompanyProfile = field(default_factory=AnalystCompanyProfile)
    #: Все рейтинги (действующие и отозванные) — история кредитного качества.
    ratings_all: tuple[AnalystRating, ...] = ()
    #: Финансовая отчётность по годам (новые первыми, не более 5 лет).
    financial_years: tuple[AnalystFinancialYear, ...] = ()
    #: Компактная сводка по всей программе выпусков (все выпуски эмитента).
    issues_aggregate: AnalystIssuesAggregate = field(default_factory=AnalystIssuesAggregate)
    #: Детали только по самым свежим/крупным выпускам (не более 12); целевой
    #: выпуск при анализе конкретной бумаги включается гарантированно.
    issues_overview: tuple[AnalystIssueBrief, ...] = ()
    #: Список облигаций эмитента на Мосбирже с ликвидностью и спредом к ОФЗ.
    moex_bonds: tuple[AnalystMoexBond, ...] = ()
    #: Наблюдаемые факты детектора/рынка/аудита с параметрами.
    dossier_facts: tuple[AnalystDossierFact, ...] = ()
    #: Результат сохранённого ИИ-аудита отчётности (``None`` — аудита нет).
    audit: AnalystAuditSummary | None = None
    #: Чего в досье нет (честная фиксация отсутствия данных).
    dossier_notes: tuple[str, ...] = ()


def _issue_brief(issue: DossierIssue) -> AnalystIssueBrief:
    """Карточка выпуска досье → компактный контекст для промпта."""
    return AnalystIssueBrief(
        external_id=issue.external_id,
        ois_name=issue.ois_name,
        coupon_type=issue.coupon_type,
        coupon_rate=issue.coupon_rate,
        placement_date=issue.placement_date,
        maturity_date=issue.maturity_date,
        issue_volume=issue.issue_volume,
        has_collateral=issue.has_collateral,
        has_call_option=issue.has_call_option,
        promised_xirr_pct=issue.promised_xirr_pct,
    )


def select_issue_briefs(
    issues: Sequence[DossierIssue],
    *,
    current_issue_id: int,
    limit: int = MAX_ISSUES_OVERVIEW,
    current_brief: AnalystIssueBrief | None = None,
) -> tuple[AnalystIssueBrief, ...]:
    """Выбрать до ``limit`` выпусков для детализированного контекста LLM.

    Приоритет — **самые свежие и крупные** выпуски (дата размещения, затем дата
    погашения, затем объём). Целевой выпуск анализа включается всегда: если он
    есть в досье — первым, если досье обрезано лимитом — через ``current_brief``,
    собранный сервисом из ORM напрямую.

    Функция чистая: только переданные выпуски, без БД, сети и системных часов.
    """
    if limit <= 0:
        return ()
    selected: list[AnalystIssueBrief] = []
    seen: set[str] = set()

    def _add(brief: AnalystIssueBrief) -> None:
        if len(selected) >= limit or brief.external_id in seen:
            return
        seen.add(brief.external_id)
        selected.append(brief)

    current = next((issue for issue in issues if issue.issue_id == current_issue_id), None)
    if current is not None:
        _add(_issue_brief(current))
    elif current_brief is not None:
        _add(current_brief)

    ordered = sorted(
        issues,
        key=lambda issue: (
            issue.placement_date or issue.maturity_date or date.min,
            issue.issue_volume or Decimal(0),
        ),
        reverse=True,
    )
    for issue in ordered:
        _add(_issue_brief(issue))
    return tuple(selected)


@dataclass(frozen=True, slots=True)
class AnalystReportContent:
    """Структурированный отчёт: вердикт, резюме, плюсы, риски и чек-лист."""

    verdict: Verdict
    verdict_label: str
    summary: str
    pros: tuple[str, ...]
    red_flags: tuple[str, ...]
    checklist: tuple[str, ...]

    def to_payload(self) -> dict[str, Any]:
        """JSONB-представление отчёта (для `issue_reports.report_json`)."""
        return {
            "verdict": self.verdict,
            "verdict_label": self.verdict_label,
            "summary": self.summary,
            "pros": list(self.pros),
            "red_flags": list(self.red_flags),
            "checklist": list(self.checklist),
        }


class AnalystReportError(ValueError):
    """Ответ LLM не соответствует схеме отчёта (или пуст).

    Наследник ``ValueError``: сервисный слой ловит его и переключается на
    детерминированный отчёт, поэтому битый ответ модели не попадает в кэш
    и не превращается в HTTP 500.
    """


def _jsonable(value: object) -> object:
    """Привести доменное значение к JSON-совместимому виду без потери смысла."""
    if is_dataclass(value) and not isinstance(value, type):
        instance: Any = value
        return {item.name: _jsonable(getattr(instance, item.name)) for item in fields(instance)}
    if isinstance(value, Decimal):
        # Одинаковые по значению Decimal с разной экспонентой дают один текст:
        # Decimal("18.20") и Decimal("18.2") → "18.2".
        return format(value.normalize(), "f")
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return value


def canonical_facts_json(facts: AnalystFacts) -> str:
    """Канонический JSON фактов: стабильный порядок ключей, UTF-8, без пробелов."""
    return json.dumps(
        _jsonable(facts),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def compute_facts_hash(facts: AnalystFacts) -> str:
    """SHA-256 канонического JSON фактов — ключ кэша отчёта.

    Хэш не зависит от порядка ключей (``sort_keys=True``), но меняется при
    любом изменении фактов: рейтинга, БФО, оговорок или результата симуляции.
    """
    return sha256(canonical_facts_json(facts).encode("utf-8")).hexdigest()


_FENCE_RE: Final = re.compile(r"```(?:json)?\s*(?P<body>.*?)\s*```", re.DOTALL | re.IGNORECASE)


def _extract_json_object(raw_text: str) -> dict[str, object]:
    """Вырезать JSON-объект из ответа LLM (в том числе из ```json-обёртки)."""
    text = raw_text.strip()
    if not text:
        raise AnalystReportError("LLM вернула пустой ответ")
    match = _FENCE_RE.search(text)
    if match is not None:
        text = match.group("body").strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        raise AnalystReportError("В ответе LLM не найден JSON-объект")
    try:
        parsed: object = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise AnalystReportError(
            f"Некорректный JSON от LLM: {exc.msg} (позиция {exc.pos})"
        ) from exc
    if not isinstance(parsed, dict):
        raise AnalystReportError("Корень ответа LLM должен быть JSON-объектом")
    return parsed


def _clean_text(value: object, *, name: str, max_chars: int) -> str:
    """Строка без лишних пробелов; пустая или не строка — ошибка схемы."""
    if not isinstance(value, str):
        raise AnalystReportError(f"Поле «{name}» должно быть строкой")
    cleaned = " ".join(value.split())
    if not cleaned:
        raise AnalystReportError(f"Поле «{name}» пустое")
    return cleaned[:max_chars].rstrip()


def _clean_items(
    payload: Mapping[str, object],
    *,
    name: str,
    min_items: int,
    max_items: int,
) -> tuple[str, ...]:
    """Список строк без пустых элементов с проверкой количества."""
    raw = payload.get(name)
    if raw is None and min_items == 0:
        return ()
    if not isinstance(raw, list):
        raise AnalystReportError(f"Поле «{name}» должно быть массивом строк")
    items: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise AnalystReportError(f"Элементы «{name}» должны быть строками")
        cleaned = " ".join(item.split())
        if cleaned:
            items.append(cleaned[:MAX_ITEM_CHARS].rstrip())
    if len(items) < min_items:
        raise AnalystReportError(f"В «{name}» нужно минимум {min_items} пункт(а/ов)")
    return tuple(items[:max_items])


def report_content_from_payload(payload: Mapping[str, object]) -> AnalystReportContent:
    """Строгая валидация отчёта из уже разобранного JSON (LLM или кэш).

    ``verdict_label`` **не берётся из ответа LLM**: заголовок формируется
    детерминированно из ``verdict`` (:func:`verdict_label_for`), поэтому
    модель не может подписать «attractive» заголовком «высокий риск».
    Контракт ответа не меняется: поле ``verdict_label`` остаётся строкой.
    """
    raw_verdict = payload.get("verdict")
    if not isinstance(raw_verdict, str):
        raise AnalystReportError("Поле «verdict» отсутствует или не является строкой")
    verdict = raw_verdict.strip().casefold()
    if verdict not in VERDICTS:
        allowed = ", ".join(VERDICTS)
        raise AnalystReportError(f"Недопустимый verdict «{raw_verdict}»; ожидается: {allowed}")
    typed_verdict = cast(Verdict, verdict)
    return AnalystReportContent(
        verdict=typed_verdict,
        verdict_label=verdict_label_for(typed_verdict),
        summary=_clean_text(payload.get("summary"), name="summary", max_chars=MAX_SUMMARY_CHARS),
        pros=_clean_items(payload, name="pros", min_items=1, max_items=MAX_PRO_LIST),
        red_flags=_clean_items(payload, name="red_flags", min_items=0, max_items=MAX_RED_FLAGS),
        checklist=_clean_items(
            payload, name="checklist", min_items=MIN_CHECKLIST, max_items=MAX_CHECKLIST
        ),
    )


def parse_llm_report(raw_text: str) -> AnalystReportContent:
    """Разобрать и провалидировать ответ LLM строго по схеме отчёта."""
    return report_content_from_payload(_extract_json_object(raw_text))


_SYSTEM_PROMPT: Final = """\
Ты — старший аналитик рынка цифровых финансовых активов (ЦФА) РФ. На вход ты \
получаешь полное досье эмитента и выпуска и пишешь краткий отчёт о \
соотношении доходности и риска.

Жёсткие правила:
1. Единственный источник фактов — JSON досье в сообщении пользователя. \
Запрещено выдумывать числа, проценты, ставки, рейтинги, названия агентств, \
даты, события, историю компании, оговорки и прогнозы, которых там нет.
2. Итоговый вывод формируй по **всей совокупности данных**: финансы и \
коэффициенты, кредитные рейтинги (включая историю и отозванные), облигации \
MOEX с ликвидностью и спредом к ОФЗ, аудит отчётности, выпуски ЦФА и \
наблюдаемые факты. Взвешивай силу эмитента и реальные риски, а не механически \
складывай формальные признаки.
3. `dossier_facts` с кодами `serial_borrowing`, `refinancing_back_to_back`, \
`funding_cost_growth`, `dfa_volume_high` — это наблюдаемые факты программы \
фондирования (серийные выпуски, рефинансирование встык, рост ставки). Для \
крупного эмитента или эмитента с инвестиционным рейтингом (см. `ratings_all`, \
`rating`, `company_profile`) они не являются высоким риском сами по себе: \
не называй регулярные или стыковые выпуски причиной \
«высокого риска», если в досье нет финансовых/рыночных подтверждений \
(`debt_to_revenue`, `interest_coverage`, `market_gspread_*`, аудит, \
`dossier_notes`).
4. Любую числовую величину приводи только точным значением из JSON (без \
«примерно», «около», «порядка»). Если поля нет или оно null — пиши «данных \
нет», не подставляй значение по памяти и не пересчитывай его.
5. Разделяй понятия: `receivables_to_revenue` и `receivables_yoy_percent` — \
это дебиторская задолженность (оборачиваемость и расчёты с покупателями), а \
НЕ долговая нагрузка и НЕ кредитный долг. Долговую нагрузку описывают только \
`debt_to_revenue`, `debt_to_equity`, `interest_coverage`, \
`short_term_debt_share`, `cash_to_short_term_debt` и облигации/кредиты.
6. Явно указывай противоречия и нехватку данных: если `rating`, `financials`, \
`company_profile.status != "ok"`, `audit` или `simulation` отсутствуют — \
скажи это прямо и не делай выводов из отсутствия. `dossier_notes` содержит \
честный перечень пробелов.
7. Пиши строго на русском языке, кратко и по делу: без воды, без \
инвестиционных обещаний и без советов «покупать» или «продавать».
8. Не пересчитывай доходность и вероятности: используй готовые числа из JSON.

Верни ТОЛЬКО валидный JSON без markdown-обёртки, строго по схеме:
{
  "verdict": "attractive" | "neutral" | "cautious" | "high_risk",
  "verdict_label": "короткий русский заголовок, до 60 символов",
  "summary": "2-4 предложения резюме по всей совокупности данных досье",
  "pros": ["1-5 сильных сторон строго по фактам"],
  "red_flags": ["0-5 рисков и ограничений"],
  "checklist": ["2-4 конкретных пункта, что проверить перед покупкой"]
}
Допустимые значения verdict: attractive — доходность оправдывает риск; \
neutral — риск соразмерен доходности; cautious — данных мало или есть \
существенные ограничения; high_risk — риск дефолта или потерь высок. \
Пиши строго на русском языке. Никаких дополнительных ключей в JSON."""

_USER_PROMPT_PREFIX: Final = "Досье эмитента и выпуска (единственный источник данных, JSON):\n"


def build_ollama_messages(facts: AnalystFacts) -> list[dict[str, str]]:
    """Системный и пользовательский промпты для Ollama (строго на русском).

    Пользовательское сообщение — канонический JSON фактов: модель не получает
    ни доступа к БД, ни возможности «дофантазировать» недостающие данные.
    """
    return [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _USER_PROMPT_PREFIX + canonical_facts_json(facts)},
    ]


#: Заголовки вердиктов — единственный источник `verdict_label` в отчёте.
VERDICT_LABELS: Final[dict[str, str]] = {
    "attractive": "Доходность оправдывает риск",
    "neutral": "Риск соразмерен доходности",
    "cautious": "Требуется дополнительная проверка",
    "high_risk": "Высокий риск потерь",
}


def verdict_label_for(verdict: Verdict) -> str:
    """Детерминированный заголовок вердикта (не доверяем строке от LLM).

    LLM может вернуть любой ``verdict_label`` (например, «Высокий риск» при
    ``verdict="attractive"``); такие противоречия не попадают в отчёт, кэш и
    API. Поле остаётся в контракте для обратной совместимости.
    """
    return VERDICT_LABELS[verdict]


_VERDICT_CLOSING: Final[dict[str, str]] = {
    "attractive": "Соотношение доходности и риска выглядит сбалансированным.",
    "neutral": "Доходность соразмерна принятому риску.",
    "cautious": "Перед покупкой нужна дополнительная проверка данных.",
    "high_risk": "Доходность не компенсирует высокую вероятность дефолта или потерь.",
}


def _choose_verdict(facts: AnalystFacts) -> Verdict:
    """Детерминированный вердикт по правилам (без LLM и без случайности)."""
    simulation = facts.simulation
    pd_pct = None if simulation is None else simulation.default_probability_pct
    if facts.risk_level is RiskLevel.HIGH:
        return "high_risk"
    if facts.audit is not None and facts.audit.risk_level == "high":
        return "cautious"
    if facts.financials is not None and facts.financials.negative_equity:
        return "high_risk"
    if pd_pct is not None and pd_pct >= Decimal("8"):
        return "high_risk"
    if facts.promised_xirr_pct is None:
        return "cautious"
    if facts.rating is None or facts.financials is None or simulation is None:
        return "cautious"
    if facts.rating.has_negative_outlook:
        return "cautious"
    if pd_pct is not None and pd_pct >= Decimal("3"):
        return "cautious"
    if (
        facts.rating.grade is not None
        and facts.rating.grade <= GRADE_INVESTMENT_MAX
        and pd_pct is not None
        and pd_pct < Decimal("1")
    ):
        return "attractive"
    return "neutral"


def _build_summary(facts: AnalystFacts, verdict: Verdict) -> str:
    """Резюме из 2–4 предложений строго по фактам (числа — только из JSON)."""
    parts: list[str] = []
    promised = facts.promised_xirr_pct
    if promised is None:
        parts.append(
            "Материализованная доходность выпуска отсутствует, поэтому доходность не оценивалась."
        )
    elif facts.simulation is not None:
        simulation = facts.simulation
        parts.append(
            f"Обещанная доходность выпуска — {promised:.2f}% годовых; по сценариям "
            f"Монте-Карло ожидаемая доходность {simulation.expected_xirr_pct:.2f}%, "
            f"VaR 95% — {simulation.var_95_xirr_pct:.2f}%, вероятность дефолта на "
            f"горизонте — {simulation.default_probability_pct:.2f}%."
        )
    else:
        parts.append(f"Обещанная доходность выпуска — {promised:.2f}% годовых.")

    if facts.simulation is None:
        reason = facts.simulation_unavailable_reason or "причина не указана"
        parts.append(f"Симуляция Монте-Карло недоступна: {reason}.")

    if facts.rating is None:
        parts.append("Действующего кредитного рейтинга эмитента нет.")
    else:
        outlook = f", прогноз «{facts.rating.outlook}»" if facts.rating.outlook else ""
        parts.append(
            f"Действующий рейтинг эмитента — {facts.rating.code} ({facts.rating.agency}){outlook}."
        )

    if facts.financials is None:
        parts.append("Годовая бухгалтерская отчётность в ГИР БО не загружена.")
    else:
        year = facts.financials.year
        period = f" за {year} год" if year is not None else ""
        parts.append(f"Отчётность ГИР БО{period} учтена в оценке.")

    profile = facts.company_profile
    if profile.status == "ok":
        source = profile.source or "источник не указан"
        parts.append(f"Краткая справка о компании получена из источника «{source}».")
    elif profile.status == "unavailable":
        reason = profile.reason or "причина не указана"
        parts.append(f"Публичная справка о компании недоступна: {reason}.")
    else:
        parts.append("Краткая справка о компании в досье отсутствует.")

    if facts.moex_bonds:
        low_liquidity = sum(1 for bond in facts.moex_bonds if bond.liquidity_tier == "low")
        parts.append(
            f"В досье {len(facts.moex_bonds)} облигаций эмитента на Мосбирже"
            + (f", из них {low_liquidity} с низкой ликвидностью" if low_liquidity else "")
            + "."
        )

    if facts.audit is not None:
        parts.append(
            f"ИИ-аудит отчётности: уровень {facts.audit.risk_level}, "
            f"красных флагов — {len(facts.audit.red_flags)}."
        )

    if facts.moex_bond_gspread_bps is not None:
        parts.append(
            f"Рыночный G-spread облигаций эмитента к ОФЗ — {facts.moex_bond_gspread_bps:.0f} б.п."
        )

    if facts.dossier_notes:
        parts.append("Пробелы в данных: " + "; ".join(facts.dossier_notes[:2]) + ".")

    parts.append(_VERDICT_CLOSING[verdict])
    return " ".join(parts)[:MAX_SUMMARY_CHARS].rstrip()


def _build_pros(facts: AnalystFacts) -> tuple[str, ...]:
    """1–5 сильных сторон, каждая — подтверждена конкретным фактом JSON."""
    pros: list[str] = []
    rating = facts.rating
    if rating is not None:
        outlook = f", прогноз «{rating.outlook}»" if rating.outlook else ""
        pros.append(f"Действующий рейтинг {rating.code}{outlook} подтверждает кредитное качество")
    if facts.legal.has_collateral is True:
        pros.append(
            "Выпуск обеспечен залогом или поручительством — выше ожидаемое возмещение при дефолте"
        )
    simulation = facts.simulation
    if simulation is not None:
        if simulation.default_probability_pct < Decimal("3"):
            pros.append(
                f"Вероятность дефолта на горизонте невысока — "
                f"{simulation.default_probability_pct:.2f}%"
            )
        promised = facts.promised_xirr_pct
        if promised is not None and simulation.expected_xirr_pct >= promised * Decimal("0.95"):
            pros.append(
                f"Ожидаемая доходность близка к обещанной: "
                f"{simulation.expected_xirr_pct:.2f}% против {promised:.2f}%"
            )
    financials = facts.financials
    if financials is not None:
        if financials.net_margin is not None and financials.net_margin > 0:
            margin_pct = financials.net_margin * Decimal(100)
            pros.append(
                f"Эмитент прибылен: чистая маржа {margin_pct:.2f}% за {financials.year} год"
            )
        if financials.debt_to_revenue is not None and financials.debt_to_revenue < Decimal("1.5"):
            pros.append(
                f"Умеренная долговая нагрузка: долг/выручка {financials.debt_to_revenue:.2f}"
            )
        if financials.revenue_yoy_percent is not None and financials.revenue_yoy_percent > 0:
            pros.append(f"Выручка растёт год к году: +{financials.revenue_yoy_percent:.2f}%")
        if financials.interest_coverage is not None and financials.interest_coverage >= Decimal(
            "4"
        ):
            pros.append(
                f"Проценты покрываются прибылью с запасом: {financials.interest_coverage:.2f}x"
            )
    if facts.company_profile.status == "ok":
        source_note = (
            f" (источник: {facts.company_profile.source})" if facts.company_profile.source else ""
        )
        pros.append("Есть подтверждённая справка о компании" + source_note)
    if facts.audit is not None and facts.audit.risk_level == "low" and not facts.audit.red_flags:
        pros.append("ИИ-аудит отчётности не выявил красных флагов")
    if facts.moex_bonds:
        liquid = [
            bond for bond in facts.moex_bonds if bond.is_traded and bond.liquidity_tier != "low"
        ]
        if liquid:
            pros.append(f"У эмитента есть ликвидные облигации на Мосбирже ({len(liquid)} шт.)")
    if facts.moex_bond_gspread_bps is not None and facts.moex_bond_gspread_bps <= Decimal("300"):
        pros.append(
            "Рынок оценивает кредитный риск умеренно: G-spread облигаций "
            f"{facts.moex_bond_gspread_bps:.0f} б.п. к ОФЗ"
        )
    if not pros and facts.promised_xirr_pct is not None:
        pros.append(
            f"Обещанная доходность {facts.promised_xirr_pct:.2f}% годовых зафиксирована "
            "в параметрах выпуска"
        )
    if not pros:
        pros.append("Параметры выпуска сохранены в карточке — отчёт построен по доступным данным")
    return tuple(pros[:MAX_PRO_LIST])


def _build_red_flags(facts: AnalystFacts) -> tuple[str, ...]:
    """0–5 рисков; отсутствие рейтинга, БФО и симуляции — в первых строках."""
    flags: list[str] = []
    if facts.rating is None:
        flags.append(
            "Нет действующего кредитного рейтинга — кредитное качество не подтверждено агентством"
        )
    if facts.financials is None:
        flags.append("Нет годовой БФО ГИР БО — долговая нагрузка и рентабельность не проверены")
    if facts.simulation is None:
        reason = facts.simulation_unavailable_reason or "причина не указана"
        flags.append(
            f"Симуляция Монте-Карло недоступна ({reason}) — "
            "риск-скорректированная доходность не рассчитана"
        )
    rating = facts.rating
    if rating is not None and rating.has_negative_outlook:
        flags.append(f"Негативный прогноз по рейтингу {rating.code} — возможен пересмотр вниз")
    if facts.financials is not None and facts.financials.negative_equity:
        flags.append("Отрицательный собственный капитал эмитента по последней отчётности")
    if facts.moex_bond_gspread_bps is not None and facts.moex_bond_gspread_bps >= Decimal("600"):
        flags.append(
            "Рынок оценивает риск высоко: G-spread облигаций эмитента "
            f"{facts.moex_bond_gspread_bps:.0f} б.п. к ОФЗ"
        )
    if facts.legal.has_call_option:
        flags.append(
            "Call-опцион: эмитент может выкупить выпуск досрочно — "
            "доходность до погашения не гарантирована"
        )
    simulation = facts.simulation
    if simulation is not None:
        if simulation.default_probability_pct >= Decimal("5"):
            flags.append(
                f"Высокая вероятность дефолта на горизонте — "
                f"{simulation.default_probability_pct:.2f}%"
            )
        if simulation.var_95_xirr_pct < 0:
            flags.append(
                f"VaR 95% отрицательный ({simulation.var_95_xirr_pct:.2f}%): "
                "в худших 5% сценариев инвестор в убытке"
            )
    if facts.risk_level is RiskLevel.HIGH:
        flags.append("Скоринг эмитента — высокий уровень риска")
    if facts.audit is not None and facts.audit.risk_level in {"high", "medium"}:
        flags.append(
            f"ИИ-аудит отчётности: уровень {facts.audit.risk_level}, "
            f"красных флагов {len(facts.audit.red_flags)}"
        )
    if facts.legal.has_collateral is not True and len(flags) < 3:
        flags.append("Обеспечение (залог или поручительство) в документах не подтверждено")
    return tuple(flags[:MAX_RED_FLAGS])


def _build_checklist(facts: AnalystFacts) -> tuple[str, ...]:
    """2–4 конкретных пункта проверки перед покупкой."""
    items: list[str] = [
        "Сверить график выплат, номинал и дату погашения с PDF «Решение о выпуске»."
    ]
    if facts.legal.has_call_option:
        items.append(
            "Уточнить даты и условия call-опциона: досрочный выкуп меняет фактическую доходность."
        )
    if facts.rating is None:
        items.append(
            "Проверить, присвоен ли эмитенту рейтинг АКРА или Эксперт РА "
            "и когда было последнее рейтинговое действие."
        )
    if facts.financials is None:
        items.append("Найти годовую БФО эмитента (выручка, долг, капитал): в ГИР БО данных нет.")
    if facts.coupon_type is CouponType.FLOATER:
        items.append(
            "Учесть, что купон флоатера привязан к ключевой ставке — "
            "будущие выплаты не фиксированы."
        )
    if facts.simulation is not None:
        items.append(
            "Проверить стресс-сценарии симуляции: сдвиг ключевой ставки и падение выручки."
        )
    if facts.company_profile.status != "ok":
        items.append(
            "Найти историю и профиль компании по открытым источникам: в досье справки нет."
        )
    if facts.moex_bonds:
        items.append("Сверить облигации MOEX: ликвидность (сделки/оборот), спред к ОФЗ и выбросы.")
    if facts.audit is not None and facts.audit.red_flags:
        items.append("Проверить красные флаги ИИ-аудита отчётности и их цитаты.")
    items.append("Оценить ликвидность: объём выпуска и возможность выйти из позиции до погашения.")
    return tuple(items[:MAX_CHECKLIST])


def build_fallback_report(facts: AnalystFacts) -> AnalystReportContent:
    """Детерминированный отчёт по правилам — работает без LLM и без сети.

    Используется, когда Ollama недоступна/отключена или вернула невалидный
    JSON. Все формулировки опираются только на переданные факты: отсутствие
    данных называется прямо, а не маскируется «средними» значениями.
    """
    verdict = _choose_verdict(facts)
    return AnalystReportContent(
        verdict=verdict,
        verdict_label=verdict_label_for(verdict),
        summary=_build_summary(facts, verdict),
        pros=_build_pros(facts),
        red_flags=_build_red_flags(facts),
        checklist=_build_checklist(facts),
    )
