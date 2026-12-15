"""Живой коннектор ОИС «Спутник ЦФА» (`ui.sputnik-cfa.ru`, этап 7.3).

Площадка — white-label платформы СПБ Биржи: публичный Angular SPA
``https://ui.sputnik-cfa.ru/registry-dfa`` отдаёт реестр выпусков через
``POST /api/dfa-gw/api/FinancialAsset/list`` без авторизации. На 15.12.2026
ответ пустой (``{"data": [], "totalCount": 0}``) — коннектор обязан чисто
завершаться с 0 выпусков и автоматически подхватить первые размещения, как
только они появятся.

Поля элементов ``data`` на момент подключения не наблюдались в непустом виде,
поэтому разбор **толерантный**: известные формы полей (тикер/уникальный номер,
эмитент, объём/номинал, даты, ставка, ссылка на PDF, статусы) ищутся по
набору типовых ключей white-label API, а ненайденное остаётся ``None`` —
числа не выдумываются.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar, Final
from urllib.parse import urljoin

import structlog

from domain.types import CouponType
from ingestion.ois.base import BaseOisConnector, OisCatalog, OisParseError, RawOisIssue, as_dict
from ingestion.ois.status import normalize_disclosure_status

logger = structlog.get_logger(__name__)

#: Публичный эндпоинт реестра выпусков (POST JSON, без авторизации).
SPUTNIK_LIST_URL: Final = "https://ui.sputnik-cfa.ru/api/dfa-gw/api/FinancialAsset/list"
#: Публичная страница реестра (человекочитаемая ссылка для выпусков).
SPUTNIK_REGISTRY_PAGE: Final = "https://ui.sputnik-cfa.ru/registry-dfa"
#: Публичный сайт площадки.
SPUTNIK_SITE: Final = "https://sputnik-cfa.ru/"
#: Размер страницы запроса (как в UI площадки).
PAGE_SIZE: Final = 100
#: Защитный предел страниц пагинации.
MAX_PAGES: Final = 50

_CODE_KEYS: Final[tuple[str, ...]] = (
    "ticker",
    "uniqueNumber",
    "code",
    "externalId",
    "registryNumber",
    "number",
    "id",
    "uuid",
)
_ISSUER_NAME_KEYS: Final[tuple[str, ...]] = (
    "issuerName",
    "issuerShortName",
    "shortName",
    "name",
    "fullName",
)
_NOMINAL_KEYS: Final[tuple[str, ...]] = ("nominal", "nominalValue", "pricePerUnit", "price")
_VOLUME_KEYS: Final[tuple[str, ...]] = ("issueVolume", "volume", "totalVolume", "amount")
_RATE_KEYS: Final[tuple[str, ...]] = (
    "couponRate",
    "interestRate",
    "rate",
    "percent",
    "incomeRate",
)
_SPREAD_KEYS: Final[tuple[str, ...]] = ("floaterSpread", "spread", "spreadPercent")
_PLACEMENT_KEYS: Final[tuple[str, ...]] = (
    "startPlacementDate",
    "placementStartDate",
    "startDate",
    "issueRequestApproveDate",
    "approvedDate",
    "issueDate",
)
_MATURITY_KEYS: Final[tuple[str, ...]] = (
    "maturityDate",
    "repaymentDate",
    "endDate",
    "endPlacementDate",
)
_PAYMENT_KEYS: Final[tuple[str, ...]] = (
    "paymentDates",
    "couponDates",
    "couponPayments",
    "payments",
)
_STATUS_KEYS: Final[tuple[str, ...]] = ("statusName", "status", "stateName", "state")
_PDF_KEYS: Final[tuple[str, ...]] = (
    "documentUrl",
    "decisionUrl",
    "pdfUrl",
    "fileUrl",
    "decision",
    "document",
)
_ISO_DATE_RE: Final = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?)"
)
_DOTTED_DATE_RE: Final = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")


def list_request_body(*, page: int = 1, size: int = PAGE_SIZE) -> dict[str, Any]:
    """Тело POST-запроса реестра (как его отправляет UI площадки)."""
    return {
        "page": page,
        "size": size,
        "sort": [{"direction": 2, "fieldName": "issueRequestApproveDate"}],
        "searchString": "",
        "qualifiedInvestorsOnly": False,
        "states": [],
    }


def _text(value: Any) -> str | None:
    """Непустая строка источника без лишних пробелов (``None`` — пусто)."""
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def _first_text(item: dict[str, Any], keys: tuple[str, ...]) -> str | None:
    """Первое непустое строковое значение по списку ключей."""
    for key in keys:
        value = _text(item.get(key))
        if value is not None:
            return value
    return None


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
    cleaned = cleaned.rstrip("%")
    try:
        parsed = Decimal(cleaned)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def _first_decimal(item: dict[str, Any], keys: tuple[str, ...]) -> Decimal | None:
    """Первое числовое значение по списку ключей."""
    for key in keys:
        parsed = _decimal(item.get(key))
        if parsed is not None:
            return parsed
    return None


def _parse_date(value: Any) -> date | None:
    """Дата из ISO/числовой строки или ``datetime`` (``None`` — мусор)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    dotted = _DOTTED_DATE_RE.search(text)
    if dotted is not None:
        try:
            return date(int(dotted.group(3)), int(dotted.group(2)), int(dotted.group(1)))
        except ValueError:
            return None
    match = _ISO_DATE_RE.search(text)
    if match is None:
        return None
    try:
        parsed = datetime.fromisoformat(match.group("date").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.date() if 1990 <= parsed.year <= 2100 else None


def _find_pdf_url(node: Any, *, depth: int = 0) -> str | None:
    """Найти в элементе ссылку на PDF решения (рекурсивно, до 4 уровней)."""
    if depth > 4:
        return None
    if isinstance(node, str):
        candidate = node.strip()
        if candidate.lower().split("?", 1)[0].endswith(".pdf"):
            return urljoin(SPUTNIK_SITE, candidate)
        return None
    if isinstance(node, dict):
        for key in _PDF_KEYS:
            if key in node:
                found = _find_pdf_url(node[key], depth=depth + 1)
                if found is not None:
                    return found
        for value in node.values():
            found = _find_pdf_url(value, depth=depth + 1)
            if found is not None:
                return found
    if isinstance(node, list):
        for value in node:
            found = _find_pdf_url(value, depth=depth + 1)
            if found is not None:
                return found
    return None


def _payment_dates(item: dict[str, Any]) -> tuple[date, ...]:
    """Даты выплат из списка периодов/дат (best effort, без домыслов)."""
    raw: Any = None
    for key in _PAYMENT_KEYS:
        if key in item:
            raw = item[key]
            break
    if not isinstance(raw, list):
        return ()
    dates: set[date] = set()
    for entry in raw:
        if isinstance(entry, dict):
            for key in ("paymentDate", "date", "endDate", "periodEnd", "couponDate"):
                if key in entry:
                    parsed = _parse_date(entry[key])
                    if parsed is not None:
                        dates.add(parsed)
                        break
        else:
            parsed = _parse_date(entry)
            if parsed is not None:
                dates.add(parsed)
    return tuple(sorted(dates))


def parse_financial_assets(
    payload: Any,
    *,
    source_url: str = SPUTNIK_REGISTRY_PAGE,
) -> tuple[RawOisIssue, ...]:
    """Разобрать ответ ``FinancialAsset/list`` в сырые выпуски.

    Пустой ``data`` — валидный ответ (на 15.12.2026 площадка ещё не размещала
    выпуски) и даёт пустой кортеж.

    :raises OisParseError: в ответе нет массива ``data``.
    """
    body = as_dict(payload)
    assets = body.get("data")
    if assets is None and "data" not in body:
        msg = f"Спутник ЦФА: в ответе {SPUTNIK_LIST_URL} нет массива data"
        raise OisParseError(msg)
    if not isinstance(assets, list):
        msg = f"Спутник ЦФА: поле data не является массивом ({type(assets).__name__})"
        raise OisParseError(msg)

    issues: list[RawOisIssue] = []
    seen: set[str] = set()
    for raw_item in assets:
        item = as_dict(raw_item)
        if not item:
            continue
        code = _first_text(item, _CODE_KEYS)
        if code is None:
            digest = hashlib.sha256(
                json.dumps(item, ensure_ascii=False, sort_keys=True).encode("utf-8")
            ).hexdigest()[:10]
            code = f"SPUTNIK-{digest.upper()}"
        code = code[:128]
        if code in seen:
            continue
        seen.add(code)

        issuer_raw = item.get("issuer")
        issuer = as_dict(issuer_raw)
        issuer_name = _first_text(issuer, _ISSUER_NAME_KEYS) if issuer else None
        if issuer_name is None:
            issuer_name = _first_text(item, _ISSUER_NAME_KEYS)

        nominal = _first_decimal(item, _NOMINAL_KEYS)
        volume = _first_decimal(item, _VOLUME_KEYS)
        rate = _first_decimal(item, _RATE_KEYS)
        spread = _first_decimal(item, _SPREAD_KEYS)
        coupon_type: CouponType | None = None
        coupon_rate: Decimal | None = None
        if spread is not None:
            coupon_type, coupon_rate = CouponType.FLOATER, None
        elif rate is not None and rate > 0:
            coupon_type, coupon_rate = CouponType.FIXED, rate

        placement_date = _parse_date(_first_text(item, _PLACEMENT_KEYS)) or _parse_date(
            item.get(_PLACEMENT_KEYS[0])
        )
        maturity_date = _parse_date(_first_text(item, _MATURITY_KEYS))
        payment_dates = _payment_dates(item)
        status_text = _first_text(item, _STATUS_KEYS)
        status = normalize_disclosure_status(status_text)
        pdf_url = _find_pdf_url(item)
        title_base = issuer_name or "ЦФА Спутник"
        issues.append(
            RawOisIssue(
                ois_name="Спутник ЦФА",
                external_id=code,
                title=f"{title_base} — {code}"[:512],
                source_url=source_url,
                pdf_url=pdf_url,
                issuer_name=issuer_name,
                coupon_type=coupon_type,
                nominal=nominal,
                issue_volume=volume,
                coupon_rate=coupon_rate,
                floater_spread=spread,
                placement_date=placement_date,
                maturity_date=maturity_date,
                payment_dates=payment_dates,
                status=status,
                payload={
                    "code": code,
                    "issuer_name": issuer_name,
                    "status_raw": status_text,
                    "document_url": pdf_url,
                },
            )
        )
    return tuple(issues)


class SputnikConnector(BaseOisConnector):
    """Каталог выпусков ЦФА ОИС «Спутник ЦФА» (`ui.sputnik-cfa.ru`)."""

    ois_name: ClassVar[str] = "Спутник ЦФА"
    source: ClassVar[str] = "ois_sputnik"
    slug: ClassVar[str] = "sputnik"
    request_pause_seconds: ClassVar[float] = 0.2

    async def _fetch_page(self, page: int) -> dict[str, Any]:
        """POST одной страницы реестра и разбор JSON-конверта."""
        body = list_request_body(page=page)
        text = await self._client.post_text(
            SPUTNIK_LIST_URL,
            content=json.dumps(body, ensure_ascii=False),
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            msg = f"{self.slug}: ответ {SPUTNIK_LIST_URL} не является JSON ({exc})"
            raise OisParseError(msg) from exc
        if not isinstance(payload, dict):
            msg = f"{self.slug}: ответ {SPUTNIK_LIST_URL} имеет неожиданный тип"
            raise OisParseError(msg)
        return payload

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать реестр выпусков постранично (пустой реестр — 0 выпусков).

        ``totalCount: 0`` — штатное состояние площадки: коннектор возвращает
        пустой каталог и не считается ошибкой; как только появятся первые
        выпуски, тот же проход подхватит их автоматически.
        """
        payloads: list[dict[str, Any]] = []
        issues: list[RawOisIssue] = []
        total: int | None = None
        for page in range(1, MAX_PAGES + 1):
            if page > 1:
                await self._sleep_between_requests()
            payload = await self._fetch_page(page)
            payloads.append(payload)
            page_issues = parse_financial_assets(payload)
            issues.extend(page_issues)
            raw_total = payload.get("totalCount")
            if isinstance(raw_total, int) and not isinstance(raw_total, bool):
                total = raw_total
            if not page_issues:
                break
            if total is not None and len(issues) >= total:
                break
            if len(page_issues) < PAGE_SIZE and (total is None or total <= len(issues)):
                break
        selected = tuple(issues[:limit] if limit > 0 else issues)
        first = payloads[0] if payloads else {}
        return OisCatalog(
            source_url=SPUTNIK_LIST_URL,
            payload={
                "content_kind": "json",
                "source_url": SPUTNIK_LIST_URL,
                "registry_page": SPUTNIK_REGISTRY_PAGE,
                "pages": len(payloads),
                "total_count": total if total is not None else len(issues),
                "issues_total": len(issues),
                "issues": [
                    {
                        "external_id": issue.external_id,
                        "title": issue.title,
                        "issuer_name": issue.issuer_name,
                        "document_url": issue.pdf_url,
                    }
                    for issue in issues
                ],
                "first_page_total": first.get("totalCount"),
            },
            issues=selected,
        )


__all__ = [
    "MAX_PAGES",
    "PAGE_SIZE",
    "SPUTNIK_LIST_URL",
    "SPUTNIK_REGISTRY_PAGE",
    "SPUTNIK_SITE",
    "SputnikConnector",
    "list_request_body",
    "parse_financial_assets",
]
