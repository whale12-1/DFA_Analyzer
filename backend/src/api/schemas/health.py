"""Схемы health-check: liveness и readiness (реальные проверки зависимостей)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from api.schemas.common import ApiModel


class HealthLiveResponse(ApiModel):
    """Ответ liveness-пробника (процесс жив)."""

    status: Literal["ok"] = "ok"
    service: str = "dfa-analyzer-backend"
    version: str
    environment: str
    checked_at: datetime


class ComponentHealth(ApiModel):
    """Состояние отдельной зависимости."""

    status: Literal["ok", "error"]
    latency_ms: float | None = Field(default=None, description="Время проверки, мс")
    detail: str | None = Field(default=None, description="Текст ошибки, если есть")


class HealthReadyResponse(ApiModel):
    """Ответ readiness-пробника: готовность принимать трафик."""

    status: Literal["ok", "degraded"]
    components: dict[str, ComponentHealth]
    checked_at: datetime
