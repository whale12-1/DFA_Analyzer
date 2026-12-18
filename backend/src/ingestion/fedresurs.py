"""Клиент Федресурса (`fedresurs.ru/backend`) для проверки банкротств и намерений.

Важнейшая защита от ложных срабатываний на крупных банках (Сбер, ВТБ, ГПБ):
эндпоинт ``/backend/companies/{guid}/bankruptcy`` возвращает в
``intentionMessages`` публикации, где компания выступает **кредитором**
(например, Сбербанк уведомляет о намерении обанкротить должника).

Поэтому каждое сообщение проверяется через ``/backend/sfact-messages/{guid}``,
и в расчёт попадают **только** уведомления, где:
* ``content.debtor.inn == issuer_inn`` (для ``CreditorIntentionGoToCourt``);
* ``publisher.inn != issuer_inn`` (публикатор не сам эмитент, когда он банк-кредитор).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final

import structlog

from ingestion.http import MarketHttpClient, MarketHttpError

logger = structlog.get_logger(__name__)

FEDRESURS_BASE: Final = "https://fedresurs.ru/backend"
FEDRESURS_REFERER: Final = "https://fedresurs.ru/entities"
BANKRUPT_STATUS_CODES: Final[frozenset[str]] = frozenset({"117", "118", "119", "120", "121"})
_BANKRUPT_NAME_MARKERS: Final[tuple[str, ...]] = (
    "банкрот",
    "конкурсн",
    "наблюдени",
    "внешнее управление",
    "финансовое оздоровление",
)
_DEBTOR_INTENTION_TYPES: Final[frozenset[str]] = frozenset({"CreditorIntentionGoToCourt"})
_MAX_MESSAGES_TO_CHECK: Final = 15


@dataclass(frozen=True, slots=True)
class FedresursBankruptcyResult:
    """Нормализованный результат проверки эмитента в Федресурсе."""

    inn: str
    company_guid: str | None
    status_code: str | None
    status_name: str | None
    is_bankrupt: bool
    debtor_intentions_90d: int
    last_debtor_intention_date: date | None
    payload_hash: str


def _parse_iso_date(raw: Any) -> date | None:
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            return None


def is_bankrupt_status(status_code: str | None, status_name: str | None) -> bool:
    """Определить статус банкротства по коду и тексту статуса карточки Федресурса."""
    if status_code and status_code.strip() in BANKRUPT_STATUS_CODES:
        return True
    name = (status_name or "").casefold()
    return any(marker in name for marker in _BANKRUPT_NAME_MARKERS)


def is_debtor_intention_message(message: Mapping[str, Any], *, issuer_inn: str) -> date | None:
    """Вернуть дату публикации, если сообщение действительно о банкротстве ``issuer_inn``.

    Жёстко отсекает кредиторские уведомления банков (когда ``publisher.inn == issuer_inn``
    или ``content.debtor.inn`` принадлежит другому юрлицу/ИП).
    """
    msg_type = str(message.get("messageType") or "").strip()
    if msg_type not in _DEBTOR_INTENTION_TYPES:
        return None
    publisher = message.get("publisher")
    if isinstance(publisher, Mapping) and str(publisher.get("inn") or "").strip() == issuer_inn:
        return None
    content = message.get("content")
    if not isinstance(content, Mapping):
        return None
    debtor = content.get("debtor")
    if not isinstance(debtor, Mapping):
        return None
    if str(debtor.get("inn") or "").strip() != issuer_inn:
        return None
    return _parse_iso_date(message.get("datePublish"))


def parse_company_search_guid(payload: Any, *, inn: str) -> str | None:
    """Найти ``guid`` компании в ответе ``/backend/companies?searchString=<ИНН>``."""
    if not isinstance(payload, Mapping):
        return None
    rows = payload.get("pageData")
    if not isinstance(rows, list):
        return None
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        if str(row.get("inn") or "").strip() == inn:
            guid = str(row.get("guid") or "").strip()
            if guid:
                return guid
    return None


class FedresursClient:
    """Асинхронный клиент публичного JSON-API ``fedresurs.ru/backend``."""

    def __init__(self, client: MarketHttpClient, *, pause_seconds: float = 0.5) -> None:
        self._client = client
        self._pause_seconds = max(0.0, pause_seconds)

    def _headers(self) -> dict[str, str]:
        return {
            "Referer": FEDRESURS_REFERER,
            "Accept": "application/json, text/plain, */*",
        }

    async def _get_json(self, url: str) -> Any:
        if self._pause_seconds > 0:
            await asyncio.sleep(self._pause_seconds)
        text = await self._client.get_text(url, headers=self._headers())
        return json.loads(text)

    async def check_issuer(
        self,
        *,
        inn: str,
        as_of: date,
    ) -> FedresursBankruptcyResult | None:
        """Проверить статус и подтверждённые намерения о банкротстве по ИНН."""
        search_url = f"{FEDRESURS_BASE}/companies?limit=5&offset=0&searchString={inn}"
        try:
            search_payload = await self._get_json(search_url)
        except (MarketHttpError, ValueError) as exc:
            logger.warning("fedresurs_search_failed", inn=inn, error=type(exc).__name__)
            return None
        guid = parse_company_search_guid(search_payload, inn=inn)
        if guid is None:
            digest = hashlib.sha256(
                json.dumps(search_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
            return FedresursBankruptcyResult(
                inn=inn,
                company_guid=None,
                status_code=None,
                status_name=None,
                is_bankrupt=False,
                debtor_intentions_90d=0,
                last_debtor_intention_date=None,
                payload_hash=digest,
            )

        status_code: str | None = None
        status_name: str | None = None
        card_payload: Any = {}
        try:
            card_payload = await self._get_json(f"{FEDRESURS_BASE}/companies/{guid}")
            if isinstance(card_payload, Mapping):
                status = card_payload.get("status")
                if isinstance(status, Mapping):
                    status_code = str(status.get("code") or "").strip() or None
                    status_name = str(status.get("name") or "").strip() or None
        except (MarketHttpError, ValueError) as exc:
            logger.warning("fedresurs_card_failed", inn=inn, guid=guid, error=type(exc).__name__)

        intentions_90d = 0
        last_intention_date: date | None = None
        bankruptcy_payload: Any = {}
        try:
            bankruptcy_payload = await self._get_json(
                f"{FEDRESURS_BASE}/companies/{guid}/bankruptcy"
            )
        except (MarketHttpError, ValueError) as exc:
            logger.debug(
                "fedresurs_bankruptcy_failed", inn=inn, guid=guid, error=type(exc).__name__
            )

        raw_messages = (
            bankruptcy_payload.get("intentionMessages")
            if isinstance(bankruptcy_payload, Mapping)
            else None
        )
        if isinstance(raw_messages, list):
            for item in raw_messages[:_MAX_MESSAGES_TO_CHECK]:
                if not isinstance(item, Mapping):
                    continue
                msg_guid = str(item.get("guid") or "").strip()
                if not msg_guid:
                    continue
                try:
                    msg_payload = await self._get_json(
                        f"{FEDRESURS_BASE}/sfact-messages/{msg_guid}"
                    )
                except (MarketHttpError, ValueError):
                    continue
                if not isinstance(msg_payload, Mapping):
                    continue
                pub_date = is_debtor_intention_message(msg_payload, issuer_inn=inn)
                if pub_date is None:
                    continue
                if last_intention_date is None or pub_date > last_intention_date:
                    last_intention_date = pub_date
                if (as_of - pub_date).days <= 90:
                    intentions_90d += 1

        combined = {"card": card_payload, "bankruptcy": bankruptcy_payload}
        digest = hashlib.sha256(
            json.dumps(combined, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        return FedresursBankruptcyResult(
            inn=inn,
            company_guid=guid,
            status_code=status_code,
            status_name=status_name,
            is_bankrupt=is_bankrupt_status(status_code, status_name),
            debtor_intentions_90d=intentions_90d,
            last_debtor_intention_date=last_intention_date,
            payload_hash=digest,
        )


__all__ = [
    "BANKRUPT_STATUS_CODES",
    "FEDRESURS_BASE",
    "FEDRESURS_REFERER",
    "FedresursBankruptcyResult",
    "FedresursClient",
    "is_bankrupt_status",
    "is_debtor_intention_message",
    "parse_company_search_guid",
]
