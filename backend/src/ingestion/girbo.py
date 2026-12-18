"""Коннектор официальной бухотчётности ФНС — ГИР БО (`bo.nalog.gov.ru`).

ГИР БО (Государственный информационный ресурс бухгалтерской отчётности) —
единственный официальный источник годовой БФО: он отдаёт и ИНН организации по
ОГРН, и структурированные строки баланса/ОФР по кодам (1600, 1300, 1410, 1510,
1250, 1200, 2110, 2400), без капчи и без ключей API.

Используемые эндпоинты (проверены на живом источнике 10.12.2026):

* поиск организации — ``GET /advanced-search/organizations/search?query=<ИНН|ОГРН|название>``,
  поле ``inn`` приходит с HTML-подсветкой (``<strong>…</strong>``) — её снимаем;
* годовая отчётность — ``GET /nbo/organizations/{organization_id}/bfo/``:
  массив отчётов, в каждом ``typeCorrections[].correction`` с ``balance`` и
  ``financialResult`` (ключи ``current<код>`` / ``previous<код>``).

Важно: **суммы в ГИР БО — в тысячах рублей**. Коннектор переводит их в рубли
(``× 1000``) строго в ``Decimal`` до записи в ``issuer_financials``, чтобы
единицы совпадали с демо-данными и ``dfa_issues.issue_volume``.

Слой — `ingestion`: пишет Raw (`raw_documents`) и нормализованные таблицы
(`issuers`, `issuer_financials`, `dfa_issues`), не зная об API.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from html import unescape
from typing import Any, Final, cast

import structlog
from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import now_utc
from db.models.issue import DfaIssue
from db.models.issuer import Issuer, IssuerFinancial
from domain.inn import InvalidInnError, validate_inn
from domain.issuer_kind import IssuerKind, classify_issuer
from domain.money import quantize_money
from ingestion.egrul import EGRUL_URL, SOURCE_EGRUL, EgrulParseError, lookup_by_ogrn
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.issuer_linking import link_issues_by_name
from ingestion.raw import (
    SOURCE_GIRBO_BFO,
    SOURCE_GIRBO_SEARCH,
    json_payload,
    store_raw_document,
)

logger = structlog.get_logger(__name__)

#: Базовый адрес ГИР БО. `bo.nalog.ru` отвечает 302 на `bo.nalog.gov.ru`.
GIRBO_BASE_URL = "https://bo.nalog.gov.ru"
GIRBO_SEARCH_URL = f"{GIRBO_BASE_URL}/advanced-search/organizations/search"
GIRBO_BFO_URL = f"{GIRBO_BASE_URL}/nbo/organizations/{{organization_id}}/bfo/"
#: Идентификатор источника в `issuer_financials.source`.
GIRBO_SOURCE = "girbo"
#: ГИР БО публикует суммы в тысячах рублей — переводим в рубли.
THOUSAND = Decimal(1000)
#: Размер страницы поиска (в выдачу попадает первая страница).
SEARCH_PAGE_SIZE = 20
#: Сколько последних отчётных лет забирать по умолчанию.
DEFAULT_YEARS = 3

BALANCE_TOTAL_ASSETS = "1600"
BALANCE_CURRENT_ASSETS = "1200"
BALANCE_CASH = "1250"
BALANCE_EQUITY = "1300"
BALANCE_LONG_TERM_DEBT = "1410"
BALANCE_SHORT_TERM_DEBT = "1510"
BALANCE_RECEIVABLES = "1230"
INCOME_REVENUE = "2110"
INCOME_NET_PROFIT = "2400"
INCOME_PROFIT_BEFORE_TAX = "2300"
INCOME_INTEREST_EXPENSE = "2330"

_HTML_TAGS = re.compile(r"<[^>]+>")


class GirboParseError(ValueError):
    """Ответ ГИР БО не соответствует ожидаемой структуре."""


@dataclass(frozen=True, slots=True)
class GirboOrganization:
    """Организация из результата поиска ГИР БО."""

    organization_id: int
    inn: str
    ogrn: str | None
    short_name: str | None
    status_code: str | None


@dataclass(frozen=True, slots=True)
class GirboFinancials:
    """Годовая отчётность организации в рублях (нормализованная выжимка)."""

    year: int
    revenue: Decimal | None = None
    net_profit: Decimal | None = None
    total_debt: Decimal | None = None
    short_term_debt: Decimal | None = None
    long_term_debt: Decimal | None = None
    equity: Decimal | None = None
    cash: Decimal | None = None
    current_assets: Decimal | None = None
    total_assets: Decimal | None = None
    interest_expense: Decimal | None = None
    profit_before_tax: Decimal | None = None
    receivables: Decimal | None = None
    bfo_id: int | None = None

    @property
    def is_empty(self) -> bool:
        """Ни одной строки отчётности разобрать не удалось."""
        return all(
            value is None
            for value in (
                self.revenue,
                self.net_profit,
                self.total_debt,
                self.equity,
                self.cash,
                self.current_assets,
                self.total_assets,
                self.interest_expense,
                self.profit_before_tax,
                self.receivables,
            )
        )


@dataclass(frozen=True, slots=True)
class GirboIssuerFinancials:
    """Загруженная отчётность одного эмитента (для отчёта прогона)."""

    inn: str
    name: str
    years: tuple[int, ...]
    revenue: Decimal | None
    total_debt: Decimal | None


class GirboGapReason(StrEnum):
    """Причина, по которой по эмитенту нет годовой БФО ГИР БО."""

    NOT_IN_GIRBO = "not_in_girbo"
    NOT_DISCLOSED_BY_KIND = "not_disclosed_by_kind"
    EMPTY_FINANCIALS = "empty"
    SOURCE_ERROR = "source_error"


#: Пояснения причин отсутствия отчётности (консольный отчёт и логи).
GIRBO_GAP_REASONS: Final[dict[GirboGapReason, str]] = {
    GirboGapReason.NOT_IN_GIRBO: "организация не найдена в ГИР БО",
    GirboGapReason.NOT_DISCLOSED_BY_KIND: (
        "не раскрывает БФО в ГИР БО по типу эмитента (банк / SPV)"
    ),
    GirboGapReason.EMPTY_FINANCIALS: "в ГИР БО нет годовой отчётности",
    GirboGapReason.SOURCE_ERROR: "ошибка источника ГИР БО",
}

#: Типы эмитентов, которые не сдают годовую БФО в ГИР БО: кредитные организации
#: отчитываются в Банк России, у SPV-структур часто нет собственной отчётности.
#: Для них «нет данных» — нормальное состояние, а не сетевой сбой.
NOT_DISCLOSED_KINDS: Final[frozenset[IssuerKind]] = frozenset({IssuerKind.BANK, IssuerKind.SPV})


@dataclass(frozen=True, slots=True)
class GirboIssuerGap:
    """Эмитент, по которому годовая БФО в этом прогоне не загружена."""

    inn: str
    name: str
    kind: IssuerKind
    reason: GirboGapReason

    def as_line(self) -> str:
        """Человекочитаемая строка остатка: ИНН, имя, тип эмитента и причина."""
        return f"{self.inn} [{self.kind.value}] {self.name}: {GIRBO_GAP_REASONS[self.reason]}"


@dataclass(frozen=True, slots=True)
class GirboFinancialsLoad:
    """Итог фазы загрузки годовой БФО по всем эмитентам."""

    issuers_checked: int = 0
    financials_written: int = 0
    loaded: tuple[GirboIssuerFinancials, ...] = ()
    failures: tuple[str, ...] = ()
    gaps: tuple[GirboIssuerGap, ...] = ()


@dataclass(frozen=True, slots=True)
class GirboSyncReport:
    """Итог прогона синхронизации ГИР БО."""

    issuers_checked: int = 0
    issuers_linked: int = 0
    issues_linked_by_name: int = 0
    issuers_with_financials: int = 0
    financials_written: int = 0
    failures: tuple[str, ...] = ()
    loaded: tuple[GirboIssuerFinancials, ...] = ()
    gaps: tuple[GirboIssuerGap, ...] = ()

    @property
    def records_processed(self) -> int:
        """Сколько записей записано в аналитические таблицы (для `sync_runs`)."""
        return self.issuers_linked + self.issues_linked_by_name + self.financials_written

    def as_lines(self) -> list[str]:
        """Человекочитаемый отчёт для консоли."""
        lines = [
            (
                f"эмитентов проверено: {self.issuers_checked}, "
                f"ИНН восстановлено по ОГРН: {self.issuers_linked}, "
                f"выпусков привязано по наименованию: {self.issues_linked_by_name}"
            ),
            (
                f"отчётность ГИР БО: эмитентов {self.issuers_with_financials}, "
                f"строк (год × эмитент) записано: {self.financials_written}"
            ),
        ]
        for item in self.loaded:
            years = ", ".join(str(year) for year in item.years) or "нет"
            revenue = format_rub(item.revenue)
            debt = format_rub(item.total_debt)
            lines.append(f"  {item.inn} {item.name}: годы {years}, выручка {revenue}, долг {debt}")
        if self.failures:
            lines.append(f"ошибок по эмитентам: {len(self.failures)}")
            lines.extend(f"  ! {failure}" for failure in self.failures)
        if self.gaps:
            lines.append(f"без годовой БФО: {len(self.gaps)} эмитентов")
            lines.extend(f"  ~ {gap.as_line()}" for gap in self.gaps)
        return lines


def format_rub(value: Decimal | None) -> str:
    """Сумма в рублях для консольного отчёта."""
    if value is None:
        return "—"
    return f"{value:,.2f} ₽".replace(",", " ")


def strip_highlight(value: str) -> str:
    """Снять HTML-подсветку поиска: `<strong>9704168849</strong>` → `9704168849`."""
    return unescape(_HTML_TAGS.sub("", value)).strip()


def _to_decimal(value: object) -> Decimal | None:
    """Привести значение ГИР БО к ``Decimal`` (JSON отдаёт числа как float).

    Десятичная запись берётся из строкового представления: ``Decimal(str(2814100.0))``
    даёт ровно ``2814100.0``, тогда как арифметика на ``float`` потеряла бы копейки.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def parse_search_results(payload: object) -> tuple[GirboOrganization, ...]:
    """Разобрать ответ поиска организаций ГИР БО.

    :raises GirboParseError: если ответ не содержит блока ``content``.
    """
    if not isinstance(payload, Mapping):
        msg = f"Ожидался объект поиска ГИР БО, получено {type(payload).__name__}"
        raise GirboParseError(msg)
    rows = payload.get("content")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)):
        msg = "В ответе поиска ГИР БО нет массива `content`"
        raise GirboParseError(msg)

    organizations: list[GirboOrganization] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        identifier = row.get("id")
        raw_inn = row.get("inn")
        if not isinstance(identifier, int) or not isinstance(raw_inn, str):
            continue
        inn = strip_highlight(raw_inn)
        try:
            inn = validate_inn(inn)
        except InvalidInnError:
            logger.warning("girbo_search_invalid_inn", organization_id=identifier, inn=inn)
            continue
        ogrn = row.get("ogrn")
        short_name = row.get("shortName")
        status_code = row.get("statusCode")
        organizations.append(
            GirboOrganization(
                organization_id=identifier,
                inn=inn,
                ogrn=ogrn if isinstance(ogrn, str) and ogrn.isdigit() else None,
                short_name=strip_highlight(short_name) if isinstance(short_name, str) else None,
                status_code=status_code if isinstance(status_code, str) else None,
            )
        )
    return tuple(organizations)


