"""Живой коннектор ОИС «Сбер (Цифровые активы)» (`dfa.sber.ru`, этап 4А).

Площадка публикует витрину ЦФА и «Решение о выпуске» через **внутренний API SPA**
(контракт не документирован, поэтому разбор полей — толерантный):

* ``GET /api/sccs/ext/v1/smart-contract/list`` — каталог выпусков. Принимаются
  **только валидные** query-параметры (``page``, ``size``, ``status``,
  ``templateIds``, ``sortBy=SUBSCRIPTION_START_DATE``, ``order=DESC``):
  неизвестный параметр даёт HTTP 500. Пагинация — по ``metadata.totalPages``;
* ``GET /api/sccs/ext/v1/smart-contract?smartContractId=<id>`` — карточка
  выпуска (та же структура ``smartContract`` + ``tokenType``, что и элемент
  каталога). Каталог уже отдаёт карточку целиком, поэтому отдельный запрос
  делается только для записей без реквизитов эмитента;
* ``GET /api/v2/smart-contract/decision/public?smartContractId=<id>`` — PDF
  «Решения о выпуске» в ``multipart/form-data`` (части
  ``smartContractDecisionpdf``, ``smartContractDecisionsig``, ``response``).

Особенности источника:

* шаблон выпуска по умолчанию — ``AddressedICO`` (legacy ``CouponFixedRate``
  в этот коннектор не тащим: его decision-эндпоинт отвечает 400
  ``SCIDS_BCH_0002``); часть выпусков (``CouponEarlyRepaymentFloatingRate``)
  отдаёт 400 ``SCIDS_VALIDATION_0006`` — решение по ним публично не раскрыто,
  такой выпуск сохраняется без PDF и остаётся ``needs_extraction``;
* эмитент и его реквизиты — ``smartContract.extra.endorsement.organization``
  (``name``/``fullName``/``inn``/``kpp``/``ogrn``); номинал одного ЦФА —
  ``attributes.investmentCoefficient`` (цена приобретения на витрине, у
  корпоративных выпусков это не 1 000 ₽), максимальный объём —
  ``attributes.hardcapSum``; дата начала размещения —
  ``attributes.subscriptionStartDate`` (UTC → дата по Москве);
* дата погашения — ``tokenType.meta.description.repaymentConditions``
  (base64 от JSON ``["2027-06-18T08:00:00Z", "1000"]``); формат внутренний,
  поэтому парсится «best effort»: не декодировался — дата остаётся ``None``
  и приходит из PDF;
* ``extra.status`` (``OPEN``/``CREATED``/``RELEASED``/``FINISHED``/``BURNED``/
  ``STOP``/``FAILED``) мапится на нормализованный статус проекта
  (:data:`SBER_STATUS_MAP`); ``extra.qualifiedFlag`` — на ``is_qualified_only``;
  ``extra.type`` — на тип купона (только маркеры ``FixedRate``/``FloatingRate``).

Вежливость к площадке: таймаут запроса — общий ``MARKET_HTTP_TIMEOUT_SECONDS``
(25 с по умолчанию), пауза между запросами ``OIS_REQUEST_PAUSE_SECONDS``,
не более :data:`MAX_CONCURRENT_REQUESTS` одновременных запросов (карточки).

Идемпотентность: PDF ищется по ``(source, external_id)`` в ``raw_documents`` и
не скачивается повторно; снимок каталога детерминирован (без времени запроса),
поэтому повторный прогон в тот же день не создаёт новую строку Raw.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from email import policy
from email.parser import BytesParser
from types import MappingProxyType
from typing import Any, ClassVar, Final
from urllib.parse import urlencode

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import ensure_utc, to_moscow
from domain.types import CouponType, DocumentUnavailableReason
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.ois.base import (
    BaseOisConnector,
    DocumentRef,
    OisCatalog,
    OisParseError,
    RawOisIssue,
    as_dict,
)
from ingestion.raw import RawDocumentError

logger = structlog.get_logger(__name__)

SBER_SITE: Final = "https://dfa.sber.ru"
LIST_URL: Final = f"{SBER_SITE}/api/sccs/ext/v1/smart-contract/list"
CARD_URL: Final = f"{SBER_SITE}/api/sccs/ext/v1/smart-contract"
DECISION_URL: Final = f"{SBER_SITE}/api/v2/smart-contract/decision/public"
#: Страница выпуска на витрине площадки.
ISSUE_PAGE_URL: Final = f"{SBER_SITE}/dfa/view/{{contract_id}}"

#: Шаблон выпуска, с которым работает коннектор (legacy ``CouponFixedRate`` —
#: его decision-эндпоинт отвечает 400 ``SCIDS_BCH_0002``).
DEFAULT_TEMPLATE_IDS: Final[tuple[str, ...]] = ("AddressedICO",)
#: Статусы регулярного сбора: размещается, создан, размещён. ``FAILED`` по
#: умолчанию не собираем.
DEFAULT_STATUSES: Final[tuple[str, ...]] = ("OPEN", "CREATED", "RELEASED")
#: Закрытые/погашенные статусы долгового ``AddressedICO`` (включаются флагом
#: ``--include-closed``).
CLOSED_STATUSES: Final[tuple[str, ...]] = ("FINISHED", "BURNED")
#: Все долговые статусы (регулярные + закрытые/погашенные).
ALL_DEBT_STATUSES: Final[tuple[str, ...]] = (*DEFAULT_STATUSES, *CLOSED_STATUSES)

#: Статус Сбера → нормализованный статус проекта (`RawOisIssue.status`).
SBER_STATUS_MAP: Final[Mapping[str, str]] = MappingProxyType(
    {
        "OPEN": "open",
        "CREATED": "created",
        "RELEASED": "released",
        "FINISHED": "finished",
        "BURNED": "burned",
        "STOP": "stopped",
        "FAILED": "failed",
    }
)
#: Значение статуса для незнакомого значения источника (логируется).
UNKNOWN_STATUS: Final = "unknown"

#: Части ``multipart/form-data`` ответа decision-эндпоинта.
DECISION_PDF_PART: Final = "smartContractDecisionpdf"
DECISION_SIG_PART: Final = "smartContractDecisionsig"
DECISION_RESPONSE_PART: Final = "response"

#: Сигнатура PDF: часть с решением должна быть настоящим PDF.
PDF_SIGNATURE: Final = b"%PDF-"
#: HTTP-статусы, при которых решение публично не раскрыто — пропуск без ретраев.
SKIPPABLE_DECISION_STATUSES: Final[frozenset[int]] = frozenset({400, 403, 404})

#: Размер страницы каталога (API принимает до 100 записей).
MAX_PAGE_SIZE: Final = 100
#: Защита от бесконечной пагинации, если площадка перестанет отдавать totalPages.
MAX_PAGES: Final = 40
#: Не больше одновременных запросов к dfa.sber.ru (карточки выпусков).
MAX_CONCURRENT_REQUESTS: Final = 3


class SberMultipartError(ValueError):
    """Ответ decision-эндпоинта не является ожидаемым ``multipart/form-data``."""


class SberDecisionUnavailableError(RuntimeError):
    """«Решение о выпуске» публично не раскрыто (400/403/404 или нет PDF-части)."""


@dataclass(frozen=True, slots=True)
class MultipartPart:
    """Часть ``multipart/form-data`` ответа площадки."""

    name: str
    data: bytes
    file_name: str | None = None


@dataclass(frozen=True, slots=True)
class RepaymentConditions:
    """Условия погашения из ``tokenType.meta`` (дата погашения и сумма на ЦФА)."""

    maturity_date: date | None
    amount: Decimal | None


@dataclass(frozen=True, slots=True)
class SberContract:
    """Выпуск ЦФА в том виде, в котором его отдал ``dfa.sber.ru``.

    ``None`` — «источник не сообщил»: нормализатор не подставляет выдуманные
    значения, а PDF-экстрактор дополняет только пустые поля.
    """

    external_id: str
    short_id: str
    status: str
    sber_status: str
    contract_type: str
    qualified_flag: str
    is_qualified_only: bool | None
    issuer_name: str | None
    issuer_full_name: str | None
    issuer_inn: str | None
    issuer_kpp: str | None
    issuer_ogrn: str | None
    coupon_type: CouponType | None
    nominal: Decimal | None
    issue_volume: Decimal | None
    placement_date: date | None
    maturity_date: date | None
    #: Момент окончания сбора заявок (``subscriptionEndDate``), UTC.
    subscription_end_date: datetime | None
    title: str
    source_url: str
    pdf_url: str

    @property
    def needs_card(self) -> bool:
        """В элементе каталога нет реквизитов эмитента — нужна карточка."""
        return self.issuer_inn is None or self.issuer_name is None

    def as_payload(self) -> dict[str, Any]:
        """Компактное описание выпуска для `raw_documents.raw_payload` и логов."""
        return {
            "contract_id": self.external_id,
            "short_id": self.short_id,
            "status": self.status,
            "sber_status": self.sber_status,
            "type": self.contract_type,
            "qualified_flag": self.qualified_flag,
            "issuer_name": self.issuer_name,
            "issuer_full_name": self.issuer_full_name,
            "issuer_inn": self.issuer_inn,
            "issuer_kpp": self.issuer_kpp,
            "issuer_ogrn": self.issuer_ogrn,
            "nominal": str(self.nominal) if self.nominal is not None else None,
            "issue_volume": str(self.issue_volume) if self.issue_volume is not None else None,
            "placement_date": (
                self.placement_date.isoformat() if self.placement_date is not None else None
            ),
            "maturity_date": (
                self.maturity_date.isoformat() if self.maturity_date is not None else None
            ),
            "subscription_end_date": (
                self.subscription_end_date.isoformat()
                if self.subscription_end_date is not None
                else None
            ),
            "source_url": self.source_url,
            "decision_url": self.pdf_url,
        }

    def to_raw_issue(self, ois_name: str) -> RawOisIssue:
        """DTO сырого выпуска (числа — только те, что сообщил источник)."""
        return RawOisIssue(
            ois_name=ois_name,
            external_id=self.external_id[:128],
            title=self.title[:512],
            source_url=self.source_url,
            pdf_url=self.pdf_url,
            issuer_name=self.issuer_name,
            issuer_inn=self.issuer_inn,
            coupon_type=self.coupon_type,
            nominal=self.nominal,
            issue_volume=self.issue_volume,
            placement_date=self.placement_date,
            maturity_date=self.maturity_date,
            subscription_end_date=self.subscription_end_date,
            is_qualified_only=bool(self.is_qualified_only),
            status=self.status,
            payload=self.as_payload(),
        )


def parse_iso_datetime(value: Any) -> datetime | None:
    """Разобрать ISO-8601 (``…Z``/``…+00:00``) в aware-``datetime`` (UTC)."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return ensure_utc(parsed)


