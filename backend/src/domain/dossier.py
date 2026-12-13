"""Чистый домен досье эмитента: полная картина без I/O и без сети.

:class:`IssuerDossier` собирает всё, что сервисный слой знает об эмитенте:
краткую справку/историю компании, выпуски ЦФА с извлечёнными из PDF условиями,
финансовую отчётность и коэффициенты, результаты ИИ-аудита, кредитные рейтинги,
облигации Мосбиржи со спредами к ОФЗ и **наблюдаемые факты** детектора
(серийные займы, рефинансирование встык, рост стоимости фондирования,
рыночные спреды). Досье — единственный вход финального ИИ-анализа, поэтому
модель видит не отдельные агрегаты, а их источник и контекст.

Принципы:

* **никакого I/O** — модуль не знает про ORM, HTTP, файлы и настройки;
* **только Decimal** для денег и процентов (``float`` в домене запрещён);
* **честность** — отсутствие данных фиксируется явно (:attr:`CompanyProfileSection.status`,
  ``notes``), а не подменяется «средним» значением;
* **прозрачность фактов** — у каждого факта есть код, серьёзность и параметры,
  по которым он был найден.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Final, Literal

from domain.audit import AuditRiskLevel
from domain.debt_spiral import DebtSpiralSignal
from domain.ratings import NEGATIVE_OUTLOOKS, normalize_outlook
from domain.ratios import FinancialRatios, FinancialYear
from domain.scoring import RiskFactor
from domain.types import (
    CouponType,
    ExtractionStatus,
    LiquidityTier,
    RatingQuality,
    RiskLevel,
    RiskSeverity,
)

__all__ = [
    "CompanyProfileSection",
    "CompanyProfileStatus",
    "DossierAudit",
    "DossierFact",
    "DossierIssue",
    "DossierLegalTerm",
    "DossierMoexBond",
    "DossierRating",
    "IssuerDossier",
    "dossier_fact_summary",
    "extract_company_summary",
    "fact_from_signal",
    "merge_facts",
]

CompanyProfileStatus = Literal["ok", "missing", "unavailable"]

#: Минимальная длина предложения справки о компании (символов).
MIN_SUMMARY_SENTENCE_CHARS: Final = 35
#: Ключевые слова, по которым предложение похоже на описание компании.
PROFILE_KEYWORDS: Final[tuple[str, ...]] = (
    "компани",
    "основан",
    "является",
    "занимает",
    "осуществля",
    "деятельност",
    "истори",
    "производит",
    "оказыва",
    "банк",
    "группа",
    "холдинг",
    "эмитент",
    "энерг",
    "финанс",
    "лизинг",
    "страхов",
    "торгов",
    "строительств",
    "разработ",
)
_SENTENCE_BREAK: Final = re.compile(r"(?<=[.!?])\s+")
_WHITESPACE: Final = re.compile(r"\s+")


def extract_company_summary(
    text: str,
    *,
    max_sentences: int = 3,
    max_chars: int = 900,
) -> tuple[str, ...]:
    """Выбрать из текста короткие предложения о компании и её истории.

    Детерминированный отбор: предложения длиной от
    :data:`MIN_SUMMARY_SENTENCE_CHARS` до 320 символов, содержащие ключевые
    слова профиля. Если ключевых слов нет вовсе, берутся первые осмысленные
    предложения — это всё ещё дословный текст источника, без домыслов.
    """
    if not text.strip():
        return ()
    normalized = _WHITESPACE.sub(" ", text.replace("\r\n", " ")).strip()
    candidates: list[str] = []
    keyword_hits: list[str] = []
    for sentence in _SENTENCE_BREAK.split(normalized):
        cleaned = sentence.strip(" \t-•")
        if not MIN_SUMMARY_SENTENCE_CHARS <= len(cleaned) <= 320:
            continue
        lowered = cleaned.casefold().replace("ё", "е")
        if any(keyword in lowered for keyword in PROFILE_KEYWORDS):
            keyword_hits.append(cleaned)
        else:
            candidates.append(cleaned)
    selected = keyword_hits or candidates
    unique: list[str] = []
    seen: set[str] = set()
    total = 0
    for sentence in selected:
        key = sentence.casefold()
        if key in seen:
            continue
        if total + len(sentence) > max_chars:
            break
        seen.add(key)
        unique.append(sentence)
        total += len(sentence) + 1
        if len(unique) >= max_sentences:
            break
    return tuple(unique)


@dataclass(frozen=True, slots=True)
class CompanyProfileSection:
    """Краткая справка/история компании и честный статус её получения."""

    summary: str | None = None
    history: tuple[str, ...] = ()
    source: str = "none"
    source_url: str | None = None
    status: CompanyProfileStatus = "missing"
    reason: str | None = None
    fetched_at: datetime | None = None

    @property
    def has_content(self) -> bool:
        """Есть ли осмысленная справка (сводка или история)."""
        return self.status == "ok" and bool(self.summary or self.history)


@dataclass(frozen=True, slots=True)
class DossierLegalTerm:
    """Юридическая оговорка выпуска из PDF «Решение о выпуске»."""

    code: str
    title: str
    detected: bool | None = None
    quote: str | None = None
    page: int | None = None


@dataclass(frozen=True, slots=True)
class DossierIssue:
    """Выпуск ЦФА эмитента и извлечённые из PDF условия."""

    issue_id: int
    ois_name: str
    external_id: str
    title: str
    coupon_type: CouponType | None = None
    coupon_rate: Decimal | None = None
    floater_spread: Decimal | None = None
    placement_date: date | None = None
    maturity_date: date | None = None
    issue_volume: Decimal | None = None
    is_qualified_only: bool = False
    has_collateral: bool | None = None
    has_call_option: bool | None = None
    has_put_option: bool | None = None
    extraction_status: ExtractionStatus = ExtractionStatus.COMPLETE
    promised_xirr_pct: Decimal | None = None
    legal_terms: tuple[DossierLegalTerm, ...] = ()


@dataclass(frozen=True, slots=True)
class DossierRating:
    """Кредитный рейтинг эмитента из реестра агентства."""

    agency: str
    rating: str
    outlook: str | None = None
    grade: int | None = None
    quality: RatingQuality | None = None
    rating_date: date | None = None
    is_withdrawn: bool = False
    source_url: str | None = None

    @property
    def has_negative_outlook(self) -> bool:
        """Действующий рейтинг с негативным / развивающимся прогнозом."""
        if self.is_withdrawn:
            return False
        return normalize_outlook(self.outlook) in NEGATIVE_OUTLOOKS


@dataclass(frozen=True, slots=True)
class DossierMoexBond:
    """Облигация эмитента на Мосбирже с её спредом к кривой ОФЗ."""

    secid: str
    short_name: str
    ytm_percent: Decimal
    maturity_date: date
    liquidity_tier: LiquidityTier
    is_traded: bool = True
    turnover_rub: Decimal | None = None
    num_trades: int | None = None
    spread_to_ofz_bps: Decimal | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DossierFact:
    """Наблюдаемый факт досье: код, серьёзность, расшифровка и параметры."""

    code: str
    severity: RiskSeverity
    title: str
    detail: str
    source: str = "detector"
    params: Mapping[str, object] = field(default_factory=dict)


def fact_from_signal(signal: DebtSpiralSignal, *, source: str = "detector") -> DossierFact:
    """Превратить сигнал детектора в наблюдаемый факт досье."""
    return DossierFact(
        code=signal.code,
        severity=signal.severity,
        title=signal.title,
        detail=signal.detail,
        source=source,
        params=signal.params,
    )


@dataclass(frozen=True, slots=True)
class DossierAudit:
    """Сохранённый ИИ-аудит отчёта эмитента (только готовые факты)."""

    risk_level: AuditRiskLevel
    summary: str
    red_flags: tuple[str, ...] = ()
    source: str = "ollama"
    model_name: str = ""
    generated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class IssuerDossier:
    """Полное досье эмитента — единственный вход финального ИИ-анализа."""

    issuer_id: int
    inn: str
    name: str
    short_name: str | None
    ogrn: str | None
    company_profile: CompanyProfileSection
    ratings: tuple[DossierRating, ...] = ()
    financials: tuple[FinancialYear, ...] = ()
    ratios: FinancialRatios = field(default_factory=FinancialRatios)
    issues: tuple[DossierIssue, ...] = ()
    moex_bonds: tuple[DossierMoexBond, ...] = ()
    moex_gspread_bps: Decimal | None = None
    moex_bond_count: int | None = None
    facts: tuple[DossierFact, ...] = ()
    risk_level: RiskLevel = RiskLevel.MEDIUM
    risk_score: int = 0
    risk_factors: tuple[RiskFactor, ...] = ()
    audit: DossierAudit | None = None
    notes: tuple[str, ...] = ()
    generated_at: datetime | None = None

    @property
    def best_rating(self) -> DossierRating | None:
        """Лучший действующий рейтинг (минимальный грейд)."""
        active = [item for item in self.ratings if not item.is_withdrawn and item.grade is not None]
        return min(active, key=lambda item: item.grade or 0) if active else None

    @property
    def rating_code(self) -> str | None:
        """Актуальный рейтинг для отображения и промпта."""
        best = self.best_rating
        return best.rating if best is not None else None

    @property
    def is_investment_grade(self) -> bool:
        """Действующий рейтинг инвестиционного уровня (``BBB-`` и выше)."""
        best = self.best_rating
        return best is not None and best.grade is not None and best.grade <= 9

    @property
    def active_issues(self) -> tuple[DossierIssue, ...]:
        """Выпуски без погашения на дату формирования досье (или с неизвестной датой)."""
        if self.generated_at is None:
            return self.issues
        as_of = self.generated_at.date()
        return tuple(
            issue
            for issue in self.issues
            if issue.maturity_date is None or issue.maturity_date >= as_of
        )


def dossier_fact_summary(fact: DossierFact) -> str:
    """Короткая строка факта для deterministic-отчёта и логов."""
    return fact.detail or fact.title


def merge_facts(*groups: Sequence[DossierFact]) -> tuple[DossierFact, ...]:
    """Объединить факты, сохранив порядок и убрав точные дубликаты по коду/детали."""
    merged: list[DossierFact] = []
    seen: set[tuple[str, str]] = set()
    for group in groups:
        for fact in group:
            key = (fact.code, fact.detail)
            if key in seen:
                continue
            seen.add(key)
            merged.append(fact)
    return tuple(merged)