def find_organization(
    organizations: Iterable[GirboOrganization],
    *,
    inn: str | None = None,
    ogrn: str | None = None,
) -> GirboOrganization | None:
    """Найти организацию по точному совпадению ИНН или ОГРН.

    Неоднозначные совпадения (несколько организаций с тем же ОГРН/ИНН) считаются
    отсутствием результата: связывать эмитента «на глаз» нельзя.
    """
    matches = [
        organization
        for organization in organizations
        if (inn is not None and organization.inn == inn)
        or (ogrn is not None and organization.ogrn == ogrn)
    ]
    return matches[0] if len(matches) == 1 else None


def thousands_to_rub(value: object) -> Decimal | None:
    """Перевести сумму ГИР БО из тысяч рублей в рубли (``× 1000``)."""
    amount = _to_decimal(value)
    if amount is None:
        return None
    return quantize_money(amount * THOUSAND)


def _pick_correction(report: Mapping[str, Any]) -> Mapping[str, Any]:
    """Выбрать актуальную версию отчётности (последняя корректировка)."""
    corrections = [
        item["correction"]
        for item in report.get("typeCorrections") or ()
        if isinstance(item, Mapping) and isinstance(item.get("correction"), Mapping)
    ]
    if not corrections:
        return {}
    return max(corrections, key=lambda correction: _to_decimal(correction.get("id")) or Decimal(0))