def parse_iso_date(value: Any) -> date | None:
    """Дата ISO-момента по Москве (``subscriptionStartDate`` приходит в UTC)."""
    moment = parse_iso_datetime(value)
    return to_moscow(moment).date() if moment is not None else None


def parse_decimal(value: Any) -> Decimal | None:
    """Разобрать числовое поле источника в ``Decimal`` (``float`` не принимается)."""
    if isinstance(value, bool):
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


def parse_repayment_conditions(value: Any) -> RepaymentConditions | None:
    """Декодировать ``repaymentConditions``: base64(JSON) или сам JSON-массив.

    Формат внутренний (``["2027-06-18T08:00:00Z","1000"]``), поэтому разбор
    «best effort»: не декодировался — ``None``, дата погашения придёт из PDF.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    raw: Any
    try:
        raw = json.loads(base64.b64decode(text, validate=True))
    except (binascii.Error, ValueError):
        try:
            raw = json.loads(text)
        except ValueError:
            return None
    if not isinstance(raw, list) or not raw:
        return None
    maturity = parse_iso_date(raw[0])
    amount = parse_decimal(raw[1]) if len(raw) > 1 else None
    if maturity is None and amount is None:
        return None
    return RepaymentConditions(maturity, amount)


def qualified_only_from_flag(flag: str) -> bool | None:
    """Круг инвесторов из ``extra.qualifiedFlag`` (``None`` — флаг неизвестен)."""
    value = flag.strip().upper()
    if not value:
        return None
    if "UNQUALIFIED" in value:
        return False
    if value.startswith("QUALIFIED"):
        return True
    return None


def coupon_type_from_template(contract_type: str) -> CouponType | None:
    """Тип купона из шаблона выпуска (``…FixedRate`` / ``…FloatingRate``)."""
    value = contract_type.strip()
    if "FloatingRate" in value:
        return CouponType.FLOATER
    if "FixedRate" in value:
        return CouponType.FIXED
    return None


def normalize_status(sber_status: str) -> str:
    """Нормализовать статус площадки через :data:`SBER_STATUS_MAP`."""
    value = sber_status.strip().upper()
    mapped = SBER_STATUS_MAP.get(value)
    if mapped is not None:
        return mapped
    if value:
        logger.info("ois_sber_unknown_status", sber_status=value)
    return UNKNOWN_STATUS


def contract_item(payload: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Вернуть ``(smartContract, tokenType)`` из карточки или элемента каталога."""
    item = as_dict(payload)
    smart_contract = item.get("smartContract")
    token_type = as_dict(item.get("tokenType"))
    if isinstance(smart_contract, dict):
        return smart_contract, token_type
    return item, token_type


