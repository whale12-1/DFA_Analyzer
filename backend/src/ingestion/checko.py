"""Клиент Checko API v2 (`/v2/legal-cases`, `/v2/bankruptcy-messages`).

Использует корневые агрегаты ответа Checko (``ЗапВсего`` и ``ОбщСуммИск``) с
фильтрами ``role=defendant``, ``date_from``/``date_to``, ``type=Б`` и
``claim_amount_from`` (для банков), поэтому каждое окно считается **одним**
запросом без постраничного скачивания всех дел.

При отсутствии ``CHECKO_API_KEY`` клиент не падает и возвращает ``None``:
мониторинг продолжает работать на бесплатном Федресурсе.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Final

import structlog

from domain.money import ZERO
from ingestion.http import MarketHttpClient, MarketHttpError

logger = structlog.get_logger(__name__)

CHECKO_LEGAL_CASES_URL: Final = "https://api.checko.ru/v2/legal-cases"
CHECKO_BANKRUPTCY_URL: Final = "https://api.checko.ru/v2/bankruptcy-messages"


@dataclass(frozen=True, slots=True)
class LegalCasesAggregate:
    """Агрегированные показатели ответа ``/v2/legal-cases``."""

    total_count: int
    total_sum: Decimal
    today_request_count: int | None = None


@dataclass(frozen=True, slots=True)
class CheckoLitigationResult:
    """Полный срез арбитражных исков эмитента из Checko API v2."""

    inn: str
    as_of: date
    def_count_90d: int
    def_sum_90d: Decimal
    def_count_180d: int
    def_sum_180d: Decimal
    def_count_prev_365d: int
    def_sum_prev_365d: Decimal
    def_active_count: int
    def_active_sum: Decimal
    bankruptcy_cases_active: int
    material_threshold_used: Decimal | None
    payload_hash: str
    requests_used: int


def _to_decimal(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        return ZERO
    try:
        parsed = Decimal(str(value).replace(" ", "").replace(",", "."))
    except InvalidOperation:
        return ZERO
    return parsed.quantize(Decimal("0.01")) if parsed.is_finite() else ZERO


def _to_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def parse_legal_cases_aggregate(payload: Any) -> LegalCasesAggregate:
    """Извлечь ``ЗапВсего``, ``ОбщСуммИск`` и счётчик запросов из ответа Checko."""
    if not isinstance(payload, Mapping):
        return LegalCasesAggregate(total_count=0, total_sum=ZERO)
    meta = payload.get("meta")
    today_count: int | None = None
    if isinstance(meta, Mapping):
        raw_today = meta.get("today_request_count")
        if isinstance(raw_today, int) and not isinstance(raw_today, bool) and raw_today >= 0:
            today_count = raw_today
    data = payload.get("data")
    container = data if isinstance(data, Mapping) else payload
    count = _to_int(container.get("ЗапВсего"))
    total = _to_decimal(container.get("ОбщСуммИск"))
    return LegalCasesAggregate(
        total_count=count,
        total_sum=total,
        today_request_count=today_count,
    )


def _check_meta_ok(payload: Any) -> None:
    """Проверить ``meta.status`` в ответе Checko API v2."""
    if not isinstance(payload, Mapping):
        msg = "Checko API v2 returned non-object payload"
        raise ValueError(msg)
    meta = payload.get("meta")
    if isinstance(meta, Mapping):
        status = meta.get("status")
        if status is not None and status != "ok":
            msg = f"Checko API v2 meta.status={status!r}"
            raise MarketHttpError(msg)


class CheckoClient:
    """Клиент Checko API v2 с учётом суточного бюджета запросов."""

    def __init__(
        self,
        client: MarketHttpClient,
        *,
        api_key: str | None,
        daily_budget: int = 90,
        pause_seconds: float = 0.2,
    ) -> None:
        self._client = client
        self._api_key = (api_key or "").strip() or None
        self._budget = max(0, daily_budget)
        self._used = 0
        self._server_today_count: int | None = None
        self._pause_seconds = max(0.0, pause_seconds)

    @property
    def enabled(self) -> bool:
        """Доступен ли Checko API (задан ключ)."""
        return self._api_key is not None

    @property
    def server_today_request_count(self) -> int | None:
        """Суточный счётчик запросов на стороне Checko (``meta.today_request_count``)."""
        return self._server_today_count

    @property
    def remaining_budget(self) -> int:
        """Остаток суточного бюджета запросов с учётом локального и серверного счётчиков."""
        effective_used = max(self._used, self._server_today_count or 0)
        return max(0, self._budget - effective_used)

    @property
    def requests_used(self) -> int:
        """Сколько запросов уже потрачено в текущем прогоне."""
        return self._used

    async def _query_cases(self, params: dict[str, str]) -> tuple[LegalCasesAggregate, Any]:
        assert self._api_key is not None
        if self._pause_seconds > 0:
            await asyncio.sleep(self._pause_seconds)
        full_params = {"key": self._api_key, "limit": "1", **params}
        text = await self._client.get_text(CHECKO_LEGAL_CASES_URL, params=full_params)
        self._used += 1
        payload = json.loads(text)
        _check_meta_ok(payload)
        agg = parse_legal_cases_aggregate(payload)
        if agg.today_request_count is not None:
            self._server_today_count = max(
                self._server_today_count or 0,
                agg.today_request_count,
            )
        return agg, payload

    async def fetch_issuer_litigation(
        self,
        *,
        inn: str,
        as_of: date,
        claim_amount_from: Decimal | None = None,
    ) -> CheckoLitigationResult | None:
        """Получить агрегаты исков (ответчик) и банкротных дел по ИНН.

        Тратит 5 запросов: 90d, 180d, baseline prev_365d, active, bankruptcy (type=Б).
        Если ключ не задан или бюджета недостаточно — возвращает ``None``.
        """
        if not self.enabled or self.remaining_budget < 5:
            return None
        base: dict[str, str] = {"inn": inn, "role": "defendant"}
        if claim_amount_from is not None and claim_amount_from > ZERO:
            base["claim_amount_from"] = str(int(claim_amount_from))

        d_90 = (as_of - timedelta(days=90)).isoformat()
        d_180 = (as_of - timedelta(days=180)).isoformat()
        d_base_end = (as_of - timedelta(days=181)).isoformat()
        d_base_start = (as_of - timedelta(days=545)).isoformat()
        today_s = as_of.isoformat()

        used_before = self._used
        try:
            agg_90, p90 = await self._query_cases({**base, "date_from": d_90, "date_to": today_s})
            # Если серверный счётчик meta.today_request_count уже исчерпал бюджет,
            # обрываем срез после первого ответа, не дожигая оставшиеся 4 запроса.
            if self.remaining_budget < 4:
                logger.info(
                    "checko_budget_exhausted_mid_issuer",
                    inn=inn,
                    server_today_request_count=self._server_today_count,
                    budget=self._budget,
                )
                return None
            agg_180, p180 = await self._query_cases(
                {**base, "date_from": d_180, "date_to": today_s}
            )
            agg_base, pbase = await self._query_cases(
                {**base, "date_from": d_base_start, "date_to": d_base_end}
            )
            agg_active, pactive = await self._query_cases({**base, "active": "true"})
            # Без role=defendant кредиторы в чужих банкротствах дают ложный стоп-фактор.
            agg_bankr, pbankr = await self._query_cases(
                {"inn": inn, "role": "defendant", "type": "Б", "active": "true"}
            )
        except (MarketHttpError, ValueError) as exc:
            logger.warning("checko_lookup_failed", inn=inn, error=type(exc).__name__)
            return None

        combined = {
            "90d": p90,
            "180d": p180,
            "base": pbase,
            "active": pactive,
            "bankruptcy": pbankr,
        }
        digest = hashlib.sha256(
            json.dumps(combined, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return CheckoLitigationResult(
            inn=inn,
            as_of=as_of,
            def_count_90d=agg_90.total_count,
            def_sum_90d=agg_90.total_sum,
            def_count_180d=agg_180.total_count,
            def_sum_180d=agg_180.total_sum,
            def_count_prev_365d=agg_base.total_count,
            def_sum_prev_365d=agg_base.total_sum,
            def_active_count=agg_active.total_count,
            def_active_sum=agg_active.total_sum,
            bankruptcy_cases_active=agg_bankr.total_count,
            material_threshold_used=claim_amount_from,
            payload_hash=digest,
            requests_used=self._used - used_before,
        )


__all__ = [
    "CHECKO_BANKRUPTCY_URL",
    "CHECKO_LEGAL_CASES_URL",
    "CheckoClient",
    "CheckoLitigationResult",
    "LegalCasesAggregate",
    "parse_legal_cases_aggregate",
]
