"""Демонстрационный набор данных (реалистичные российские эмитенты и выпуски ЦФА).

Данные специально «зашиты» в код: скраперы ОИС и интеграция с ГИР БО/Мосбиржей
появятся на следующем этапе, а сквозной каркас должен работать уже сейчас.

Источники цифр: публичная отчётность эмитентов (порядок величин) и типичные
параметры размещений ЦФА 2025–2026 гг. Значения не являются инвестиционной
рекомендацией и используются только для демонстрации расчётов.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from domain.types import CouponType, LiquidityTier, ValidationStatus


@dataclass(frozen=True, slots=True)
class FinancialSeed:
    """Финансовый год эмитента."""

    year: int
    revenue: Decimal
    net_profit: Decimal
    total_debt: Decimal
    equity: Decimal
    active_lawsuits_sum: Decimal


@dataclass(frozen=True, slots=True)
class IssuerSeed:
    """Эмитент + его отчётность."""

    inn: str
    name: str
    short_name: str
    ogrn: str
    credit_rating: str | None
    financials: tuple[FinancialSeed, ...]

    @property
    def latest_financials(self) -> FinancialSeed:
        """Самый свежий отчётный год."""
        return max(self.financials, key=lambda item: item.year)


@dataclass(frozen=True, slots=True)
class IssueSeed:
    """Параметры выпуска ЦФА для сидирования."""

    ois_name: str
    external_id: str
    issuer_inn: str
    title: str
    coupon_type: CouponType
    nominal: Decimal
    issue_volume: Decimal
    placement_date: date
    maturity_date: date
    placement_price_percent: Decimal = Decimal("100")
    coupon_rate: Decimal | None = None
    floater_spread: Decimal | None = None
    assumed_key_rate: Decimal | None = None
    payments_per_year: int = 2
    is_qualified_only: bool = False
    has_call_option: bool = False
    validation_status: ValidationStatus = ValidationStatus.VALIDATED
    #: Дата предполагаемого исполнения call-опциона (график обрезается по ней)
    call_date: date | None = None


@dataclass(frozen=True, slots=True)
class MoexBondSeed:
    """Облигация эмитента на Мосбирже (бенчмарк)."""

    secid: str
    issuer_inn: str
    short_name: str
    ytm: Decimal
    maturity_date: date
    liquidity_tier: LiquidityTier


@dataclass(frozen=True, slots=True)
class RawDocumentSeed:
    """Снимок «сырого» ответа источника (демонстрация контура Raw)."""

    source: str
    external_id: str
    content_type: str
    payload: dict[str, Any]
    fetched_at: datetime
    tags: tuple[str, ...] = field(default_factory=tuple)


# ---------------------------------------------------------------------------
# Эмитенты
# ---------------------------------------------------------------------------
ISSUERS: tuple[IssuerSeed, ...] = (
    IssuerSeed(
        inn="8401005730",
        name="Публичное акционерное общество «Горно-металлургическая компания «Норильский никель»",
        short_name="Норникель",
        ogrn="1028400000298",
        credit_rating="ruAA+",
        financials=(
            FinancialSeed(
                year=2024,
                revenue=Decimal("1180000000000"),
                net_profit=Decimal("178000000000"),
                total_debt=Decimal("640000000000"),
                equity=Decimal("780000000000"),
                active_lawsuits_sum=Decimal("1450000000"),
            ),
            FinancialSeed(
                year=2023,
                revenue=Decimal("1124000000000"),
                net_profit=Decimal("209000000000"),
                total_debt=Decimal("590000000000"),
                equity=Decimal("720000000000"),
                active_lawsuits_sum=Decimal("980000000"),
            ),
        ),
    ),
    IssuerSeed(
        inn="3528000597",
        name="Публичное акционерное общество «Северсталь»",
        short_name="Северсталь",
        ogrn="1023501272931",
        credit_rating="ruAA",
        financials=(
            FinancialSeed(
                year=2024,
                revenue=Decimal("745000000000"),
                net_profit=Decimal("185000000000"),
                total_debt=Decimal("240000000000"),
                equity=Decimal("660000000000"),
                active_lawsuits_sum=Decimal("380000000"),
            ),
        ),
    ),
    IssuerSeed(
        inn="7736050003",
        name="Публичное акционерное общество «Газпром»",
        short_name="Газпром",
        ogrn="1027700070518",
        credit_rating="ruAA+",
        financials=(
            FinancialSeed(
                year=2024,
                revenue=Decimal("8540000000000"),
                net_profit=Decimal("1180000000000"),
                total_debt=Decimal("5200000000000"),
                equity=Decimal("15600000000000"),
                active_lawsuits_sum=Decimal("12400000000"),
            ),
        ),
    ),
    IssuerSeed(
        inn="7701234560",
        name="Общество с ограниченной ответственностью «Ритейл Факторинг»",
        short_name="Ритейл Факторинг",
        ogrn="1227700123456",
        credit_rating=None,
        financials=(
            FinancialSeed(
                year=2024,
                revenue=Decimal("780000000"),
                net_profit=Decimal("-95000000"),
                total_debt=Decimal("1240000000"),
                equity=Decimal("140000000"),
                active_lawsuits_sum=Decimal("210000000"),
            ),
        ),
    ),
)

# ---------------------------------------------------------------------------
# Выпуски ЦФА: фикс, флоатер (КС + спред), дисконт, call-опцион, высокий риск
# ---------------------------------------------------------------------------
ISSUES: tuple[IssueSeed, ...] = (
    IssueSeed(
        ois_name="Атомайз",
        external_id="ATZ-NN-01-2026",
        issuer_inn="8401005730",
        title="ЦФА «Норникель. Инвест-01» (фиксированный купон)",
        coupon_type=CouponType.FIXED,
        nominal=Decimal("1000"),
        issue_volume=Decimal("500000000"),
        placement_date=date(2026, 2, 10),
        maturity_date=date(2027, 2, 10),
        coupon_rate=Decimal("17.200000"),
        payments_per_year=2,
        validation_status=ValidationStatus.VALIDATED,
    ),
    IssueSeed(
        ois_name="Мастерчейн",
        external_id="MCH-GAZP-FLOT-02",
        issuer_inn="7736050003",
        title="ЦФА «Газпром. Флоатер-02» (КС + 1,75%)",
        coupon_type=CouponType.FLOATER,
        nominal=Decimal("1000"),
        issue_volume=Decimal("1200000000"),
        placement_date=date(2026, 3, 5),
        maturity_date=date(2028, 3, 5),
        floater_spread=Decimal("1.750000"),
        assumed_key_rate=Decimal("16.500000"),
        payments_per_year=4,
        is_qualified_only=True,
        validation_status=ValidationStatus.VALIDATED,
    ),
    IssueSeed(
        ois_name="Сбер ЦФА",
        external_id="SBER-CHMF-DISC-11",
        issuer_inn="3528000597",
        title="ЦФА «Северсталь. Дисконт-11» (6 месяцев, дисконт 9,5%)",
        coupon_type=CouponType.DISCOUNT,
        nominal=Decimal("1000"),
        issue_volume=Decimal("300000000"),
        placement_price_percent=Decimal("90.500000"),
        placement_date=date(2026, 1, 20),
        maturity_date=date(2026, 7, 20),
        payments_per_year=2,
        validation_status=ValidationStatus.VALIDATED,
    ),
    IssueSeed(
        ois_name="Атомайз",
        external_id="ATZ-CHMF-CALL-05",
        issuer_inn="3528000597",
        title="ЦФА «Северсталь. Инвест-05» (купон 19%, call-опцион через год)",
        coupon_type=CouponType.FIXED,
        nominal=Decimal("1000"),
        issue_volume=Decimal("250000000"),
        placement_date=date(2026, 4, 1),
        maturity_date=date(2029, 4, 1),
        coupon_rate=Decimal("19.000000"),
        payments_per_year=2,
        has_call_option=True,
        validation_status=ValidationStatus.VALIDATED,
        call_date=date(2027, 4, 1),
    ),
    IssueSeed(
        ois_name="Мастерчейн",
        external_id="MCH-RTF-2026-03",
        issuer_inn="7701234560",
        title="ЦФА «Ритейл Факторинг. Сеньор-03» (КС + 4,50%)",
        coupon_type=CouponType.FLOATER,
        nominal=Decimal("1000"),
        issue_volume=Decimal("120000000"),
        placement_date=date(2026, 5, 12),
        maturity_date=date(2027, 5, 12),
        floater_spread=Decimal("4.500000"),
        assumed_key_rate=Decimal("16.500000"),
        payments_per_year=4,
        is_qualified_only=True,
        validation_status=ValidationStatus.REQUIRES_REVIEW,
    ),
)

# ---------------------------------------------------------------------------
# Облигации Мосбиржи для расчёта премии за неликвидность
# ---------------------------------------------------------------------------
MOEX_BONDS: tuple[MoexBondSeed, ...] = (
    MoexBondSeed(
        secid="NNRK01",
        issuer_inn="8401005730",
        short_name="Норникель БО-01",
        ytm=Decimal("16.100000"),
        maturity_date=date(2028, 6, 15),
        liquidity_tier=LiquidityTier.HIGH,
    ),
    MoexBondSeed(
        secid="CHMF02",
        issuer_inn="3528000597",
        short_name="Северсталь БО-02",
        ytm=Decimal("16.850000"),
        maturity_date=date(2027, 11, 20),
        liquidity_tier=LiquidityTier.HIGH,
    ),
    MoexBondSeed(
        secid="GAZP10",
        issuer_inn="7736050003",
        short_name="Газпром БО-10",
        ytm=Decimal("15.400000"),
        maturity_date=date(2029, 2, 10),
        liquidity_tier=LiquidityTier.MEDIUM,
    ),
)

# ---------------------------------------------------------------------------
# Сырые документы: имитация выгрузок из ОИС и ГИР БО
# ---------------------------------------------------------------------------
_FETCHED_AT = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)

RAW_DOCUMENTS: tuple[RawDocumentSeed, ...] = (
    RawDocumentSeed(
        source="ois_atomize",
        external_id="ATZ-NN-01-2026",
        content_type="application/json",
        fetched_at=_FETCHED_AT,
        tags=("issue_decision",),
        payload={
            "source_url": "https://atomise.example/issues/ATZ-NN-01-2026",
            "ois": "Атомайз",
            "decision": {
                "number": "ЦФА-2026-0041",
                "date": "2026-02-03",
                "эмитент": "ПАО «ГМК «Норильский никель»",
                "инн": "8401005730",
                "номинал": "1000.00",
                "объём": "500 000 000.00",
                "ставка": "17,20% годовых",
                "периодичность": "2 раза в год",
                "дата_размещения": "10.02.2026",
                "дата_погашения": "10.02.2027",
                "call_опцион": "нет",
            },
            "text_excerpt": "Настоящим уведомляем о выпуске цифровых финансовых активов ...",
        },
    ),
    RawDocumentSeed(
        source="ois_masterchain",
        external_id="MCH-GAZP-FLOT-02",
        content_type="application/json",
        fetched_at=_FETCHED_AT,
        tags=("issue_decision", "floater"),
        payload={
            "source_url": "https://masterchain.example/dfa/MCH-GAZP-FLOT-02",
            "ois": "Мастерчейн",
            "decision": {
                "number": "MC-2026-0117",
                "date": "2026-02-25",
                "эмитент": "ПАО «Газпром»",
                "инн": "7736050003",
                "номинал": "1000.00",
                "объём": "1 200 000 000.00",
                "формула_купона": "Ключевая ставка Банка России + 1,75%",
                "периодичность": "ежеквартально",
                "только_квал": "да",
            },
            "text_excerpt": "Размер процентной ставки определяется как ключевая ставка ...",
        },
    ),
    RawDocumentSeed(
        source="gir_bo",
        external_id="8401005730/2024",
        content_type="application/json",
        fetched_at=_FETCHED_AT,
        tags=("financials",),
        payload={
            "inn": "8401005730",
            "year": 2024,
            "form": "bo_2024",
            "revenue_rub": "1180000000000",
            "net_profit_rub": "178000000000",
            "total_debt_rub": "640000000000",
            "equity_rub": "780000000000",
            "active_lawsuits_rub": "1450000000",
            "note": "Выжимка из бухгалтерской отчётности (ГИР БО), ручная нормализация",
        },
    ),
)