def _amount(source: Mapping[str, Any], code: str) -> Decimal | None:
    """Строка отчётности по коду (``current<код>``) в рублях."""
    return thousands_to_rub(source.get(f"current{code}"))


def _sum_amounts(*values: Decimal | None) -> Decimal | None:
    """Сумма доступных слагаемых; ``None``, если слагаемых нет вовсе."""
    known = [value for value in values if value is not None]
    return sum(known, Decimal(0)) if known else None


def parse_bfo_reports(payload: object) -> tuple[GirboFinancials, ...]:
    """Разобрать список годовых отчётов организации.

    Годы идут в том порядке, в каком их отдал источник; выбор последних лет —
    `recent_financials`. Отсутствующие строки баланса/ОФР остаются ``None``.

    :raises GirboParseError: если ответ не является массивом отчётов.
    """
    if not isinstance(payload, Sequence) or isinstance(payload, (str, bytes)):
        msg = f"Ожидался массив отчётов ГИР БО, получено {type(payload).__name__}"
        raise GirboParseError(msg)

    reports: dict[int, GirboFinancials] = {}
    for report in payload:
        if not isinstance(report, Mapping):
            continue
        period = report.get("period")
        if not isinstance(period, str) or not period.isdigit():
            continue
        year = int(period)
        correction = _pick_correction(report)
        balance = correction.get("balance")
        income = correction.get("financialResult")
        balance_map = balance if isinstance(balance, Mapping) else {}
        income_map = income if isinstance(income, Mapping) else {}
        long_term_debt = _amount(balance_map, BALANCE_LONG_TERM_DEBT)
        short_term_debt = _amount(balance_map, BALANCE_SHORT_TERM_DEBT)
        bfo_id = correction.get("id")
        reports[year] = GirboFinancials(
            year=year,
            revenue=_amount(income_map, INCOME_REVENUE),
            net_profit=_amount(income_map, INCOME_NET_PROFIT),
            total_debt=_sum_amounts(long_term_debt, short_term_debt),
            short_term_debt=short_term_debt,
            long_term_debt=long_term_debt,
            equity=_amount(balance_map, BALANCE_EQUITY),
            cash=_amount(balance_map, BALANCE_CASH),
            current_assets=_amount(balance_map, BALANCE_CURRENT_ASSETS),
            total_assets=_amount(balance_map, BALANCE_TOTAL_ASSETS),
            interest_expense=_amount(income_map, INCOME_INTEREST_EXPENSE),
            profit_before_tax=_amount(income_map, INCOME_PROFIT_BEFORE_TAX),
            receivables=_amount(balance_map, BALANCE_RECEIVABLES),
            bfo_id=bfo_id if isinstance(bfo_id, int) else None,
        )
    return tuple(reports.values())


