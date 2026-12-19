"""Единый асинхронный HTTP-клиент коннекторов рыночных данных.

Требования к внешним вызовам (`.clinerules/01-architecture.md`):

* явный ``User-Agent`` — официальные API просят идентифицировать клиента;
* таймаут на запрос и **повтор с экспоненциальным backoff** — бесплатные API
  ЦБ РФ и MOEX ISS периодически отвечают 429/5xx и рвут соединения;
* структурированное логирование каждой попытки (structlog);
* проверка TLS по умолчанию включена; для iss.moex.com на чистом Windows нужен
  дополнительный корневой сертификат Минцифры (``MARKET_HTTP_CA_BUNDLE``).

Клиент не знает о бизнес-логике и БД — только транспорт.
"""

from __future__ import annotations

import asyncio
import re
import ssl
from dataclasses import dataclass
from types import TracebackType
from typing import Self
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import certifi
import httpx
import structlog

from core.config import Settings

logger = structlog.get_logger(__name__)

#: Коды, при которых имеет смысл повторить запрос.
RETRYABLE_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504})

#: Имена query-параметров, значения которых запрещено писать в логи и ошибки.
_SENSITIVE_QUERY_KEYS = frozenset({"key", "api_key", "apikey", "token", "access_token", "secret"})
_SENSITIVE_QUERY_RE = re.compile(
    r"([?&](?:key|api_key|apikey|token|access_token|secret)=)[^&\s'\"]+",
    re.IGNORECASE,
)


def redact_url(url: str) -> str:
    """Скрыть значения секретных query-параметров (``key``, ``token`` и т.д.) в URL."""
    if not url or "=" not in url:
        return url
    parts = urlsplit(url)
    if not parts.query:
        return url
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    changed = False
    redacted_pairs: list[tuple[str, str]] = []
    for name, value in pairs:
        if name.casefold() in _SENSITIVE_QUERY_KEYS:
            redacted_pairs.append((name, "***"))
            changed = True
        else:
            redacted_pairs.append((name, value))
    if not changed:
        return url
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(redacted_pairs), parts.fragment)
    )


def _redact_text(text: str) -> str:
    """Скрыть секретные query-параметры в произвольном тексте ошибки."""
    return _SENSITIVE_QUERY_RE.sub(r"\1***", text)


class MarketHttpError(RuntimeError):
    """Источник не отдал данные после всех попыток."""


@dataclass(frozen=True, slots=True)
class HttpSettings:
    """Параметры транспорта, извлечённые из общих настроек приложения."""

    timeout_seconds: float = 25.0
    max_retries: int = 3
    backoff_seconds: float = 0.7
    user_agent: str = "DFA-Analyzer/0.1"
    verify_tls: bool = True
    ca_bundle: str | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> HttpSettings:
        """Собрать параметры транспорта из `core.config.Settings`."""
        bundle = settings.resolved_market_ca_bundle
        return cls(
            timeout_seconds=settings.market_http_timeout_seconds,
            max_retries=max(1, settings.market_http_max_retries),
            backoff_seconds=max(0.0, settings.market_http_backoff_seconds),
            user_agent=settings.market_http_user_agent,
            verify_tls=settings.market_http_verify_tls,
            ca_bundle=str(bundle) if bundle is not None else None,
        )


def build_ssl_context(*, ca_bundle: str | None) -> ssl.SSLContext:
    """Контекст проверки TLS: стандартные корни certifi + дополнительный bundle.

    ``httpx`` при ``verify=<путь>`` использует **только** указанный файл, поэтому
    «дополнительный» сертификат нельзя передать просто путём — он бы отключил
    доверие ко всем публичным корням. Здесь оба набора объединяются.
    """
    context = ssl.create_default_context(cafile=certifi.where())
    if ca_bundle:
        context.load_verify_locations(cafile=ca_bundle)
    return context


