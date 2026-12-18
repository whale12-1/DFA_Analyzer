"""Коннектор MOEX ISS: облигации эмитентов и кривая бескупонной доходности ОФЗ.

Бесплатный JSON API ``https://iss.moex.com/iss/``. Каждый ответ ISS — это набор
именованных блоков ``{"columns": [...], "data": [[...]]}``; парсеры ниже
превращают их в типизированные структуры с ``Decimal``/``date``.

Используемые эндпоинты:

* ``/iss/securities.json?q=<имя>&group_by=group&group_by_filter=stock_bonds`` —
  поиск бумаг эмитента (в ответе есть ``emitent_inn`` — фильтруем строго по ИНН);
* ``/iss/engines/stock/markets/bonds/securities/{secid}.json`` — режим торгов,
  YTM (``YIELD`` / ``EFFECTIVEYIELD``), дата погашения, оборот ``VALTODAY``;
* ``/iss/engines/stock/zcyc.json`` — точки G-curve ОФЗ (блок ``yearyields``).

Погашенные бумаги и бумаги без валидной доходности **не пишутся** в
``moex_bonds``: бенчмарк должен быть живым (см. `domain.benchmark`).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from core.storage import FileStorage
from core.time import now_utc
from db.models.issue import DfaIssue
from db.models.issuer import Issuer
from db.models.moex import MoexBond
from db.models.rates import CbrKeyRate, OfzYieldCurve
from domain.benchmark import is_plausible_bond_ytm, ytm_upper_bound
from domain.inn import is_valid_inn
from domain.money import ensure_decimal
from domain.names import clean_issuer_name, company_names_match, normalize_company_name
from domain.types import LiquidityTier
from ingestion.http import MarketHttpClient, MarketHttpError
from ingestion.raw import (
    SOURCE_MOEX_BOND,
    SOURCE_MOEX_SECURITIES,
    SOURCE_MOEX_ZCYC,
    json_payload,
    store_raw_document,
)

logger = structlog.get_logger(__name__)

MOEX_ISS_BASE_URL = "https://iss.moex.com/iss"
BOND_GROUP = "stock_bonds"
#: Доски, на которых торгуются корпоративные облигации (основной и «гос.» режим).
BOND_BOARD_IDS = ("TQCB", "TQOB")
#: Защита от бесконечной пагинации выгрузки доски.
BOARD_MAX_ROWS = 20000
#: Порог «высокой» ликвидности: оборот ≥ 10 млн ₽ или ≥ 100 сделок за день.
HIGH_LIQUIDITY_TURNOVER = Decimal("10000000")
HIGH_LIQUIDITY_TRADES = 100
#: Порог «средней» ликвидности: оборот ≥ 1 млн ₽ или ≥ 10 сделок за день.
MEDIUM_LIQUIDITY_TURNOVER = Decimal("1000000")
MEDIUM_LIQUIDITY_TRADES = 10


def is_plausible_ytm(ytm: Decimal | None, *, key_rate_percent: Decimal | None = None) -> bool:
    """YTM пригодна для сохранения и расчёта спредов.

    Верхний порог реалистичный и зависит от ключевой ставки ЦБ
    (`domain.benchmark.ytm_upper_bound`: ставка + 30 п.п., но не ниже 40%;
    без известной ставки — 50%). MOEX ISS отдаёт 200–800%+ у амортизируемых и
    структурных бумаг — это «мусор», а не рыночная доходность, и в бенчмарки
    он не должен попадать.
    """
    return is_plausible_bond_ytm(ytm, key_rate_percent=key_rate_percent)


class MoexParseError(ValueError):
    """Ответ MOEX ISS не соответствует ожидаемой схеме."""


@dataclass(frozen=True, slots=True)
class MoexSecurityRef:
    """Ссылка на бумагу из поиска ISS."""

    secid: str
    short_name: str
    emitent_inn: str | None
    is_traded: bool
    primary_boardid: str | None
    emitent_title: str | None = None


@dataclass(frozen=True, slots=True)
class MoexBoardBond:
    """Облигация из выгрузки режима торгов (доска TQCB/TQOB)."""

    secid: str
    board_id: str
    short_name: str
    maturity_date: date | None


@dataclass(frozen=True, slots=True)
class MoexBondQuote:
    """Рыночные данные облигации на дату выгрузки."""

    secid: str
    short_name: str
    ytm_percent: Decimal | None
    maturity_date: date | None
    turnover_rub: Decimal | None
    num_trades: int | None
    is_traded: bool
    board_id: str | None


@dataclass(frozen=True, slots=True)
class OfzCurvePoint:
    """Точка кривой ОФЗ из блока ``yearyields``."""

    curve_date: date
    tenor_years: Decimal
    ytm_percent: Decimal


@dataclass(frozen=True, slots=True)
class MoexSyncResult:
    """Итог синхронизации облигаций эмитентов."""

    issuers_processed: int
    bonds_found: int
    bonds_saved: int
    bonds_skipped: int
    bonds_stale_marked: int
    raw_documents_created: int
    board_bonds_total: int = 0


@dataclass(frozen=True, slots=True)
class OfzSyncResult:
    """Итог синхронизации кривой ОФЗ."""

    curve_date: date | None
    points_saved: int
    raw_document_created: bool


def _block(payload: Mapping[str, Any], name: str) -> tuple[list[str], list[list[Any]]]:
    """Достать блок ISS: ``(columns, data)`` с нормализацией имён колонок."""
    section = payload.get(name)
    if not isinstance(section, Mapping):
        return [], []
    columns = [str(column).lower() for column in section.get("columns") or []]
    rows = [row for row in (section.get("data") or []) if isinstance(row, list)]
    return columns, rows


def _row_dict(columns: Sequence[str], row: Sequence[Any]) -> dict[str, Any]:
    """Собрать словарь «колонка → значение» для строки ISS."""
    return {column: row[index] for index, column in enumerate(columns) if index < len(row)}


def _to_decimal(value: Any, *, field: str) -> Decimal | None:
    """Привести значение ISS к ``Decimal``; ``None`` для пустых/null.

    ISS отдаёт числа как JSON-числа (в Python это ``float``), а домен запрещает
    ``float``: значение переводится в ``Decimal`` **через строку**, поэтому
    двоичная погрешность не попадает в расчёты.
    """
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return ensure_decimal(str(value), field=field)
    except ValueError:
        return None


def _to_date(value: Any) -> date | None:
    """Разобрать дату ISS (``YYYY-MM-DD``); ``0000-00-00`` — нет даты."""
    if not isinstance(value, str) or not value or value.startswith("0000"):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _to_int(value: Any) -> int | None:
    """Привести значение ISS к целому; ``None`` для пустых/null."""
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def liquidity_tier(*, turnover_rub: Decimal | None, num_trades: int | None) -> LiquidityTier:
    """Оценить ликвидность облигации по дневному обороту и числу сделок."""
    turnover = turnover_rub if turnover_rub is not None else Decimal(0)
    trades = num_trades if num_trades is not None else 0
    if turnover >= HIGH_LIQUIDITY_TURNOVER or trades >= HIGH_LIQUIDITY_TRADES:
        return LiquidityTier.HIGH
    if turnover >= MEDIUM_LIQUIDITY_TURNOVER or trades >= MEDIUM_LIQUIDITY_TRADES:
        return LiquidityTier.MEDIUM
    return LiquidityTier.LOW


def parse_securities_search(payload: Mapping[str, Any]) -> tuple[MoexSecurityRef, ...]:
    """Разобрать ответ ``/iss/securities.json`` (поиск бумаг эмитента)."""
    columns, rows = _block(payload, "securities")
    if not columns:
        msg = "В ответе MOEX ISS нет блока securities"
        raise MoexParseError(msg)
    result: list[MoexSecurityRef] = []
    for row in rows:
        item = _row_dict(columns, row)
        secid = item.get("secid")
        if not isinstance(secid, str) or not secid:
            continue
        result.append(
            MoexSecurityRef(
                secid=secid,
                short_name=str(item.get("shortname") or item.get("name") or secid),
                emitent_inn=_optional_str(item.get("emitent_inn")),
                is_traded=bool(_to_int(item.get("is_traded"))),
                primary_boardid=_optional_str(item.get("primary_boardid")),
                emitent_title=_optional_str(item.get("emitent_title")),
            )
        )
    return tuple(result)


def parse_board_securities(payload: Mapping[str, Any]) -> tuple[MoexBoardBond, ...]:
    """Разобрать выгрузку режима торгов ``/boards/{board}/securities.json``."""
    columns, rows = _block(payload, "securities")
    if not columns:
        msg = "В ответе MOEX ISS нет блока securities (выгрузка доски)"
        raise MoexParseError(msg)
    result: list[MoexBoardBond] = []
    for row in rows:
        item = _row_dict(columns, row)
        secid = _optional_str(item.get("secid"))
        if secid is None:
            continue
        result.append(
            MoexBoardBond(
                secid=secid,
                board_id=_optional_str(item.get("boardid")) or "",
                short_name=_optional_str(item.get("shortname")) or secid,
                maturity_date=_to_date(item.get("matdate")),
            )
        )
    return tuple(result)


def _optional_str(value: Any) -> str | None:
    """Строка или ``None`` для пустых значений ISS."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def parse_bond_detail(payload: Mapping[str, Any]) -> MoexBondQuote | None:
    """Разобрать карточку режима торгов облигацией (securities + marketdata).

    Приоритет источников YTM: ``YIELD`` (текущая сделка/расчёт) →
    ``EFFECTIVEYIELD`` (блок ``marketdata_yields``) → ``CLOSEYIELD`` (закрытие).
    :returns: ``None``, если в ответе нет данных по бумаге.
    """
    sec_columns, sec_rows = _block(payload, "securities")
    if not sec_columns or not sec_rows:
        return None
    securities = _row_dict(sec_columns, sec_rows[0])
    secid = _optional_str(securities.get("secid"))
    if secid is None:
        return None

    market_columns, market_rows = _block(payload, "marketdata")
    market = _row_dict(market_columns, market_rows[0]) if market_columns and market_rows else {}
    yields_columns, yields_rows = _block(payload, "marketdata_yields")
    yields = _row_dict(yields_columns, yields_rows[0]) if yields_columns and yields_rows else {}

    ytm = (
        _to_decimal(market.get("yield"), field="yield")
        or _to_decimal(yields.get("effectiveyield"), field="effectiveyield")
        or _to_decimal(market.get("closeyield"), field="closeyield")
    )
    turnover = _to_decimal(market.get("valtoday"), field="valtoday")
    if turnover is None:
        turnover = _to_decimal(market.get("valtoday_rur"), field="valtoday_rur")

    return MoexBondQuote(
        secid=secid,
        short_name=_optional_str(securities.get("shortname")) or secid,
        ytm_percent=ytm,
        maturity_date=_to_date(securities.get("matdate")),
        turnover_rub=turnover,
        num_trades=_to_int(market.get("numtrades")),
        is_traded=(_optional_str(market.get("tradingstatus")) or "").upper() != "N",
        board_id=_optional_str(securities.get("boardid")),
    )


