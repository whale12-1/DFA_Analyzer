"""Живой коннектор ОИС «Токеон» (публичный каталог ЦФА).

Площадка отдаёт два публичных JSON-эндпоинта без авторизации:

* ``GET https://partnerapi.tokeon.ru/dfa`` — каталог выпусков: тикер, эмитент,
  номинал/цена размещения, ставка или формула флоатера, календарь выплат;
* ``GET https://partnerapi.tokeon.ru/dfa/{dfa_id}`` — карточка выпуска:
  дополнительно ``data_text.issue_decision`` — имя PDF «Решения о выпуске»,
  который лежит в ``https://userapi.tokeon.ru/files/shared/{dfa_id}/{файл}``.

ИНН эмитента в публичном API нет: он остаётся ``None`` до извлечения из PDF
(этап 2В) либо до сопоставления с индексом MOEX ISS
(`ingestion.moex.resolve_issuer_inns`). Фейковые ИНН не генерируются.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, ClassVar

from core.time import ensure_utc
from domain.money import HUNDRED, RATE_QUANT, ZERO, ensure_decimal
from domain.types import CouponType
from ingestion.ois.base import (
    BaseOisConnector,
    OisCatalog,
    OisParseError,
    RawOisIssue,
    as_dict,
)

TOKEON_API_BASE = "https://partnerapi.tokeon.ru"
TOKEON_SITE_BASE = "https://tokeon.ru"
TOKEON_FILES_BASE = "https://userapi.tokeon.ru"

#: Состояния, при которых выпуск существует на рынке или идёт сбор заявок.
#: ``registered`` — выпуск зарегистрирован и сбор заявок открыт (``dfa_listing_*``):
#: раньше такие выпуски отбрасывались, поэтому Токеон не попадал в «скорые
#: размещения». ``unissued`` не берём: это старые выпуски, которые так и не
#: состоялись.
ACTIVE_STATES = frozenset({"issued", "registered"})
#: Состояние площадки → нормализованный статус проекта. ``issued`` остаётся как
#: есть (историческое значение в `dfa_issues.status`, на нём завязаны тесты и
#: фильтры жизненного цикла).
TOKEON_STATUS_MAP: dict[str, str] = {"registered": "open"}
#: Минимальный осмысленный год даты источника: ``0001-01-01`` у Токеона —
#: заглушка «дата ещё не наступила», а не дата размещения.
MIN_PLATFORM_YEAR = 2000
#: Долговые инструменты: у них есть график выплат и доходность.
DEBT_KIND_PREFIX = "debt_"

_FIXED_RATE_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*%\s*$")
_FLOATER_RATE_RE = re.compile(
    r"^\s*(?:кс|ключевая\s+ставка)\s*([+-])\s*(\d+(?:[.,]\d+)?)\s*%", re.I
)


def _decimal(value: Any, *, field: str) -> Decimal | None:
    """Привести значение источника к ``Decimal`` (без ``float``-погрешности)."""
    if value is None or value == "":
        return None
    try:
        return ensure_decimal(str(value), field=field)
    except ValueError:
        return None


def _basis_points_to_percent(value: Any) -> Decimal | None:
    """Базисные пункты ОИС (1600) → проценты годовых (16.000000)."""
    points = _decimal(value, field="profit_percent")
    if points is None:
        return None
    return (points / HUNDRED).quantize(RATE_QUANT)


def _parse_datetime(value: Any) -> datetime | None:
    """Разобрать ISO-дату источника (с часовым поясом); ``None`` — мусор.

    Даты-заглушки (``0001-01-01`` у незаполненного ``actual_emission_date``)
    отбрасываются: иначе выпуск со сбором заявок получал бы дату размещения
    первого года нашей эры.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.year >= MIN_PLATFORM_YEAR else None


def parse_schedule_dates(values: Any) -> tuple[date, ...]:
    """Календарь выплат Токеона → отсортированный кортеж календарных дат (МСК)."""
    if not isinstance(values, list):
        return ()
    dates: set[date] = set()
    for item in values:
        moment = _parse_datetime(item)
        if moment is not None:
            dates.add(moment.date())
    return tuple(sorted(dates))


def parse_profit_percent(
    value: Any,
) -> tuple[CouponType | None, Decimal | None, Decimal | None]:
    """Разобрать описание ставки: `23%`, `КС+3.5%`, `КС-0.7%` или базисные пункты.

    :returns: ``(coupon_type, coupon_rate_percent, floater_spread_percent)``.
    """
    text: str | None = None
    if isinstance(value, dict):
        raw_text = value.get("value")
        text = str(raw_text) if raw_text not in (None, "") else None
    elif isinstance(value, str):
        text = value

    if text is not None:
        fixed = _FIXED_RATE_RE.match(text)
        if fixed:
            rate = ensure_decimal(fixed.group(1).replace(",", "."), field="rate")
            return CouponType.FIXED, rate, None
        floater = _FLOATER_RATE_RE.match(text)
        if floater:
            sign = Decimal(-1) if floater.group(1) == "-" else Decimal(1)
            spread = sign * ensure_decimal(
                floater.group(2).replace(",", "."), field="floater_spread"
            )
            return CouponType.FLOATER, None, spread.quantize(RATE_QUANT)
        return None, None, None

    percent = _basis_points_to_percent(value)
    if percent is not None and percent > ZERO:
        return CouponType.FIXED, percent, None
    return None, None, None


