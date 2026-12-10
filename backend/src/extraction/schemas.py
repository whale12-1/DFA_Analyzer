"""Схема результата извлечения (Pydantic v2) — заготовка под Structured Outputs.

Зачем отдельная схема, если есть доменный DTO:

* Pydantic-схема — это **JSON Schema**, которую можно отдать LLM как
  ``response_format`` (Structured Outputs) без изменения домена;
* все числовые поля описаны строками (``Decimal`` не входит в JSON Schema
  Structured Outputs), поэтому значения не теряют точность при передаче;
* ``extra="forbid"`` заставляет модель не добавлять «свои» поля, а
  ``Literal``-коды оговорок ограничивают словарь юридических флагов.

Детерминированный экстрактор тоже возвращает эту схему — так оба пути
(локальные правила и будущий LLM) проходят через один и тот же контракт.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from domain.extraction import (
    LEGAL_CLAUSE_TITLES,
    ExtractedIssueTerms,
    LegalClauseCode,
    LegalClauseFlag,
)
from domain.money import ensure_decimal
from domain.types import CouponType

LEGAL_CLAUSE_LITERAL = Literal[
    "call_option",
    "put_option",
    "collateral_or_guarantee",
    "default_terms",
]
COUPON_TYPE_LITERAL = Literal["fixed", "floater", "discount"]


class ExtractedPdfClause(BaseModel):
    """Юридическая оговорка в терминах Structured Outputs."""

    model_config = ConfigDict(extra="forbid")

    code: LEGAL_CLAUSE_LITERAL = Field(description="Код оговорки")
    detected: bool | None = Field(
        default=None,
        description="true — найдена, false — явно отсутствует, null — не упомянута",
    )
    quote: str | None = Field(
        default=None, description="Короткая точная цитата из PDF (150–300 символов)"
    )
    page: int | None = Field(default=None, ge=1, description="Номер страницы PDF (с 1)")


class ExtractedPdfResult(BaseModel):
    """Плоский результат извлечения параметров выпуска.

    Схема специально «плоская» и без зависимых вложенных типов: так её проще
    отдавать модели как Structured Outputs и валидировать ответ. Признаки
    документа (страницы, символы, скан) добавляет :class:`PdfDocument`.
    """

    model_config = ConfigDict(extra="forbid")

    source_template: str | None = Field(
        default=None, description="Определённый шаблон документа (cfahub / tokeon)"
    )
    issuer_inn: str | None = Field(default=None, pattern=r"^\d{10}(\d{2})?$")
    issuer_ogrn: str | None = Field(default=None, pattern=r"^\d{13}(\d{2})?$")
    issuer_name: str | None = None
    issuer_short_name: str | None = None

    nominal: str | None = Field(default=None, description="Номинал одного ЦФА, ₽ (Decimal-строка)")
    quantity: int | None = Field(default=None, description="Количество выпускаемых ЦФА, шт.")
    issue_volume: str | None = Field(default=None, description="Объём выпуска, ₽ (Decimal-строка)")
    placement_price_percent: str | None = Field(
        default=None, description="Цена размещения, % от номинала (100 — по номиналу)"
    )
    coupon_type: COUPON_TYPE_LITERAL | None = None
    coupon_rate: str | None = Field(default=None, description="Ставка купона, % годовых")
    floater_spread: str | None = Field(default=None, description="Спред флоатера, п.п.")
    payments_per_year: int | None = Field(default=None, description="Количество купонов в год")
    placement_date: str | None = Field(
        default=None, description="Дата размещения, ISO (YYYY-MM-DD)"
    )
    maturity_date: str | None = Field(default=None, description="Дата погашения, ISO (YYYY-MM-DD)")
    payment_dates: list[str] = Field(
        default_factory=list, description="Даты купонных выплат, ISO (YYYY-MM-DD)"
    )
    is_qualified_only: bool | None = None
    legal_clauses: list[ExtractedPdfClause] = Field(default_factory=list)

    @classmethod
    def from_terms(cls, terms: ExtractedIssueTerms) -> ExtractedPdfResult:
        """Доменный DTO → схема (для логов, сохранения и Structured Outputs)."""

        def as_str(value: Decimal | None) -> str | None:
            return None if value is None else format(value, "f")

        return cls(
            source_template=terms.source_template,
            issuer_inn=terms.issuer_inn,
            issuer_ogrn=terms.issuer_ogrn,
            issuer_name=terms.issuer_name,
            issuer_short_name=terms.issuer_short_name,
            nominal=as_str(terms.nominal),
            quantity=terms.quantity,
            issue_volume=as_str(terms.issue_volume),
            placement_price_percent=as_str(terms.placement_price_percent),
            coupon_type=terms.coupon_type.value if terms.coupon_type is not None else None,
            coupon_rate=as_str(terms.coupon_rate),
            floater_spread=as_str(terms.floater_spread),
            payments_per_year=terms.payments_per_year,
            placement_date=terms.placement_date.isoformat() if terms.placement_date else None,
            maturity_date=terms.maturity_date.isoformat() if terms.maturity_date else None,
            payment_dates=[item.isoformat() for item in terms.payment_dates],
            is_qualified_only=terms.is_qualified_only,
            legal_clauses=[
                ExtractedPdfClause(
                    code=flag.code.value,
                    detected=flag.detected,
                    quote=flag.quote,
                    page=flag.page,
                )
                for flag in terms.legal_clauses
            ],
        )

    def to_terms(self) -> ExtractedIssueTerms:
        """Схема → доменный DTO (значения приводятся к ``Decimal``/``date``)."""

        def as_decimal(value: str | None) -> Decimal | None:
            return None if value in (None, "") else ensure_decimal(value)

        def as_date(value: str | None) -> date | None:
            return None if value in (None, "") else date.fromisoformat(value)

        clauses = tuple(
            LegalClauseFlag(
                code=LegalClauseCode(item.code),
                title=LEGAL_CLAUSE_TITLES[LegalClauseCode(item.code)],
                detected=item.detected,
                quote=item.quote,
                page=item.page,
            )
            for item in self.legal_clauses
        )
        return ExtractedIssueTerms(
            source_template=self.source_template,
            issuer_inn=self.issuer_inn,
            issuer_ogrn=self.issuer_ogrn,
            issuer_name=self.issuer_name,
            issuer_short_name=self.issuer_short_name,
            nominal=as_decimal(self.nominal),
            quantity=self.quantity,
            issue_volume=as_decimal(self.issue_volume),
            placement_price_percent=as_decimal(self.placement_price_percent),
            coupon_type=CouponType(self.coupon_type) if self.coupon_type else None,
            coupon_rate=as_decimal(self.coupon_rate),
            floater_spread=as_decimal(self.floater_spread),
            payments_per_year=self.payments_per_year,
            placement_date=as_date(self.placement_date),
            maturity_date=as_date(self.maturity_date),
            payment_dates=tuple(
                parsed for item in self.payment_dates if (parsed := as_date(item)) is not None
            ),
            is_qualified_only=self.is_qualified_only,
            legal_clauses=clauses,
        )

    def json_schema_for_llm(self) -> dict[str, Any]:
        """JSON Schema для ``response_format`` (Structured Outputs)."""
        return self.model_json_schema()


__all__ = [
    "COUPON_TYPE_LITERAL",
    "LEGAL_CLAUSE_LITERAL",
    "ExtractedPdfClause",
    "ExtractedPdfResult",
]