def parse_zcyc(payload: Mapping[str, Any]) -> tuple[OfzCurvePoint, ...]:
    """Разобрать ответ ``/iss/engines/stock/zcyc.json`` (блок ``yearyields``)."""
    columns, rows = _block(payload, "yearyields")
    if not columns:
        msg = "В ответе MOEX ISS нет блока yearyields (кривая ОФЗ)"
        raise MoexParseError(msg)
    result: list[OfzCurvePoint] = []
    for row in rows:
        item = _row_dict(columns, row)
        curve_date = _to_date(item.get("tradedate"))
        tenor = _to_decimal(item.get("period"), field="period")
        value = _to_decimal(item.get("value"), field="value")
        if curve_date is None or tenor is None or value is None or tenor <= 0:
            continue
        result.append(OfzCurvePoint(curve_date=curve_date, tenor_years=tenor, ytm_percent=value))
    if not result:
        msg = "Кривая ОФЗ в ответе MOEX ISS пуста"
        raise MoexParseError(msg)
    return tuple(result)


def securities_search_url(*, issuer_query: str, limit: int) -> tuple[str, dict[str, str]]:
    """URL и параметры поиска облигаций эмитента по названию."""
    return (
        f"{MOEX_ISS_BASE_URL}/securities.json",
        {
            "q": issuer_query,
            "group_by": "group",
            "group_by_filter": BOND_GROUP,
            "limit": str(limit),
            "iss.meta": "off",
        },
    )