def recent_financials(
    reports: Sequence[GirboFinancials], *, limit: int = DEFAULT_YEARS
) -> tuple[GirboFinancials, ...]:
    """Последние ``limit`` отчётных лет (по убыванию года), без пустых отчётов."""
    useful = [report for report in reports if not report.is_empty]
    ordered = sorted(useful, key=lambda report: report.year, reverse=True)
    return tuple(ordered[:limit]) if limit > 0 else tuple(ordered)


def search_url(
    *, query: str, page: int = 0, size: int = SEARCH_PAGE_SIZE
) -> tuple[str, dict[str, str]]:
    """Адрес и параметры поиска организации в ГИР БО."""
    return GIRBO_SEARCH_URL, {"query": query, "page": str(page), "size": str(size)}


def bfo_url(*, organization_id: int) -> str:
    """Адрес годовой отчётности организации в ГИР БО."""
    return GIRBO_BFO_URL.format(organization_id=organization_id)


async def _fetch_json(
    client: MarketHttpClient,
    url: str,
    *,
    params: dict[str, str] | None = None,
) -> tuple[Any, str]:
    """GET JSON-ответ источника; текст ответа возвращается для контура Raw."""
    text = await client.get_text(url, params=params)
    try:
        return json.loads(text), text
    except json.JSONDecodeError as exc:
        msg = f"ГИР БО вернул не JSON: {url}"
        raise GirboParseError(msg) from exc