def attribute_values(smart_contract: Mapping[str, Any]) -> dict[str, str]:
    """Атрибуты выпуска ``attributes[]`` по имени (значения — как их отдал API)."""
    values: dict[str, str] = {}
    attributes = smart_contract.get("attributes")
    if not isinstance(attributes, list):
        return values
    for entry in attributes:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        value = entry.get("value")
        if isinstance(name, str) and name and value is not None:
            values[name] = str(value)
    return values


def meta_values(token_type: Mapping[str, Any]) -> dict[str, str]:
    """``tokenType.meta.description[]`` по имени (``repaymentConditions``, ``id``…)."""
    values: dict[str, str] = {}
    metadata = as_dict(token_type.get("meta"))
    description = metadata.get("description")
    if not isinstance(description, list):
        return values
    for entry in description:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        value = entry.get("value")
        if isinstance(name, str) and name and value is not None:
            values[name] = str(value)
    return values


def _text(value: Any) -> str | None:
    """Непустая строка источника без лишних пробелов (``None`` — пусто)."""
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split())
    return cleaned or None


def _title(issuer_name: str | None, description: str | None, short_id: str) -> str:
    """Название выпуска: эмитент, краткое описание и короткий идентификатор."""
    base = issuer_name or "ЦФА Сбера"
    if description:
        base = f"{base} — {description}"
    return f"{base} ({short_id})"[:512]