def bond_detail_url(*, secid: str) -> tuple[str, dict[str, str]]:
    """URL и параметры карточки режима торгов облигацией."""
    return (
        f"{MOEX_ISS_BASE_URL}/engines/stock/markets/bonds/securities/{secid}.json",
        {"iss.meta": "off"},
    )


def zcyc_url(*, curve_date: date | None = None) -> tuple[str, dict[str, str]]:
    """URL и параметры кривой бескупонной доходности ОФЗ."""
    params = {"iss.meta": "off"}
    if curve_date is not None:
        params["date"] = curve_date.isoformat()
    return f"{MOEX_ISS_BASE_URL}/engines/stock/zcyc.json", params


def board_securities_url(
    *, board_id: str, start: int = 0, limit: int = 100
) -> tuple[str, dict[str, str]]:
    """URL и параметры выгрузки облигаций режима торгов (доска TQCB/TQOB)."""
    return (
        f"{MOEX_ISS_BASE_URL}/engines/stock/markets/bonds/boards/{board_id}/securities.json",
        {"iss.meta": "off", "start": str(max(0, start)), "limit": str(max(1, limit))},
    )


async def fetch_board_bonds(
    client: MarketHttpClient,
    *,
    board_ids: tuple[str, ...] = BOND_BOARD_IDS,
    page_size: int = 100,
) -> dict[str, MoexBoardBond]:
    """Забрать список облигаций с досок TQCB/TQOB (один раз на запуск).

    Ответ ISS на выгрузку доски не содержит ``emitent_inn`` — ИНН сопоставляется
    отдельным индексом (:func:`resolve_issuer_inn`), а доска нужна как проверка
    «бумага реально торгуется» и как источник названия/даты погашения.
    """
    bonds: dict[str, MoexBoardBond] = {}
    for board_id in board_ids:
        start = 0
        while start < BOARD_MAX_ROWS:
            url, params = board_securities_url(board_id=board_id, start=start, limit=page_size)
            payload = json.loads(await client.get_text(url, params=params))
            page = parse_board_securities(payload)
            if not page:
                break
            for bond in page:
                bonds.setdefault(bond.secid, bond)
            if len(page) < page_size:
                break
            start += len(page)
    logger.info("moex_board_loaded", bonds=len(bonds), boards=list(board_ids))
    return bonds