async def search_organization(
    client: MarketHttpClient,
    *,
    query: str,
) -> tuple[GirboOrganization | None, Any, str]:
    """Найти организацию по ИНН или ОГРН; вернуть её вместе с сырым ответом."""
    url, params = search_url(query=query)
    document, text = await _fetch_json(client, url, params=params)
    organizations = parse_search_results(document)
    found = find_organization(organizations, inn=query) or find_organization(
        organizations, ogrn=query
    )
    return found, document, text


async def _store_search_raw(
    session: AsyncSession,
    storage: FileStorage,
    *,
    query: str,
    document: Any,
    fetched_at: datetime,
) -> None:
    """Сохранить снимок ответа поиска в контур Raw (идемпотентно по SHA-256)."""
    await store_raw_document(
        session,
        storage,
        source=SOURCE_GIRBO_SEARCH,
        external_id=f"search:{query}"[:256],
        content_type="application/json",
        payload=json_payload(source_url=f"{GIRBO_SEARCH_URL}?query={query}", document=document),
        fetched_at=fetched_at,
    )


async def _store_bfo_raw(
    session: AsyncSession,
    storage: FileStorage,
    *,
    organization_id: int,
    document: Any,
    fetched_at: datetime,
) -> None:
    """Сохранить снимок годовой отчётности в контур Raw."""
    await store_raw_document(
        session,
        storage,
        source=SOURCE_GIRBO_BFO,
        external_id=f"bfo:{organization_id}",
        content_type="application/json",
        payload=json_payload(
            source_url=bfo_url(organization_id=organization_id), document=document
        ),
        fetched_at=fetched_at,
    )


async def _upsert_issuer(
    session: AsyncSession,
    *,
    inn: str,
    ogrn: str | None,
    short_name: str | None,
    fallback_name: str | None,
) -> Issuer:
    """Найти или создать эмитента по ИНН, дополнив карточку ОГРН и названием."""
    issuer = await session.scalar(select(Issuer).where(Issuer.inn == inn))
    name = (short_name or fallback_name or inn)[:512]
    if issuer is None:
        issuer = Issuer(
            inn=inn,
            name=name,
            short_name=(short_name or None),
            ogrn=ogrn,
            is_demo=False,
        )
        session.add(issuer)
        await session.flush()
        logger.info("girbo_issuer_created", inn=inn, name=name)
        return issuer
    if not issuer.ogrn and ogrn:
        issuer.ogrn = ogrn
    if not issuer.short_name and short_name:
        issuer.short_name = short_name[:256]
    return issuer


async def _find_by_ogrn_in_girbo(
    session: AsyncSession,
    storage: FileStorage,
    *,
    client: MarketHttpClient,
    ogrn: str,
    issuer_name: str | None,
) -> GirboOrganization | None:
    """Найти организацию в ГИР БО по ОГРН (прямым запросом или по названию).

    Поиск ГИР БО принимает ИНН или название, но не ОГРН, поэтому ОГРН
    проверяется точным совпадением в выдаче. Прямой запрос оставлен на случай,
    если источник начнёт поддерживать поиск по ОГРН.
    """
    organization, document, _ = await search_organization(client, query=ogrn)
    await _store_search_raw(session, storage, query=ogrn, document=document, fetched_at=now_utc())
    if organization is not None:
        return organization
    if not issuer_name:
        return None
    _, name_document, _ = await search_organization(client, query=issuer_name)
    await _store_search_raw(
        session, storage, query=issuer_name, document=name_document, fetched_at=now_utc()
    )
    organizations = parse_search_results(name_document)
    return find_organization(organizations, ogrn=ogrn)


