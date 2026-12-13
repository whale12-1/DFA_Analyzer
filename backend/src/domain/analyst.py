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
from collections.abc import Mapping
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from hashlib import sha256
from typing import Any, Final, Literal, cast, get_args

from domain.ratings import GRADE_INVESTMENT_MAX
from domain.types import CouponType, ExtractionStatus, RiskLevel

__all__ = [
    "MAX_CHECKLIST",
    "MAX_ITEM_CHARS",
    "MAX_PRO_LIST",
    "MAX_RED_FLAGS",
    "MAX_SUMMARY_CHARS",
    "MAX_VERDICT_LABEL",
    "MIN_CHECKLIST",
    "PROMPT_VERSION",
    "VERDICTS",
    "VERDICT_LABELS",
    "AnalystFacts",
    "AnalystFinancials",
    "AnalystLegalTerms",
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
    "verdict_label_for",
]

#: Версия промпта и схемы отчёта — часть ключа кэша (`issue_reports`).
#: v3: жёсткое разделение дебиторской задолженности и долговой нагрузки,
#: запрет на любые числа, которых нет в `AnalystFacts`.
PROMPT_VERSION: Final = "v3"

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


@dataclass(frozen=True, slots=True)
class AnalystRating:
    """Действующий кредитный рейтинг эмитента (консервативный из активных)."""

    agency: str
    code: str
    outlook: str | None = None
    grade: int | None = None
    has_negative_outlook: bool = False
    rating_date: date | None = None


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
class AnalystFacts:
    """Компактный снимок данных выпуска — единственный вход генерации отчёта."""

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
Ты — старший аналитик рынка цифровых финансовых активов (ЦФА) РФ. По фактам \
одного выпуска ты пишешь краткий отчёт о соотношении доходности и риска.

Жёсткие правила:
1. Единственный источник фактов — JSON в сообщении пользователя. Запрещено \
выдумывать числа, проценты, ставки, рейтинги, названия агентств, даты, \
события, оговорки и прогнозы, которых там нет.
2. Любую числовую величину приводи только точным значением из JSON (без \
«примерно», «около», «порядка»). Если поля в JSON нет или оно null — пиши \
«данных нет», не подставляй значение по памяти и не пересчитывай его.
3. Разделяй понятия: `receivables_to_revenue` и `receivables_yoy_percent` — \
это дебиторская задолженность (оборачиваемость и расчёты с покупателями), а \
НЕ долговая нагрузка и НЕ кредитный долг. Долговую нагрузку описывают только \
`debt_to_revenue`, `debt_to_equity`, `interest_coverage`, \
`short_term_debt_share` и `cash_to_short_term_debt`. Не называй рост \
дебиторки «ростом долга».
4. Обязательно отметь в red_flags отсутствие кредитного рейтинга \
(rating = null), отчётности ГИР БО (financials = null) и симуляции \
Монте-Карло (simulation = null; причина — в simulation_unavailable_reason).
5. Пиши строго на русском языке, кратко и по делу: без воды, без \
инвестиционных обещаний и без советов «покупать» или «продавать».
6. Не пересчитывай доходность и вероятности: используй готовые числа из JSON.

Верни ТОЛЬКО валидный JSON без markdown-обёртки, строго по схеме:
{
  "verdict": "attractive" | "neutral" | "cautious" | "high_risk",
  "verdict_label": "короткий русский заголовок, до 60 символов",
  "summary": "2-4 предложения резюме о соотношении доходности и риска",
  "pros": ["1-5 сильных сторон строго по фактам"],
  "red_flags": ["0-5 рисков и ограничений"],
  "checklist": ["2-4 конкретных пункта, что проверить перед покупкой"]
}
Допустимые значения verdict: attractive — доходность оправдывает риск; \
neutral — риск соразмерен доходности; cautious — данных мало или есть \
существенные ограничения; high_risk — риск дефолта или потерь высок. \
Пиши строго на русском языке. Никаких дополнительных ключей в JSON."""

_USER_PROMPT_PREFIX: Final = "Факты выпуска (единственный источник данных, JSON):\n"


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

    if facts.moex_bond_gspread_bps is not None:
        parts.append(
            f"Рыночный G-spread облигаций эмитента к ОФЗ — {facts.moex_bond_gspread_bps:.0f} б.п."
        )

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