async def resolve_issuer_inn(
    client: MarketHttpClient,
    *,
    issuer_name: str,
    search_limit: int = 50,
) -> tuple[str, str] | None:
    """Сопоставить наименование эмитента ОИС с ИНН по индексу MOEX ISS.

    Поиск ISS возвращает ``emitent_inn`` и ``emitent_title``; кандидат берётся
    только если ИНН проходит контрольную сумму и наименования совпадают
    (`domain.names.company_names_match`). Несколько разных ИНН = неоднозначность,
    в этом случае связь не создаётся.

    :returns: ``(inn, emitent_title)`` или ``None``.
    """
    url, params = securities_search_url(issuer_query=issuer_name, limit=search_limit)
    payload = json.loads(await client.get_text(url, params=params))
    matches: list[tuple[str, str]] = []

    def _collect(document: Mapping[str, Any]) -> None:
        try:
            refs = parse_securities_search(document)
        except MoexParseError:
            logger.warning("moex_issuer_search_empty_payload", issuer_name=issuer_name)
            return
        for ref in refs:
            if not ref.emitent_inn or not ref.emitent_title:
                continue
            if not is_valid_inn(ref.emitent_inn):
                continue
            if not company_names_match(issuer_name, ref.emitent_title):
                continue
            pair = (ref.emitent_inn, ref.emitent_title)
            if pair not in matches:
                matches.append(pair)

    _collect(payload)
    normalized = normalize_company_name(issuer_name)
    if not matches and normalized and normalized != issuer_name.casefold():
        # Полное название с кавычками ISS иногда не находит: пробуем нормализованное.
        url, params = securities_search_url(issuer_query=normalized, limit=search_limit)
        _collect(json.loads(await client.get_text(url, params=params)))

    if not matches:
        logger.info("moex_issuer_inn_unresolved", issuer_name=issuer_name, candidates=0)
        return None
    if len(matches) == 1:
        return matches[0]

    # Несколько ИНН: берём только точное совпадение нормализованных наименований
    # (например, «Совкомбанк» → ПАО «Совкомбанк», а не «Совкомбанк Лизинг»).
    exact = [pair for pair in matches if normalize_company_name(pair[1]) == normalized]
    if len(exact) == 1:
        return exact[0]

    logger.info("moex_issuer_inn_unresolved", issuer_name=issuer_name, candidates=len(matches))
    return None