class TokeonConnector(BaseOisConnector):
    """Каталог ЦФА площадки «Токеон» (`tokeon.ru`)."""

    ois_name: ClassVar[str] = "Токеон"
    source: ClassVar[str] = "ois_tokeon"
    slug: ClassVar[str] = "tokeon"
    request_pause_seconds: ClassVar[float] = 0.2

    def parse_catalog(self, payload: Any) -> tuple[RawOisIssue, ...]:
        """Разобрать список ``/dfa`` в отобранные выпуски (без PDF-ссылки)."""
        if not isinstance(payload, list):
            msg = "tokeon: ожидался JSON-массив выпусков в /dfa"
            raise OisParseError(msg)

        issues: list[RawOisIssue] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "")
            state = str(item.get("state") or "")
            if not kind.startswith(DEBT_KIND_PREFIX) or state not in ACTIVE_STATES:
                continue
            issue = self._parse_item(item)
            if issue is not None:
                issues.append(issue)
        issues.sort(
            key=lambda issue: issue.placement_date or date.min,
            reverse=True,
        )
        return tuple(issues)

    def _parse_item(self, item: dict[str, Any]) -> RawOisIssue | None:
        """Один элемент каталога → DTO сырого выпуска."""
        ticker = str(item.get("ticker") or "").strip()
        dfa_id = str(item.get("dfa_id") or "").strip()
        external_id = ticker or dfa_id
        if not external_id:
            return None

        params = as_dict(item.get("data_params"))
        coupon_type, coupon_rate, floater_spread = parse_profit_percent(item.get("profit_percent"))

        nominal = _decimal(params.get("redeem_price"), field="redeem_price")
        emission_price = _decimal(params.get("emission_price"), field="emission_price")
        placement_percent: Decimal | None = None
        if nominal is not None and emission_price is not None and nominal > ZERO:
            placement_percent = (emission_price * HUNDRED / nominal).quantize(RATE_QUANT)

        subscribed = _decimal(item.get("subscribed_amount"), field="subscribed_amount")
        schedule = parse_schedule_dates(params.get("schedule_redeem_date"))
        maturity = _parse_datetime(params.get("planned_redeem_date"))
        listing_end = _parse_datetime(params.get("dfa_listing_end_date"))
        placement = (
            _parse_datetime(item.get("actual_emission_date"))
            or _parse_datetime(params.get("dfa_listing_start_date"))
            or listing_end
        )
        issuer = str(item.get("emitent_shortname") or item.get("emitent_name") or "").strip()
        state = str(item.get("state") or "")

        return RawOisIssue(
            ois_name=self.ois_name,
            external_id=external_id,
            title=str(item.get("dfa_name") or ticker or dfa_id).strip(),
            source_url=f"{TOKEON_SITE_BASE}/vypuski/dfa/{ticker or dfa_id}",
            issuer_name=issuer or None,
            nominal=nominal,
            issue_volume=subscribed if subscribed is not None and subscribed > ZERO else None,
            placement_price_percent=placement_percent,
            coupon_type=coupon_type,
            coupon_rate=coupon_rate,
            floater_spread=floater_spread,
            placement_date=placement.date() if placement is not None else None,
            maturity_date=(maturity.date() if maturity is not None else None)
            or (schedule[-1] if schedule else None),
            subscription_end_date=ensure_utc(listing_end) if listing_end is not None else None,
            payment_dates=schedule,
            is_qualified_only=bool(item.get("only_prof"))
            or str(item.get("qual_limit_rule") or "") == "only_qual",
            has_call_option=bool(params.get("early_redeem_allow")),
            status=TOKEON_STATUS_MAP.get(state, state) or None,
            payload=item,
        )

    def parse_detail(self, payload: Any, *, issue: RawOisIssue) -> RawOisIssue:
        """Дополнить выпуск ссылкой на PDF «Решения о выпуске» из карточки."""
        if not isinstance(payload, dict):
            return issue
        data_text = as_dict(payload.get("data_text"))
        file_name = str(data_text.get("issue_decision") or "").strip()
        dfa_id = payload.get("dfa_id") or issue.payload.get("dfa_id")
        pdf_url = f"{TOKEON_FILES_BASE}/files/shared/{dfa_id}/{file_name}" if file_name else None
        return replace(issue, pdf_url=pdf_url)

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать каталог, отобрать свежие живые выпуски и дочитать их карточки."""
        source_url = f"{TOKEON_API_BASE}/dfa"
        payload = await self._get_json(source_url)
        issues = self.parse_catalog(payload)
        selected = issues[:limit] if limit > 0 else issues
        enriched: list[RawOisIssue] = []
        for issue in selected:
            dfa_id = str(issue.payload.get("dfa_id") or "")
            if not dfa_id:  # pragma: no cover - защита от неполного каталога
                enriched.append(issue)
                continue
            await self._sleep_between_requests()
            detail = await self._get_json(f"{TOKEON_API_BASE}/dfa/{dfa_id}")
            enriched.append(self.parse_detail(detail, issue=issue))
        return OisCatalog(source_url=source_url, payload=payload, issues=tuple(enriched))