class MarketHttpClient:
    """Async HTTP-клиент с ретраями, backoff и структурным логом.

    Использование::

        async with MarketHttpClient.from_settings(settings) as client:
            xml_text = await client.post_text(url, content=envelope, headers=...)
    """

    def __init__(
        self,
        settings: HttpSettings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        verify: ssl.SSLContext | bool
        if settings.verify_tls:
            verify = build_ssl_context(ca_bundle=settings.ca_bundle)
        else:
            verify = False
            logger.warning(
                "market_http_tls_verification_disabled",
                reason="MARKET_HTTP_VERIFY_TLS=false",
            )
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(settings.timeout_seconds),
            headers={
                "User-Agent": settings.user_agent,
                "Accept": "application/json, text/xml;q=0.9, */*;q=0.8",
                "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.5",
            },
            verify=verify,
            follow_redirects=True,
            transport=transport,
        )

    @classmethod
    def from_settings(
        cls, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> MarketHttpClient:
        """Создать клиент из настроек приложения."""
        return cls(HttpSettings.from_settings(settings), transport=transport)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Закрыть пул соединений."""
        await self._client.aclose()

    async def get_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        """GET и вернуть тело ответа строкой."""
        response = await self._request("GET", url, params=params, headers=headers)
        return response.text

    async def get_bytes(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
    ) -> bytes:
        """GET и вернуть тело ответа байтами (PDF «Решения о выпуске»)."""
        response = await self._request("GET", url, params=params, headers=headers)
        return response.content

    async def get_response(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        raise_for_status: bool = True,
    ) -> httpx.Response:
        """GET и вернуть ответ целиком: статус, финальный URL, заголовки, тело.

        Обычным коннекторам достаточно ``get_text``/``get_bytes``. Полный ответ
        нужен диагностике — разведке площадок (`scripts.recon_ois`): она должна
        видеть реальный статус (включая 403 от WAF), адрес после редиректов и
        ``Content-Type``. ``raise_for_status=False`` превращает ошибочный статус
        в обычный ответ вместо исключения; TLS-проверка и ретраи не меняются.
        """
        return await self._request(
            "GET",
            url,
            params=params,
            headers=headers,
            raise_for_status=raise_for_status,
        )

    async def post_text(
        self,
        url: str,
        *,
        content: str,
        headers: dict[str, str] | None = None,
    ) -> str:
        """POST (SOAP) и вернуть тело ответа строкой."""
        response = await self._request("POST", url, content=content, headers=headers)
        return response.text

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        content: str | None = None,
        raise_for_status: bool = True,
    ) -> httpx.Response:
        last_error: Exception | None = None
        last_response: httpx.Response | None = None
        safe_url = redact_url(url)
        for attempt in range(1, self._settings.max_retries + 1):
            try:
                response = await self._client.request(
                    method,
                    url,
                    params=params,
                    headers=headers,
                    content=content.encode("utf-8") if content is not None else None,
                )
            except httpx.TransportError as exc:
                last_error = exc
                logger.warning(
                    "market_http_transport_error",
                    url=safe_url,
                    attempt=attempt,
                    max_attempts=self._settings.max_retries,
                    error=type(exc).__name__,
                    detail=_redact_text(str(exc)),
                )
            else:
                last_response = response
                if response.status_code not in RETRYABLE_STATUS_CODES:
                    if raise_for_status and response.is_error:
                        msg = f"{method} {safe_url} -> HTTP {response.status_code}"
                        raise MarketHttpError(msg)
                    logger.debug(
                        "market_http_ok",
                        url=safe_url,
                        status=response.status_code,
                        attempt=attempt,
                        bytes=len(response.content),
                    )
                    return response
                last_error = MarketHttpError(
                    f"{method} {safe_url} -> HTTP {response.status_code} (retryable)"
                )
                logger.warning(
                    "market_http_retryable_status",
                    url=safe_url,
                    attempt=attempt,
                    status=response.status_code,
                )

            if attempt < self._settings.max_retries:
                await asyncio.sleep(self._settings.backoff_seconds * (2 ** (attempt - 1)))

        if not raise_for_status and last_response is not None:
            # Диагностический режим: исчерпанные ретраи отдают последний ответ,
            # чтобы вызывающий увидел настоящий статус (429/503), а не исключение.
            return last_response

        msg = (
            f"{method} {safe_url}: не удалось получить ответ после "
            f"{self._settings.max_retries} попыток"
        )
        raise MarketHttpError(msg) from last_error