async def resolve_issuer_inns(
    session: AsyncSession,
    *,
    client: MarketHttpClient,
    request_pause_seconds: float = 0.15,
    limit: int = 0,
) -> int:
    """Связать выпуски ОИС без ИНН с эмитентами по индексу MOEX ISS.

    Живые каталоги ОИС не публикуют ИНН, но публикуют наименование эмитента.
    ИНН берётся из официального справочника Мосбиржи (поле ``emitent_inn``) и
    принимается только при совпадении наименований — фейковые ИНН не создаются.

    :param limit: сколько наименований максимум обработать (``0`` — все).
    :returns: количество эмитентов, которым удалось проставить ИНН.
    """
    names = [
        name.strip()
        for name in (
            await session.scalars(
                select(DfaIssue.issuer_name)
                .where(DfaIssue.issuer_inn.is_(None), DfaIssue.issuer_name.is_not(None))
                .distinct()
                .order_by(DfaIssue.issuer_name)
            )
        ).all()
        if name and name.strip()
    ]
    if limit > 0:
        names = names[:limit]

    cache: dict[str, tuple[str, str] | None] = {}
    linked = 0
    for name in names:
        if name in cache:
            found = cache[name]
        else:
            await asyncio.sleep(max(0.0, request_pause_seconds))
            try:
                found = await resolve_issuer_inn(client, issuer_name=name)
            except (MarketHttpError, MoexParseError) as exc:
                logger.warning(
                    "moex_issuer_inn_lookup_failed",
                    issuer_name=name,
                    error=type(exc).__name__,
                )
                found = None
            cache[name] = found
        if found is None:
            continue
        inn, title = found
        issuer = await session.scalar(select(Issuer).where(Issuer.inn == inn))
        cleaned_short = clean_issuer_name(name)[:256] or None
        if issuer is None:
            # Наименование из ОИС короче официального — храним его как short_name,
            # чтобы по нему можно было искать облигации на Мосбирже.
            session.add(
                Issuer(
                    inn=inn,
                    name=title[:512],
                    short_name=cleaned_short,
                    is_demo=False,
                )
            )
            await session.flush()
        elif issuer.short_name is None and cleaned_short:
            issuer.short_name = cleaned_short
            await session.flush()
        await session.execute(
            update(DfaIssue)
            .where(DfaIssue.issuer_name == name, DfaIssue.issuer_inn.is_(None))
            .values(issuer_inn=inn)
        )
        linked += 1

    await session.flush()
    logger.info("moex_issuer_inns_linked", issuers=linked, candidates=len(names))
    return linked


