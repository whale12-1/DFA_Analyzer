"""Перечисления предметной области.

Домен — единственный владелец «словаря» значений: слои `db` и `api` импортируют
эти перечисления, но не наоборот.
"""

from __future__ import annotations

from enum import StrEnum


class CouponType(StrEnum):
    """Тип купона: фиксированный, плавающий (флоатер) или дисконтный выпуск."""

    FIXED = "fixed"
    FLOATER = "floater"
    DISCOUNT = "discount"


class FlowType(StrEnum):
    """Тип выплаты по выпуску с точки зрения инвестора."""

    COUPON = "coupon"
    REDEMPTION = "redemption"


class RiskLevel(StrEnum):
    """Уровень риска эмитента/выпуска («светофор»)."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

    @property
    def severity(self) -> int:
        """Числовой вес для сортировки (больше = рискованнее)."""
        return {"low": 1, "medium": 2, "high": 3}[self.value]


class ValidationStatus(StrEnum):
    """Статус валидации нормализованных данных выпуска."""

    DRAFT = "draft"
    VALIDATED = "validated"
    REQUIRES_REVIEW = "requires_review"
    REJECTED = "rejected"


class LiquidityTier(StrEnum):
    """Уровень ликвидности облигации на Мосбирже."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class PremiumClass(StrEnum):
    """Классификация премии ЦФА к доходности облигации того же эмитента."""

    CRITICAL = "critical_premium"  # >= 800 б.п.
    HIGH = "high_premium"  # 400..799 б.п.
    MODERATE = "moderate_premium"  # 150..399 б.п.
    INLINE = "in_line"  # -50..149 б.п.
    NEGATIVE = "negative_premium"  # < -50 б.п. (ЦФА дешевле облигации)


class SyncStatus(StrEnum):
    """Статус запуска синхронизации с источником (`sync_runs.status`)."""

    RUNNING = "running"
    SUCCESS = "success"
    FAILED = "failed"


class MarketSource(StrEnum):
    """Идентификаторы источников рыночных данных в `sync_runs.source`."""

    CBR = "cbr"
    MOEX = "moex"
    METRICS = "metrics"