def parse_contract(payload: Any) -> SberContract | None:
    """Разобрать карточку выпуска (или элемент каталога) в :class:`SberContract`.

    Поля читаются толерантно: отсутствие любого из них не роняет прогон,
    а означает «источник не сообщил» (значение остаётся ``None``).
    """
    smart_contract, token_type = contract_item(payload)
    contract_id = _text(smart_contract.get("id"))
    if contract_id is None:
        return None

    extra = as_dict(smart_contract.get("extra"))
    endorsement = as_dict(extra.get("endorsement"))
    organization = as_dict(endorsement.get("organization"))
    attributes = attribute_values(smart_contract)
    metadata = meta_values(token_type)

    sber_status = _text(extra.get("status")) or ""
    contract_type = _text(extra.get("type")) or ""
    qualified_flag = _text(extra.get("qualifiedFlag")) or ""
    repayment = parse_repayment_conditions(metadata.get("repaymentConditions"))

    short_id = _text(metadata.get("id")) or contract_id[:8]
    issuer_name = _text(organization.get("name")) or _text(organization.get("fullName"))
    description = _text(metadata.get("shortDescription"))
    maturity_date = repayment.maturity_date if repayment is not None else None

    return SberContract(
        external_id=contract_id,
        short_id=short_id,
        status=normalize_status(sber_status),
        sber_status=sber_status,
        contract_type=contract_type,
        qualified_flag=qualified_flag,
        is_qualified_only=qualified_only_from_flag(qualified_flag),
        issuer_name=issuer_name,
        issuer_full_name=_text(organization.get("fullName")),
        issuer_inn=_text(organization.get("inn")),
        issuer_kpp=_text(organization.get("kpp")),
        issuer_ogrn=_text(organization.get("ogrn")),
        coupon_type=coupon_type_from_template(contract_type),
        nominal=parse_decimal(attributes.get("investmentCoefficient")),
        issue_volume=parse_decimal(attributes.get("hardcapSum")),
        placement_date=parse_iso_date(
            attributes.get("subscriptionStartDate") or extra.get("subscriptionStartDate")
        ),
        maturity_date=maturity_date,
        subscription_end_date=parse_iso_datetime(
            attributes.get("subscriptionEndDate") or extra.get("subscriptionEndDate")
        ),
        title=_title(issuer_name, description, short_id),
        source_url=ISSUE_PAGE_URL.format(contract_id=contract_id),
        pdf_url=f"{DECISION_URL}?{urlencode({'smartContractId': contract_id})}",
    )