async def sync_ofz_curve(
    session: AsyncSession,
    *,
    client: MarketHttpClient,
    storage: FileStorage,
    curve_date: date | None = None,
) -> OfzSyncResult:
    """Загрузить актуальную кривую ОФЗ и идемпотентно сохранить её точки."""
    url, params = zcyc_url(curve_date=curve_date)
    body = await client.get_text(url, params=params)
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        msg = f"MOEX ISS вернул не-JSON в zcyc: {exc}"
        raise MoexParseError(msg) from exc
    points = parse_zcyc(payload)
    fetched_at = now_utc()
    curve_day = points[0].curve_date

    created_raw = await store_raw_document(
        session,
        storage,
        source=SOURCE_MOEX_ZCYC,
        external_id=f"zcyc:{curve_day.isoformat()}",
        content_type="application/json",
        payload=json_payload(source_url=url, document=payload),
        fetched_at=fetched_at,
    )

    statement = pg_insert(OfzYieldCurve).values(
        [
            {
                "curve_date": point.curve_date,
                "tenor_years": point.tenor_years,
                "ytm": point.ytm_percent,
                "fetched_at": fetched_at,
            }
            for point in points
        ]
    )
    statement = statement.on_conflict_do_update(
        index_elements=[OfzYieldCurve.curve_date, OfzYieldCurve.tenor_years],
        set_={"ytm": statement.excluded.ytm, "fetched_at": statement.excluded.fetched_at},
    )
    await session.execute(statement)

    logger.info(
        "moex_ofz_curve_synced",
        curve_date=str(curve_day),
        points=len(points),
        raw_created=created_raw,
    )
    return OfzSyncResult(
        curve_date=curve_day,
        points_saved=len(points),
        raw_document_created=created_raw,
    )


def issuer_search_queries(issuer: Issuer) -> tuple[str, ...]:
    """Поисковые строки для эмитента: MOEX ищет по тексту, а не по ИНН.

    ИНН в поиске ISS не индексируется, поэтому ищем по краткому и полному
    названию, а результат фильтруем по ``emitent_inn`` — это строгая проверка
    принадлежности бумаги эмитенту. Последний вариант — нормализованное
    название без кавычек и ОПФ: так находятся бумаги эмитентов с аббревиатурами
    («АО «ГТЛК»» → «гтлк»).
    """
    queries: list[str] = []
    for candidate in (issuer.short_name, issuer.name):
        text = (candidate or "").strip()
        if text and text not in queries:
            queries.append(text)
    if queries:
        normalized = normalize_company_name(queries[0])
        folded = queries[0].casefold()
        if normalized and normalized != folded and normalized not in queries:
            queries.append(normalized)
    return tuple(queries)


async def _search_issuer_bonds(
    session: AsyncSession,
    *,
    client: MarketHttpClient,
    storage: FileStorage,
    issuer: Issuer,
    limit: int,
) -> tuple[list[MoexSecurityRef], int]:
    """Найти облигации эмитента по ИНН (может потребоваться несколько запросов)."""
    found: dict[str, MoexSecurityRef] = {}
    raw_created = 0
    for query in issuer_search_queries(issuer):
        url, params = securities_search_url(issuer_query=query, limit=max(50, limit * 10))
        body = await client.get_text(url, params=params)
        try:
            payload = json.loads(body)
        except json.JSONDecodeError as exc:
            msg = f"MOEX ISS вернул не-JSON в поиске бумаг: {exc}"
            raise MoexParseError(msg) from exc
        raw_created += int(
            await store_raw_document(
                session,
                storage,
                source=SOURCE_MOEX_SECURITIES,
                external_id=f"securities:{issuer.inn}:{query}",
                content_type="application/json",
                payload=json_payload(source_url=url, document=payload),
                fetched_at=now_utc(),
            )
        )
        for ref in parse_securities_search(payload):
            if ref.emitent_inn != issuer.inn:
                continue
            found.setdefault(ref.secid, ref)
        if found:
            # Одного удачного запроса достаточно: остальные варианты названия —
            # только fallback, лишние HTTP-запросы к ISS не нужны.
            break
    return list(found.values()), raw_created