async def _link_issuer_by_egrul(
    session: AsyncSession,
    storage: FileStorage,
    *,
    client: MarketHttpClient,
    ogrn: str,
    issuer_name: str | None,
) -> Issuer | None:
    """Восстановить ИНН по ОГРН через выписку ЕГРЮЛ и создать эмитента."""
    organization, document = await lookup_by_ogrn(client, ogrn=ogrn)
    await store_raw_document(
        session,
        storage,
        source=SOURCE_EGRUL,
        external_id=f"ogrn:{ogrn}",
        content_type="application/json",
        payload=json_payload(source_url=f"{EGRUL_URL}?query={ogrn}", document=document),
        fetched_at=now_utc(),
    )
    if organization is None:
        return None
    short_name = organization.name[:256] if organization.name else None
    logger.info("girbo_issuer_inn_resolved_by_egrul", ogrn=ogrn, inn=organization.inn)
    return await _upsert_issuer(
        session,
        inn=organization.inn,
        ogrn=ogrn,
        short_name=short_name,
        fallback_name=issuer_name,
    )


async def link_issuers_by_ogrn(
    session: AsyncSession,
    storage: FileStorage,
    *,
    client: MarketHttpClient,
    request_pause_seconds: float = 0.5,
) -> tuple[int, list[str]]:
    """Восстановить ИНН выпусков по ОГРН из PDF (ГИР БО + ЕГРЮЛ).

    ОИС не публикует ИНН, а в PDF «Решение о выпуске» есть ОГРН. ИНН берётся
    только после проверки контрольной суммы (`domain.inn.validate_inn`) и при
    точном совпадении ОГРН; фейковые ИНН не создаются. Порядок источников:

    1. поиск ГИР БО по ОГРН, затем по названию эмитента с проверкой ОГРН;
    2. выписка ЕГРЮЛ по ОГРН — официальная связка «ОГРН → ИНН».

    :returns: ``(сколько эмитентов связано, список ошибок по организациям)``.
    """
    rows = (
        await session.execute(
            select(DfaIssue.issuer_ogrn, DfaIssue.issuer_name)
            .where(DfaIssue.issuer_inn.is_(None), DfaIssue.issuer_ogrn.is_not(None))
            .distinct()
        )
    ).all()

    linked = 0
    failures: list[str] = []
    cache: dict[str, Issuer | None] = {}
    for ogrn, issuer_name in rows:
        if not ogrn:
            continue
        if ogrn in cache:
            issuer = cache[ogrn]
        else:
            await asyncio.sleep(max(0.0, request_pause_seconds))
            issuer = None
            try:
                organization = await _find_by_ogrn_in_girbo(
                    session, storage, client=client, ogrn=ogrn, issuer_name=issuer_name
                )
                if organization is not None:
                    issuer = await _upsert_issuer(
                        session,
                        inn=organization.inn,
                        ogrn=organization.ogrn or ogrn,
                        short_name=organization.short_name,
                        fallback_name=issuer_name,
                    )
                else:
                    issuer = await _link_issuer_by_egrul(
                        session,
                        storage,
                        client=client,
                        ogrn=ogrn,
                        issuer_name=issuer_name,
                    )
            except (MarketHttpError, GirboParseError, EgrulParseError) as exc:
                logger.warning(
                    "girbo_ogrn_lookup_failed",
                    ogrn=ogrn,
                    error=type(exc).__name__,
                    detail=str(exc),
                )
                failures.append(f"ОГРН {ogrn}: {type(exc).__name__}: {exc}"[:300])
                cache[ogrn] = None
                continue
            cache[ogrn] = issuer

        if issuer is None:
            logger.info("girbo_organization_not_found", ogrn=ogrn, issuer_name=issuer_name)
            continue
        result = cast(
            "CursorResult[Any]",
            await session.execute(
                update(DfaIssue)
                .where(DfaIssue.issuer_ogrn == ogrn, DfaIssue.issuer_inn.is_(None))
                .values(issuer_inn=issuer.inn)
            ),
        )
        linked += 1
        logger.info(
            "girbo_issuer_inn_resolved",
            ogrn=ogrn,
            inn=issuer.inn,
            issues=result.rowcount,
        )

    await session.flush()
    return linked, failures