def page_size_for(limit: int) -> int:
    """Размер страницы каталога: ``limit`` свежих выпусков или максимум (100)."""
    if limit <= 0:
        return MAX_PAGE_SIZE
    return max(1, min(limit, MAX_PAGE_SIZE))


def list_url(*, page: int, size: int, status: str, template_id: str) -> str:
    """Адрес страницы каталога — **только** валидные параметры API.

    Неизвестные параметры ``dfa.sber.ru`` встречает HTTP 500, поэтому набор
    жёстко ограничен: ``page``, ``size``, ``status``, ``templateIds``,
    ``sortBy=SUBSCRIPTION_START_DATE``, ``order=DESC``.
    """
    params = urlencode(
        {
            "page": str(max(0, page)),
            "size": str(max(1, size)),
            "status": status,
            "templateIds": template_id,
            "sortBy": "SUBSCRIPTION_START_DATE",
            "order": "DESC",
        }
    )
    return f"{LIST_URL}?{params}"


def parse_multipart(content_type: str | None, body: bytes) -> dict[str, MultipartPart]:
    """Разобрать ``multipart/form-data`` ответа площадки в части по именам.

    Используется стандартный ``email.parser.BytesParser`` с заголовком
    ``Content-Type`` ответа (boundary берётся оттуда же). Бинарные тела частей
    возвращаются как есть (``get_payload(decode=True)``).

    :raises SberMultipartError: ответ не multipart или не содержит частей.
    """
    header = f"Content-Type: {content_type or ''}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    message = BytesParser(policy=policy.default).parsebytes(header + body)
    if not message.is_multipart():
        msg = f"ответ не multipart/form-data (Content-Type: {content_type!r})"
        raise SberMultipartError(msg)
    parts: dict[str, MultipartPart] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not isinstance(name, str) or not name:
            continue
        file_name = part.get_filename()
        payload = part.get_payload(decode=True)
        parts[name] = MultipartPart(
            name=name,
            data=payload if isinstance(payload, bytes) else b"",
            file_name=str(file_name) if file_name else None,
        )
    if not parts:
        msg = "multipart/form-data не содержит именованных частей"
        raise SberMultipartError(msg)
    return parts


def decision_error_code(body: bytes) -> str | None:
    """Код ошибки из JSON-тела decision-эндпоинта (``SCIDS_BCH_0002`` и т.п.)."""
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return None
    code = as_dict(payload).get("errorCode")
    return str(code) if code else None