def _rank_candidates(refs: Sequence[MoexSecurityRef]) -> list[MoexSecurityRef]:
    """Сначала торгуемые бумаги, затем — по режиму торгов и тикеру."""
    board_priority = {"TQCB": 0, "TQOB": 1, "TQTC": 2}

    def key(ref: MoexSecurityRef) -> tuple[int, int, str]:
        return (
            0 if ref.is_traded else 1,
            board_priority.get(ref.primary_boardid or "", 5),
            ref.secid,
        )

    return sorted(refs, key=key)


async def _mark_stale_bonds(
    session: AsyncSession, *, issuer_inn: str, fresh_secids: set[str]
) -> int:
    """Пометить неторгуемыми бумаги эмитента, которых нет в свежей выгрузке.

    Так погашенные/снятые с торгов выпуски (и устаревшие демо-строки) перестают
    участвовать в подборе бенчмарка, но остаются в БД для истории.
    """
    statement = update(MoexBond).where(
        MoexBond.issuer_inn == issuer_inn, MoexBond.is_traded.is_(True)
    )
    if fresh_secids:
        statement = statement.where(MoexBond.secid.notin_(fresh_secids))
    result = await session.execute(statement.values(is_traded=False))
    return int(getattr(result, "rowcount", 0) or 0)