async def upsert_issuer_financials(
    session: AsyncSession,
    *,
    issuer_inn: str,
    financials: GirboFinancials,
    fetched_at: datetime,
) -> bool:
    """Идемпотентно записать год отчётности по ключу `(issuer_inn, year)`.

    :returns: ``True``, если строка создана или обновлена.
    """
    row = await session.scalar(
        select(IssuerFinancial).where(
            IssuerFinancial.issuer_inn == issuer_inn,
            IssuerFinancial.year == financials.year,
        )
    )
    if row is None:
        row = IssuerFinancial(
            issuer_inn=issuer_inn,
            year=financials.year,
            active_lawsuits_sum=Decimal(0),
        )
        session.add(row)
    row.revenue = financials.revenue
    row.net_profit = financials.net_profit
    row.total_debt = financials.total_debt
    row.short_term_debt = financials.short_term_debt
    row.long_term_debt = financials.long_term_debt
    row.equity = financials.equity
    row.cash = financials.cash
    row.current_assets = financials.current_assets
    row.total_assets = financials.total_assets
    row.interest_expense = financials.interest_expense
    row.profit_before_tax = financials.profit_before_tax
    row.receivables = financials.receivables
    row.source = GIRBO_SOURCE
    row.fetched_at = fetched_at
    await session.flush()
    return True


async def load_issuer_financials(
    session: AsyncSession,
    storage: FileStorage,
    *,
    client: MarketHttpClient,
    limit: int = 0,
    years: int = DEFAULT_YEARS,
    request_pause_seconds: float = 0.5,
) -> GirboFinancialsLoad:
    """Загрузить годовую БФО не-демо эмитентов из ГИР БО.

    Порядок обхода: сначала эмитенты **без** единой строки отчётности, затем
    остальные (внутри групп — по ИНН). Так ``limit`` добирает пробелы, а не
    перечитывает каждый раз первые эмитенты по алфавиту ИНН.

    Ошибка по одной компании не валит прогон: она попадает в ``failures``,
    остальные эмитенты обрабатываются дальше. Отсутствие данных — не ошибка:
    причина попадает в ``gaps`` (``not_in_girbo`` / ``not_disclosed_by_kind`` /
    ``empty``), поэтому банк или SPV, не сдающий БФО в ГИР БО, не выглядит как
    сетевой сбой.
    """
    has_financials = (
        select(IssuerFinancial.id).where(IssuerFinancial.issuer_inn == Issuer.inn).exists()
    )
    statement = (
        select(Issuer).where(Issuer.is_demo.is_(False)).order_by(has_financials.asc(), Issuer.inn)
    )
    if limit > 0:
        statement = statement.limit(limit)
    issuers = list(await session.scalars(statement))

    written = 0
    loaded: list[GirboIssuerFinancials] = []
    failures: list[str] = []
    gaps: list[GirboIssuerGap] = []
    for issuer in issuers:
        await asyncio.sleep(max(0.0, request_pause_seconds))
        kind = classify_issuer(inn=issuer.inn, name=issuer.name, short_name=issuer.short_name).kind
        gap_name = issuer.short_name or issuer.name
        try:
            organization, search_document, _ = await search_organization(client, query=issuer.inn)
            await _store_search_raw(
                session,
                storage,
                query=issuer.inn,
                document=search_document,
                fetched_at=now_utc(),
            )
            if organization is None:
                reason = (
                    GirboGapReason.NOT_DISCLOSED_BY_KIND
                    if kind in NOT_DISCLOSED_KINDS
                    else GirboGapReason.NOT_IN_GIRBO
                )
                logger.info(
                    "girbo_organization_not_found",
                    inn=issuer.inn,
                    kind=kind.value,
                    reason=reason.value,
                )
                gaps.append(GirboIssuerGap(inn=issuer.inn, name=gap_name, kind=kind, reason=reason))
                continue
            document, _ = await _fetch_json(
                client, bfo_url(organization_id=organization.organization_id)
            )
            await _store_bfo_raw(
                session,
                storage,
                organization_id=organization.organization_id,
                document=document,
                fetched_at=now_utc(),
            )
            reports = recent_financials(parse_bfo_reports(document), limit=years)
        except (MarketHttpError, GirboParseError) as exc:
            logger.warning(
                "girbo_financials_failed",
                inn=issuer.inn,
                error=type(exc).__name__,
                detail=str(exc),
            )
            failures.append(f"ИНН {issuer.inn}: {type(exc).__name__}: {exc}"[:300])
            gaps.append(
                GirboIssuerGap(
                    inn=issuer.inn,
                    name=gap_name,
                    kind=kind,
                    reason=GirboGapReason.SOURCE_ERROR,
                )
            )
            continue

        if not reports:
            logger.info("girbo_financials_empty", inn=issuer.inn)
            gaps.append(
                GirboIssuerGap(
                    inn=issuer.inn,
                    name=gap_name,
                    kind=kind,
                    reason=GirboGapReason.EMPTY_FINANCIALS,
                )
            )
            continue
        fetched_at = now_utc()
        for report in reports:
            if await upsert_issuer_financials(
                session, issuer_inn=issuer.inn, financials=report, fetched_at=fetched_at
            ):
                written += 1
        loaded.append(
            GirboIssuerFinancials(
                inn=issuer.inn,
                name=issuer.short_name or issuer.name,
                years=tuple(report.year for report in reports),
                revenue=reports[0].revenue,
                total_debt=reports[0].total_debt,
            )
        )
        logger.info(
            "girbo_issuer_financials_loaded",
            inn=issuer.inn,
            years=[report.year for report in reports],
            revenue=str(reports[0].revenue),
            total_debt=str(reports[0].total_debt),
        )

    await session.flush()
    return GirboFinancialsLoad(
        issuers_checked=len(issuers),
        financials_written=written,
        loaded=tuple(loaded),
        failures=tuple(failures),
        gaps=tuple(gaps),
    )


