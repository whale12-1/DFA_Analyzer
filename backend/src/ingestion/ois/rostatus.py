"""Живой коннектор ОИС «РО «СТАТУС»» (`www.dfa.rostatus.ru`, этап 7.2).

Площадка отдаёт публичный JSON витрины офферов без авторизации:

* ``GET /api/v1/public-offers`` — ``offers[]`` с вложенным ``issue`` (тикер,
  цены/объём, ставки, даты сбора заявок, ``coupon_percent_periods``, эмитент,
  ``decision.path`` — ссылка на PDF «Решения о выпуске»);
* ``GET /api/v1/layout`` — подписи статусов (``"2": "Ожидание размещения"``,
  ``"3": "Сбор заявок"``, ``"5": "Размещен"``, ``"6": "Выпуск состоялся"``,
  ``"7": "Погашен"``).

**Защита от просроченных статусов.** Витрина не переводит статусы ``2``/``3``
после истечения сроков сбора заявок: архивные весенне-летние офферы 2026 года
формально остаются «Ожиданием размещения»/«Сбором заявок». Коннектор сверяет
``end_of_collection`` (или срок погашения) с текущим моментом: если срок сбора
прошёл, статус не может быть ``open`` (это ``released``/``burned``), иначе
просроченные выпуски засоряют радар `/upcoming`.

PDF решения скачивается стандартным конвейером (`BaseOisConnector`), разбор —
`./scripts/dev.ps1 extract-pdfs`.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar, Final
from urllib.parse import urljoin

import structlog

from core.time import ensure_utc, now_utc, to_moscow
from domain.inn import InvalidInnError, validate_inn
from domain.types import CouponType
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.ois.base import (
    BaseOisConnector,
    OisCatalog,
    OisParseError,
    RawOisIssue,
    as_dict,
)
from ingestion.ois.status import normalize_disclosure_status

logger = structlog.get_logger(__name__)

ROSTATUS_SITE: Final = "https://www.dfa.rostatus.ru"
ROSTATUS_PUBLIC_OFFERS_URL: Final = f"{ROSTATUS_SITE}/api/v1/public-offers"
ROSTATUS_LAYOUT_URL: Final = f"{ROSTATUS_SITE}/api/v1/layout"
ROSTATUS_PUBLIC_PAGE: Final = f"{ROSTATUS_SITE}/public-offers"

#: Подписи статусов по умолчанию (на случай, если `/api/v1/layout` недоступен).
DEFAULT_STATUS_LABELS: Final[dict[str, str]] = {
    "2": "Ожидание размещения",
    "3": "Сбор заявок",
    "5": "Размещен",
    "6": "Выпуск состоялся",
    "7": "Погашен",
}
#: Статусы-кандидаты на открытый сбор заявок (требуют проверки сроков).
OPEN_STATUS_CODES: Final[frozenset[str]] = frozenset({"2", "3"})
#: Статусы уже состоявшихся/погашенных выпусков.
RELEASED_STATUS_CODES: Final[frozenset[str]] = frozenset({"5", "6"})
BURNED_STATUS_CODES: Final[frozenset[str]] = frozenset({"7"})

_DATE_KEYS: Final[tuple[str, ...]] = (
    "payment_date",
    "date",
    "date_end",
    "end_date",
    "period_end",
    "pay_date",
    "coupon_date",
    "date_of_payment",
)
_RATE_KEYS: Final[tuple[str, ...]] = (
    "percent",
    "rate",
    "coupon_rate",
    "income_rate",
    "percent_period",
)
_QUALIFIED_RE: Final[re.Pattern[str]] = re.compile(
    r"только\s+(?:для\s+)?квалифицированн", re.IGNORECASE
)
_ISO_DATE_RE: Final[re.Pattern[str]] = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?)?)"
)


def _text(value: Any) -> str | None:
    """Непустая строка источника без лишних пробелов (``None`` — пусто)."""
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def _decimal(value: Any) -> Decimal | None:
    """Числовое поле источника → ``Decimal`` (``float`` не принимается)."""
    if value is None or isinstance(value, (bool, float)):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if not isinstance(value, str) or not value.strip():
        return None
    cleaned = value.strip().replace(" ", "").replace("\u00a0", "").replace(",", ".")
    try:
        parsed = Decimal(cleaned)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def _parse_moment(value: Any) -> datetime | None:
    """ISO-момент источника → aware UTC (``None`` — мусор/пусто)."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.year < 2000:
        return None
    return ensure_utc(parsed)