async def sync_moex_bonds(
    session: AsyncSession,
    *,
    client: MarketHttpClient,
    storage: FileStorage,
    as_of: date,
    bonds_per_issuer: int = 10,
    request_pause_seconds: float = 0.15,
) -> MoexSyncResult:
    """Синхронизировать облигации всех эмитентов из ``issuers``.

    Порядок работы (этап 2Б):

    1. один раз на запуск загружается выгрузка досок TQCB/TQOB — индекс
       «бумага реально торгуется»;
    2. для каждого эмитента выполняется поиск ISS по наименованию, но результат
       фильтруется строго по ``emitent_inn`` **и** по наличию бумаги в выгрузке
       доски (хрупкий текстовый поиск больше не является единственным фильтром);
    3. карточка режима торгов даёт YTM/оборот/сделки; погашенные бумаги и бумаги
       без валидной YTM пропускаются, исчезнувшие помечаются ``is_traded = false``.

    Повторный прогон обновляет те же строки по ``secid``.
    """
    issuers = list(await session.scalars(select(Issuer).order_by(Issuer.inn)))
    board_bonds = await fetch_board_bonds(client)
    key_rate_row = await session.scalar(
        select(CbrKeyRate)
        .where(CbrKeyRate.effective_date <= as_of)
        .order_by(CbrKeyRate.effective_date.desc())
        .limit(1)
    )
    key_rate_percent = key_rate_row.rate if key_rate_row is not None else None
    ytm_limit = ytm_upper_bound(key_rate_percent)
    raw_created = 0
    bonds_found = 0
    bonds_saved = 0
    bonds_skipped = 0
    bonds_stale_marked = 0
    limit = max(1, bonds_per_issuer)

    for issuer in issuers:
        refs, created = await _search_issuer_bonds(
            session, client=client, storage=storage, issuer=issuer, limit=limit
        )
        raw_created += created
        on_board = [ref for ref in refs if ref.secid in board_bonds]
        # Если эмитент не попал в выгрузку доски (бумаги вне TQCB/TQOB или
        # поиск ISS ничего не нашёл), работаем с тем, что вернул индекс ИНН.
        candidates = _rank_candidates(on_board or refs)[:limit]

        bonds_found += len(candidates)
        fresh_secids: set[str] = set()

        for ref in candidates:
            await asyncio.sleep(max(0.0, request_pause_seconds))
            url, params = bond_detail_url(secid=ref.secid)
            body = await client.get_text(url, params=params)
            try:
                payload = json.loads(body)
            except json.JSONDecodeError as exc:
                msg = f"MOEX ISS вернул не-JSON в карточке {ref.secid}: {exc}"
                raise MoexParseError(msg) from exc
            raw_created += int(
                await store_raw_document(
                    session,
                    storage,
                    source=SOURCE_MOEX_BOND,
                    external_id=f"bond:{ref.secid}",
                    content_type="application/json",
                    payload=json_payload(source_url=url, document=payload),
                    fetched_at=now_utc(),
                )
            )

            quote = parse_bond_detail(payload)
            if (
                quote is None
                or not ref.is_traded
                or not is_plausible_ytm(quote.ytm_percent, key_rate_percent=key_rate_percent)
                or quote.maturity_date is None
                or quote.maturity_date <= as_of
            ):
                bonds_skipped += 1
                logger.info(
                    "moex_bond_skipped",
                    secid=ref.secid,
                    issuer_inn=issuer.inn,
                    reason=(
                        "неторгуемая/погашена или YTM вне коридора правдоподобия "
                        f"(порог {ytm_limit}% при КС {key_rate_percent}%)"
                    ),
                    ytm=str(quote.ytm_percent) if quote else None,
                    maturity=str(quote.maturity_date) if quote else None,
                )
                continue

            statement = pg_insert(MoexBond).values(
                secid=quote.secid,
                issuer_inn=issuer.inn,
                short_name=quote.short_name or ref.short_name,
                ytm=quote.ytm_percent,
                maturity_date=quote.maturity_date,
                liquidity_tier=liquidity_tier(
                    turnover_rub=quote.turnover_rub, num_trades=quote.num_trades
                ),
                is_traded=True,
                turnover_rub=quote.turnover_rub,
                num_trades=quote.num_trades,
            )
            statement = statement.on_conflict_do_update(
                index_elements=[MoexBond.secid],
                set_={
                    "issuer_inn": statement.excluded.issuer_inn,
                    "short_name": statement.excluded.short_name,
                    "ytm": statement.excluded.ytm,
                    "maturity_date": statement.excluded.maturity_date,
                    "liquidity_tier": statement.excluded.liquidity_tier,
                    "is_traded": statement.excluded.is_traded,
                    "turnover_rub": statement.excluded.turnover_rub,
                    "num_trades": statement.excluded.num_trades,
                },
            )
            await session.execute(statement)
            bonds_saved += 1
            fresh_secids.add(ref.secid)

        bonds_stale_marked += await _mark_stale_bonds(
            session, issuer_inn=issuer.inn, fresh_secids=fresh_secids
        )

    logger.info(
        "moex_bonds_synced",
        issuers=len(issuers),
        board_bonds=len(board_bonds),
        key_rate=str(key_rate_percent),
        ytm_limit=str(ytm_limit),
        bonds_found=bonds_found,
        bonds_saved=bonds_saved,
        bonds_skipped=bonds_skipped,
        bonds_stale_marked=bonds_stale_marked,
        raw_created=raw_created,
    )
    return MoexSyncResult(
        issuers_processed=len(issuers),
        bonds_found=bonds_found,
        bonds_saved=bonds_saved,
        bonds_skipped=bonds_skipped,
        bonds_stale_marked=bonds_stale_marked,
        raw_documents_created=raw_created,
        board_bonds_total=len(board_bonds),
    )