async def sync_girbo(
    session: AsyncSession,
    storage: FileStorage,
    *,
    client: MarketHttpClient,
    limit: int = 0,
    years: int = DEFAULT_YEARS,
    request_pause_seconds: float = 0.5,
) -> GirboSyncReport:
    """Полный прогон ГИР БО: привязка ИНН + загрузка годовой БФО.

    Порядок важен:

    1. выпуски без ИНН получают эмитента по ОГРН из PDF (ГИР БО + ЕГРЮЛ);
    2. выпуски, чьё наименование эмитента однозначно совпало с уже известным
       живым эмитентом, привязываются к нему офлайн (`ingestion.issuer_linking`);
    3. по всем не-демо эмитентам загружается годовая отчётность (сначала те,
       у кого отчётности ещё нет).

    :param limit: сколько эмитентов максимум обработать в фазе 3
        (``0`` — все; привязка ИНН лимитом не ограничивается).
    :param years: сколько последних отчётных лет сохранять.
    :param request_pause_seconds: вежливая пауза между запросами к ФНС.
    """
    linked, link_failures = await link_issuers_by_ogrn(
        session,
        storage,
        client=client,
        request_pause_seconds=request_pause_seconds,
    )
    name_links = await link_issues_by_name(session)
    load = await load_issuer_financials(
        session,
        storage,
        client=client,
        limit=limit,
        years=years,
        request_pause_seconds=request_pause_seconds,
    )
    report = GirboSyncReport(
        issuers_checked=load.issuers_checked,
        issuers_linked=linked,
        issues_linked_by_name=name_links.issues_linked,
        issuers_with_financials=len(load.loaded),
        financials_written=load.financials_written,
        failures=(*link_failures, *load.failures),
        loaded=load.loaded,
        gaps=load.gaps,
    )
    logger.info(
        "girbo_sync_finished",
        issuers_checked=report.issuers_checked,
        issuers_linked=linked,
        issues_linked_by_name=report.issues_linked_by_name,
        issuers_with_financials=report.issuers_with_financials,
        financials_written=report.financials_written,
        failures=len(report.failures),
        gaps=len(report.gaps),
    )
    return report


__all__ = [
    "DEFAULT_YEARS",
    "GIRBO_BASE_URL",
    "GIRBO_GAP_REASONS",
    "GIRBO_SOURCE",
    "NOT_DISCLOSED_KINDS",
    "THOUSAND",
    "GirboFinancials",
    "GirboFinancialsLoad",
    "GirboGapReason",
    "GirboIssuerFinancials",
    "GirboIssuerGap",
    "GirboOrganization",
    "GirboParseError",
    "GirboSyncReport",
    "bfo_url",
    "find_organization",
    "format_rub",
    "link_issuers_by_ogrn",
    "load_issuer_financials",
    "parse_bfo_reports",
    "parse_search_results",
    "recent_financials",
    "search_organization",
    "search_url",
    "strip_highlight",
    "sync_girbo",
    "thousands_to_rub",
    "upsert_issuer_financials",
]