def _parse_date_value(value: Any) -> date | None:
    """Дата из строки ``YYYY-MM-DD…`` или ``DD.MM.YYYY``."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    dotted = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", text)
    if dotted is not None:
        try:
            return date(int(dotted.group(3)), int(dotted.group(2)), int(dotted.group(1)))
        except ValueError:
            return None
    match = _ISO_DATE_RE.search(text)
    if match is None:
        return None
    try:
        parsed = datetime.fromisoformat(match.group("date"))
    except ValueError:
        return None
    return to_moscow(ensure_utc(parsed)).date()


def _valid_inn(value: Any) -> str | None:
    """Валидный по контрольной сумме ИНН (невалидный не сохраняем)."""
    text = _text(value)
    if text is None:
        return None
    try:
        return validate_inn(text)
    except InvalidInnError:
        return None


def _status_labels_from_layout(payload: Any) -> dict[str, str]:
    """Собрать словарь подписей статусов из ответа `/api/v1/layout`."""
    labels: dict[str, str] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(key, str) and key.strip().isdigit() and isinstance(value, str):
                    labels[key.strip()] = value.strip()
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(payload)
    return labels


def _extract_periods(value: Any) -> tuple[tuple[date, ...], tuple[Decimal, ...]]:
    """График купонов: ``(даты выплат, ставки периодов)`` (best effort).

    Формат ``coupon_percent_periods`` в публичном API не документирован,
    поэтому разбор толерантный: элементы-даты, словари с явными ключами даты
    (или пара дат — берётся окончание периода) и проценты по ключам
    ``percent``/``rate``. Ненайденное просто не попадает в результат.
    """
    dates: set[date] = set()
    rates: list[Decimal] = []

    def visit_item(item: Any) -> None:
        if isinstance(item, str):
            parsed = _parse_date_value(item)
            if parsed is not None:
                dates.add(parsed)
            return
        if not isinstance(item, dict):
            return
        explicit: date | None = None
        for key in _DATE_KEYS:
            if key in item:
                explicit = _parse_date_value(item[key])
                if explicit is not None:
                    break
        if explicit is None:
            found: list[date] = []
            for nested in item.values():
                if isinstance(nested, str):
                    parsed = _parse_date_value(nested)
                    if parsed is not None:
                        found.append(parsed)
            if found:
                explicit = max(found)
        if explicit is not None:
            dates.add(explicit)
        for key in _RATE_KEYS:
            if key in item:
                rate = _decimal(item[key])
                if rate is not None and rate > 0:
                    rates.append(rate)
                    break

    if isinstance(value, list):
        for item in value:
            visit_item(item)
    elif isinstance(value, dict):
        for nested in value.values():
            if isinstance(nested, list):
                for item in nested:
                    visit_item(item)
            else:
                visit_item(nested)
    return tuple(sorted(dates)), tuple(rates)


def map_offer_status(
    *,
    status_code: str,
    status_label: str | None,
    start_of_collection: datetime | None,
    end_of_collection: datetime | None,
    maturity: datetime | None,
    now: datetime,
) -> str:
    """Нормализованный статус оффера с защитой от просроченных ``2``/``3``.

    Если срок сбора заявок (или срок погашения) уже прошёл, статус **не
    может** быть ``open``: это ``released`` (выпуск размещён и обращается)
    либо ``burned`` (погашен). Для будущих дат: ``3``/«Сбор заявок» — ``open``
    (или ``created``, если сбор ещё не начался), ``2``/«Ожидание размещения» —
    ``created`` до старта и ``open`` после.
    """
    label = (status_label or DEFAULT_STATUS_LABELS.get(status_code, "")).casefold()
    is_open_candidate = (
        status_code in OPEN_STATUS_CODES or "сбор заявок" in label or "ожидание размещения" in label
    )
    if is_open_candidate:
        deadline = end_of_collection or maturity
        if deadline is not None and deadline < now:
            if maturity is not None and maturity < now:
                return "burned"
            return "released"
        if start_of_collection is not None and start_of_collection > now:
            return "created"
        if status_code == "2" and start_of_collection is None:
            return "created"
        return "open"
    normalized = normalize_disclosure_status(label)
    if normalized is not None:
        return normalized
    if status_code in RELEASED_STATUS_CODES:
        return "released"
    if status_code in BURNED_STATUS_CODES:
        return "burned"
    return "unknown"


def parse_public_offers(
    payload: Any,
    *,
    now: datetime,
    layout_labels: dict[str, str] | None = None,
) -> tuple[RawOisIssue, ...]:
    """Разобрать ответ `/api/v1/public-offers` в сырые выпуски (свежие первыми).

    :raises OisParseError: в ответе нет массива ``offers``.
    """
    body = as_dict(payload)
    offers = body.get("offers")
    if not isinstance(offers, list):
        msg = f"СТАТУС: в ответе {ROSTATUS_PUBLIC_OFFERS_URL} нет массива offers"
        raise OisParseError(msg)

    labels = {**DEFAULT_STATUS_LABELS, **(layout_labels or {})}
    moment = ensure_utc(now)
    selected: dict[str, tuple[datetime, RawOisIssue]] = {}

    for raw_offer in offers:
        offer = as_dict(raw_offer)
        issue = as_dict(offer.get("issue"))
        if not issue:
            continue
        ticker = _text(issue.get("ticker")) or _text(issue.get("uuid"))
        if ticker is None:
            issue_id = _text(issue.get("id")) or _text(offer.get("id"))
            ticker = f"ROSTATUS-{issue_id}" if issue_id is not None else None
        if ticker is None:
            continue

        issuer = as_dict(issue.get("issuer"))
        issuer_name = (
            _text(issuer.get("name"))
            or _text(issuer.get("short_name"))
            or _text(issue.get("issuer_name"))
        )
        issuer_inn = _valid_inn(issuer.get("inn") or issue.get("issuer_inn"))

        decision = as_dict(issue.get("decision"))
        decision_path = _text(decision.get("path"))
        pdf_url = urljoin(ROSTATUS_SITE, decision_path) if decision_path else None

        start_moment = _parse_moment(issue.get("start_of_collection"))
        end_moment = _parse_moment(issue.get("end_of_collection"))
        deadline_moment = _parse_moment(issue.get("deadline") or offer.get("deadline"))
        maturity_moment = deadline_moment or _parse_moment(issue.get("start_repayment"))
        status_code = str(issue.get("status", offer.get("status", ""))).strip()
        status_label = labels.get(status_code)
        status = map_offer_status(
            status_code=status_code,
            status_label=status_label,
            start_of_collection=start_moment,
            end_of_collection=end_moment,
            maturity=maturity_moment,
            now=moment,
        )

        placement_date = (
            to_moscow(start_moment).date()
            if start_moment is not None
            else _parse_date_value(offer.get("published_at") or offer.get("created_at"))
        )
        maturity_date = to_moscow(maturity_moment).date() if maturity_moment else None

        nominal = _decimal(issue.get("price")) or _decimal(offer.get("price"))
        volume = _decimal(issue.get("issue_volume"))
        period_dates, period_rates = _extract_periods(issue.get("coupon_percent_periods"))
        coupon_rate = _decimal(issue.get("coupon_income_rate"))
        if coupon_rate is None or coupon_rate <= 0:
            coupon_rate = _decimal(issue.get("income_rate"))
        if coupon_rate is not None and coupon_rate <= 0:
            coupon_rate = None
        distinct_rates = {rate for rate in period_rates if rate > 0}
        if len(distinct_rates) > 1:
            # Разные ставки по периодам нельзя честно описать одним числом.
            coupon_rate = None
        elif distinct_rates and coupon_rate is None:
            coupon_rate = next(iter(distinct_rates))
        coupon_type = CouponType.FIXED if coupon_rate is not None else None
        payment_dates = tuple(
            item
            for item in period_dates
            if (placement_date is None or item > placement_date)
            and (maturity_date is None or item <= maturity_date)
        )

        restriction_text = " ".join(
            part
            for part in (
                _text(issue.get("release_restrictions")),
                _text(issue.get("scope_of_rights")),
                _text(issue.get("description")),
            )
            if part
        )
        is_qualified_only = bool(_QUALIFIED_RE.search(restriction_text))

        title_base = issuer_name or "ЦФА СТАТУС"
        title = f"{title_base} — {ticker}"[:512]
        payload_item = {
            "offer_id": _text(offer.get("id")),
            "issue_id": _text(issue.get("id")),
            "ticker": ticker,
            "status_code": status_code,
            "status_label": status_label,
            "status": status,
            "start_of_collection": start_moment.isoformat() if start_moment else None,
            "end_of_collection": end_moment.isoformat() if end_moment else None,
            "deadline": deadline_moment.isoformat() if deadline_moment else None,
            "coupon_income_rate": str(coupon_rate) if coupon_rate is not None else None,
            "price": str(nominal) if nominal is not None else None,
            "issue_volume": str(volume) if volume is not None else None,
            "issuer_name": issuer_name,
            "issuer_inn": issuer_inn,
            "decision_file_name": _text(decision.get("file_name")),
            "decision_path": decision_path,
            "payment_dates": [item.isoformat() for item in payment_dates],
        }
        raw_issue = RawOisIssue(
            ois_name="СТАТУС",
            external_id=ticker[:128],
            title=title,
            source_url=ROSTATUS_PUBLIC_PAGE,
            pdf_url=pdf_url,
            issuer_name=issuer_name,
            issuer_inn=issuer_inn,
            coupon_type=coupon_type,
            nominal=nominal,
            issue_volume=volume,
            coupon_rate=coupon_rate,
            placement_date=placement_date,
            maturity_date=maturity_date,
            subscription_end_date=end_moment,
            payment_dates=payment_dates,
            is_qualified_only=is_qualified_only,
            status=status,
            payload=payload_item,
        )
        sort_moment = (
            _parse_moment(offer.get("updated_at"))
            or _parse_moment(offer.get("published_at"))
            or _parse_moment(offer.get("created_at"))
            or start_moment
            or datetime.min.replace(tzinfo=UTC)
        )
        current = selected.get(raw_issue.external_id)
        if current is None or sort_moment >= current[0]:
            selected[raw_issue.external_id] = (sort_moment, raw_issue)

    ordered = sorted(
        selected.values(),
        key=lambda pair: (pair[0], pair[1].external_id),
        reverse=True,
    )
    return tuple(issue for _, issue in ordered)


class RostatusConnector(BaseOisConnector):
    """Каталог публичных офферов ЦФА ОИС «РО «СТАТУС»» (`dfa.rostatus.ru`)."""

    ois_name: ClassVar[str] = "СТАТУС"
    source: ClassVar[str] = "ois_rostatus"
    slug: ClassVar[str] = "rostatus"
    request_pause_seconds: ClassVar[float] = 0.3

    def __init__(
        self,
        *,
        client: MarketHttpClient,
        request_pause_seconds: float | None = None,
        since: date | None = None,
        now: datetime | None = None,
    ) -> None:
        super().__init__(
            client=client,
            request_pause_seconds=request_pause_seconds,
            since=since,
        )
        #: Фиксированный момент для тестов (``None`` — текущее время UTC).
        self._now = now

    async def _fetch_layout(self) -> dict[str, str]:
        """Подписи статусов из `/api/v1/layout` (недоступность не роняет каталог)."""
        try:
            payload = await self._get_json(ROSTATUS_LAYOUT_URL)
        except (MarketHttpError, OisParseError) as exc:
            logger.warning(
                "ois_rostatus_layout_unavailable",
                url=ROSTATUS_LAYOUT_URL,
                error=type(exc).__name__,
                detail=str(exc)[:300],
            )
            return {}
        return _status_labels_from_layout(payload)

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать публичный каталог офферов и отобрать не более ``limit`` выпусков."""
        moment = ensure_utc(self._now) if self._now is not None else now_utc()
        payload = await self._get_json(ROSTATUS_PUBLIC_OFFERS_URL)
        layout_labels = await self._fetch_layout()
        issues = parse_public_offers(payload, now=moment, layout_labels=layout_labels)
        selected = issues[:limit] if limit > 0 else issues
        body = as_dict(payload)
        return OisCatalog(
            source_url=ROSTATUS_PUBLIC_OFFERS_URL,
            payload={
                "content_kind": "json",
                "source_url": ROSTATUS_PUBLIC_OFFERS_URL,
                "offers_total": body.get("total"),
                "offers_received": len(body.get("offers") or []),
                "status_labels": {**DEFAULT_STATUS_LABELS, **layout_labels},
                "issues_total": len(issues),
                "issues": [
                    {
                        "external_id": issue.external_id,
                        "title": issue.title,
                        "issuer_name": issue.issuer_name,
                        "status": issue.status,
                        "placement_date": (
                            issue.placement_date.isoformat() if issue.placement_date else None
                        ),
                        "document_url": issue.pdf_url,
                    }
                    for issue in issues
                ],
            },
            issues=selected,
        )

    async def _load_document_payload(self, issue: RawOisIssue) -> tuple[bytes, str, dict[str, Any]]:
        """Скачать PDF решения с вежливой паузой (стандартный конвейер)."""
        await self._sleep_between_requests()
        return await super()._load_document_payload(issue)


__all__ = [
    "BURNED_STATUS_CODES",
    "DEFAULT_STATUS_LABELS",
    "OPEN_STATUS_CODES",
    "RELEASED_STATUS_CODES",
    "ROSTATUS_LAYOUT_URL",
    "ROSTATUS_PUBLIC_OFFERS_URL",
    "ROSTATUS_PUBLIC_PAGE",
    "ROSTATUS_SITE",
    "RostatusConnector",
    "map_offer_status",
    "parse_public_offers",
]