class SberConnector(BaseOisConnector):
    """Витрина ЦФА «Сбер (Цифровые активы)» (`dfa.sber.ru`)."""

    ois_name: ClassVar[str] = "Сбер (Цифровые активы)"
    source: ClassVar[str] = "ois_sber"
    slug: ClassVar[str] = "sber"
    request_pause_seconds: ClassVar[float] = 0.3
    supports_since: ClassVar[bool] = True
    supports_include_closed: ClassVar[bool] = True

    def __init__(
        self,
        *,
        client: MarketHttpClient,
        request_pause_seconds: float | None = None,
        statuses: Sequence[str] | None = None,
        template_ids: Sequence[str] | None = None,
        since: date | None = None,
        include_closed: bool = False,
    ) -> None:
        """Создать коннектор.

        :param statuses: статусы площадки для сбора (по умолчанию
            :data:`DEFAULT_STATUSES`; при ``include_closed=True`` и
            ``statuses=None`` используется :data:`ALL_DEBT_STATUSES`).
        :param template_ids: шаблоны выпусков (по умолчанию ``AddressedICO``).
        :param since: нижняя граница отсечки «свежих» выпусков (``None`` — без
            ограничения). Для ``RELEASED``/``FINISHED``/``BURNED`` (каталог
            отсортирован по дате начала размещения по убыванию) пагинация
            останавливается, как только ``subscriptionStartDate < since``;
            выпуски ``CREATED``/``OPEN`` забираются целиком независимо от отсечки.
        :param include_closed: включить исторические статусы ``FINISHED`` и
            ``BURNED`` для долгового шаблона ``AddressedICO`` (недолговые
            шаблоны вроде ``IndexTrade`` по умолчанию не включаются).
        """
        super().__init__(
            client=client,
            request_pause_seconds=request_pause_seconds,
            since=since,
        )
        default_statuses = ALL_DEBT_STATUSES if include_closed else DEFAULT_STATUSES
        chosen = tuple(status.strip().upper() for status in (statuses or default_statuses))
        self._statuses = tuple(dict.fromkeys(status for status in chosen if status))
        templates = tuple(template.strip() for template in (template_ids or DEFAULT_TEMPLATE_IDS))
        self._template_ids = tuple(dict.fromkeys(item for item in templates if item))

    # ------------------------------------------------------------------
    # Каталог и карточки выпусков
    # ------------------------------------------------------------------
    async def fetch_card(self, contract_id: str) -> SberContract | None:
        """Забрать карточку выпуска (``/smart-contract?smartContractId=…``)."""
        payload = await self._get_json(CARD_URL, params={"smartContractId": contract_id})
        return parse_contract(payload)

    async def _with_card_details(self, contracts: Sequence[SberContract]) -> list[SberContract]:
        """Дополнить карточками записи каталога без реквизитов эмитента.

        Каталог уже отдаёт ``smartContract`` целиком, поэтому карточка
        запрашивается только там, где её действительно не хватает; запросы
        ограничены :data:`MAX_CONCURRENT_REQUESTS` одновременно.
        """
        targets = [contract for contract in contracts if contract.needs_card]
        if not targets:
            return list(contracts)
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

        async def enrich(contract: SberContract) -> SberContract:
            async with semaphore:
                await self._sleep_between_requests()
                try:
                    card = await self.fetch_card(contract.external_id)
                except (MarketHttpError, OisParseError) as exc:
                    logger.warning(
                        "ois_sber_card_failed",
                        external_id=contract.external_id,
                        error=type(exc).__name__,
                        detail=str(exc)[:300],
                    )
                    return contract
                return card if card is not None else contract

        enriched = await asyncio.gather(*(enrich(contract) for contract in targets))
        by_id = {contract.external_id: contract for contract in enriched}
        return [by_id.get(contract.external_id, contract) for contract in contracts]

    async def _fetch_status_catalog(
        self,
        *,
        status: str,
        limit: int,
        collected: list[SberContract],
        seen: set[str],
    ) -> int:
        """Собрать страницы одного статуса, вернуть число запрошенных страниц.

        Для ``RELEASED`` при заданной отсечке ``since`` пагинация и сбор
        останавливаются на первом выпуске с ``placement_date < since``: каталог
        отсортирован по ``SUBSCRIPTION_START_DATE DESC``, поэтому все следующие
        записи тоже старше отсечки. ``CREATED``/``OPEN`` забираются целиком.
        """
        page_size = page_size_for(limit)
        apply_since = self._since is not None and status.strip().upper() in {
            "RELEASED",
            "FINISHED",
            "BURNED",
        }
        page = 0
        pages_fetched = 0
        while True:
            url = list_url(
                page=page,
                size=page_size,
                status=status,
                template_id=self._template_ids[0],
            )
            payload = await self._get_json(url)
            body = as_dict(payload)
            data = body.get("data")
            if not isinstance(data, list):
                msg = f"dfa.sber.ru: ожидался массив data в {LIST_URL}"
                raise OisParseError(msg)
            metadata = as_dict(body.get("metadata"))
            total_pages = metadata.get("totalPages")
            total_pages = total_pages if isinstance(total_pages, int) else 0
            pages_fetched += 1

            hit_since = False
            for item in data:
                contract = parse_contract(item)
                if contract is None or contract.external_id in seen:
                    continue
                if (
                    apply_since
                    and self._since is not None
                    and contract.placement_date is not None
                    and contract.placement_date < self._since
                ):
                    # Свежие уже собраны: дальше каталог уходит в прошлое.
                    hit_since = True
                    break
                seen.add(contract.external_id)
                collected.append(contract)

            page += 1
            if hit_since:
                logger.info("ois_sber_since_reached", status=status, page=page)
                break
            if not data:
                break
            if limit > 0 and len(collected) >= limit:
                break
            if total_pages > 0 and page >= total_pages:
                break
            if page >= MAX_PAGES:
                logger.warning("ois_sber_page_limit_reached", status=status, pages=page)
                break
            await self._sleep_between_requests()
        return pages_fetched

    async def fetch_catalog(self, *, limit: int) -> OisCatalog:
        """Забрать каталог по статусам и отобрать не более ``limit`` выпусков.

        ``limit <= 0`` — все выпуски запрошенных статусов (страницы по 100);
        ``limit > 0`` — столько, сколько нужно, чтобы набрать ``limit``.
        """
        collected: list[SberContract] = []
        seen: set[str] = set()
        pages_fetched = 0

        for status in self._statuses:
            pages_fetched += await self._fetch_status_catalog(
                status=status,
                limit=limit,
                collected=collected,
                seen=seen,
            )
            if limit > 0 and len(collected) >= limit:
                break
            await self._sleep_between_requests()

        selected = collected[:limit] if limit > 0 else collected
        selected = await self._with_card_details(selected)
        logger.info(
            "ois_sber_catalog_fetched",
            statuses=list(self._statuses),
            issues_total=len(collected),
            pages_fetched=pages_fetched,
            selected=len(selected),
        )
        return OisCatalog(
            source_url=LIST_URL,
            payload={
                "content_kind": "json",
                "statuses": list(self._statuses),
                "template_ids": list(self._template_ids),
                "issues_total": len(collected),
                "pages_fetched": pages_fetched,
                "issues": [contract.as_payload() for contract in collected],
            },
            issues=tuple(contract.to_raw_issue(self.ois_name) for contract in selected),
        )

    # ------------------------------------------------------------------
    # PDF «Решение о выпуске» (multipart/form-data)
    # ------------------------------------------------------------------
    async def _load_document_payload(self, issue: RawOisIssue) -> tuple[bytes, str, dict[str, Any]]:
        """Скачать решение и вытащить PDF из ``multipart/form-data``.

        :raises SberDecisionUnavailableError: решение не раскрыто публично
            (400/403/404) или в ответе нет PDF-части.
        """
        url = issue.pdf_url
        if not url:  # pragma: no cover - вызывается после проверки в fetch_document
            msg = f"{self.slug}: у выпуска {issue.external_id} нет адреса документа"
            raise SberDecisionUnavailableError(msg)

        await self._sleep_between_requests()
        response = await self._client.get_response(url, raise_for_status=False)
        if response.status_code in SKIPPABLE_DECISION_STATUSES:
            code = decision_error_code(response.content)
            logger.info(
                "ois_sber_decision_unavailable",
                external_id=issue.external_id,
                status=response.status_code,
                error_code=code,
            )
            raise SberDecisionUnavailableError(
                f"HTTP {response.status_code}" + (f" ({code})" if code else "")
            )
        if response.status_code != 200:
            msg = f"GET {url} -> HTTP {response.status_code}"
            raise MarketHttpError(msg)

        parts = parse_multipart(response.headers.get("content-type"), response.content)
        pdf = parts.get(DECISION_PDF_PART)
        if pdf is None or not pdf.data.startswith(PDF_SIGNATURE):
            logger.info(
                "ois_sber_decision_without_pdf",
                external_id=issue.external_id,
                parts=sorted(parts),
            )
            raise SberDecisionUnavailableError("в ответе нет PDF-части smartContractDecisionpdf")

        signature = parts.get(DECISION_SIG_PART)
        extra: dict[str, Any] = {
            "decision_signature_present": signature is not None,
            "decision_signature_size_bytes": (
                len(signature.data) if signature is not None else None
            ),
        }
        response_part = parts.get(DECISION_RESPONSE_PART)
        if response_part is not None:
            try:
                extra["decision_response"] = json.loads(response_part.data.decode("utf-8"))
            except ValueError:
                extra["decision_response"] = None
        file_name = pdf.file_name or f"Решение о выпуске {issue.external_id}.pdf"
        return pdf.data, file_name, extra

    async def fetch_document(
        self,
        session: AsyncSession,
        storage: FileStorage,
        *,
        issue: RawOisIssue,
    ) -> DocumentRef | None:
        """Скачать решение, не прерывая синхронизацию из-за одного выпуска.

        Не раскрытые решения (400 ``SCIDS_BCH_0002`` / ``SCIDS_VALIDATION_0006``,
        403), битый multipart и недоступный PDF логируются как пропуск:
        выпуск сохраняется без документа и остаётся ``needs_extraction``.

        При заданной отсечке ``since`` PDF погашенных ранее выпусков (дата
        погашения из ``repaymentConditions`` раньше ``since``) не скачивается —
        такой выпуск уже не попадает в интересующий период. Если документ был
        сохранён в ``FileStorage`` в прошлый прогон, он по-прежнему
        переиспользуется без повторной загрузки.
        """
        self.last_unavailable_reason = None
        if self._matured_before_since(issue):
            existing = await self._reuse_document(session, storage, issue=issue)
            logger.info(
                "ois_sber_document_skipped_since",
                external_id=issue.external_id,
                maturity_date=issue.maturity_date.isoformat() if issue.maturity_date else None,
                reused=existing is not None,
            )
            return existing
        try:
            return await super().fetch_document(session, storage, issue=issue)
        except SberDecisionUnavailableError as exc:
            self.last_unavailable_reason = DocumentUnavailableReason.SBER_UNAVAILABLE
            logger.warning(
                "ois_sber_document_skipped",
                external_id=issue.external_id,
                url=issue.pdf_url,
                error=type(exc).__name__,
                detail=str(exc)[:300],
            )
            return None
        except (SberMultipartError, RawDocumentError) as exc:
            self.last_unavailable_reason = DocumentUnavailableReason.NOT_A_DOCUMENT
            logger.warning(
                "ois_sber_document_skipped",
                external_id=issue.external_id,
                url=issue.pdf_url,
                error=type(exc).__name__,
                detail=str(exc)[:300],
            )
            return None
        except MarketHttpError as exc:
            logger.warning(
                "ois_sber_document_failed",
                external_id=issue.external_id,
                url=issue.pdf_url,
                error=type(exc).__name__,
                detail=str(exc)[:300],
            )
            return None

    def _matured_before_since(self, issue: RawOisIssue) -> bool:
        """Выпуск погашен раньше отсечки ``since`` (``False`` — отсечки нет)."""
        return (
            self._since is not None
            and issue.maturity_date is not None
            and issue.maturity_date < self._since
        )


__all__ = [
    "CARD_URL",
    "DECISION_PDF_PART",
    "DECISION_RESPONSE_PART",
    "DECISION_SIG_PART",
    "DECISION_URL",
    "DEFAULT_STATUSES",
    "DEFAULT_TEMPLATE_IDS",
    "ISSUE_PAGE_URL",
    "LIST_URL",
    "MAX_CONCURRENT_REQUESTS",
    "SBER_SITE",
    "SBER_STATUS_MAP",
    "UNKNOWN_STATUS",
    "MultipartPart",
    "RepaymentConditions",
    "SberConnector",
    "SberContract",
    "SberDecisionUnavailableError",
    "SberMultipartError",
    "attribute_values",
    "contract_item",
    "coupon_type_from_template",
    "decision_error_code",
    "list_url",
    "meta_values",
    "normalize_status",
    "page_size_for",
    "parse_contract",
    "parse_iso_date",
    "parse_iso_datetime",
    "parse_multipart",
    "parse_repayment_conditions",
    "qualified_only_from_flag",
]
