"""Фикстуры интеграционных тестов: отдельная БД PostgreSQL.

Тесты работают с **отдельной** базой (`dfa_analyzer_test` по умолчанию), чтобы не
трогать dev-данные. Если PostgreSQL недоступен (нет контейнера), тесты
пропускаются — юнит-тесты при этом остаются полностью оффлайн.
"""

from __future__ import annotations

import os
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

import db.models  # noqa: F401  — регистрирует все таблицы в Base.metadata
from core.config import Settings
from core.time import now_utc
from db.base import Base
from db.models import (
    CashFlowRecord,
    CbrKeyRate,
    DfaIssue,
    IssueMetrics,
    Issuer,
    IssuerFinancial,
    IssuerRating,
    MoexBond,
    OfzYieldCurve,
)
from domain.types import (
    CouponType,
    ExtractionStatus,
    FlowType,
    LiquidityTier,
    RiskLevel,
    ValidationStatus,
)

TEST_DB_NAME = os.getenv("TEST_POSTGRES_DB", "dfa_analyzer_test")
SAFE_DB_NAME = re.compile(r"^[a-z0-9_]+$")


def _database_url(database: str) -> URL:
    settings = Settings(environment="ci")
    return make_url(settings.database_url).set(database=database)


async def _prepare_database() -> None:
    """Создать тестовую базу, если её ещё нет (идемпотентно)."""
    if not SAFE_DB_NAME.match(TEST_DB_NAME):
        msg = f"Недопустимое имя тестовой БД: {TEST_DB_NAME!r}"
        raise RuntimeError(msg)
    admin = create_async_engine(
        _database_url("postgres").render_as_string(hide_password=False),
        isolation_level="AUTOCOMMIT",
    )
    try:
        async with admin.connect() as connection:
            exists = await connection.scalar(
                text("select 1 from pg_database where datname = :name"), {"name": TEST_DB_NAME}
            )
            if not exists:
                await connection.execute(text(f'create database "{TEST_DB_NAME}"'))
    finally:
        await admin.dispose()


@pytest.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    """Движок на тестовой БД с пустой схемой."""
    try:
        await _prepare_database()
        engine = create_async_engine(
            _database_url(TEST_DB_NAME).render_as_string(hide_password=False)
        )
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.run_sync(Base.metadata.create_all)
    except Exception as exc:
        pytest.skip(f"PostgreSQL недоступен: {type(exc).__name__}: {exc}")

    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Сессия теста (изменения откатываются по завершении)."""
    factory = async_sessionmaker(db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        yield session
        await session.rollback()


@pytest.fixture
def session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """Фабрика сессий — для проверки отдельных транзакций шагов синхронизации."""
    return async_sessionmaker(db_engine, expire_on_commit=False, autoflush=False)


@dataclass
class DbFactory:
    """Минимальные фабрики сущностей для интеграционных тестов."""

    _counter: list[int] = field(default_factory=lambda: [0])

    def next_index(self) -> int:
        """Уникальный числовой суффикс для secid/external_id."""
        self._counter[0] += 1
        return self._counter[0]

    async def issuer(
        self,
        session: AsyncSession,
        *,
        inn: str = "8401005730",
        name: str = "ПАО «ГМК «Норильский никель»",
        short_name: str = "Норникель",
        credit_rating: str | None = "ruAA+",
        risk_level: RiskLevel = RiskLevel.LOW,
    ) -> Issuer:
        """Создать эмитента."""
        issuer = Issuer(
            inn=inn,
            name=name,
            short_name=short_name,
            ogrn="1028400000298",
            credit_rating=credit_rating,
            risk_level=risk_level,
            risk_reasons=[],
        )
        session.add(issuer)
        await session.flush()
        return issuer

    async def financial(
        self,
        session: AsyncSession,
        issuer: Issuer,
        *,
        year: int = 2025,
        revenue: Decimal | None = Decimal("1000000000.00"),
        net_profit: Decimal | None = Decimal("100000000.00"),
        total_debt: Decimal | None = Decimal("300000000.00"),
        short_term_debt: Decimal | None = None,
        long_term_debt: Decimal | None = None,
        equity: Decimal | None = Decimal("500000000.00"),
        cash: Decimal | None = None,
        current_assets: Decimal | None = None,
        total_assets: Decimal | None = None,
        interest_expense: Decimal | None = None,
        profit_before_tax: Decimal | None = None,
        receivables: Decimal | None = None,
        source: str | None = "girbo",
    ) -> IssuerFinancial:
        """Создать строку отчётности ГИР БО (``None`` — строка не раскрыта)."""
        row = IssuerFinancial(
            issuer_inn=issuer.inn,
            year=year,
            revenue=revenue,
            net_profit=net_profit,
            total_debt=total_debt,
            short_term_debt=short_term_debt,
            long_term_debt=long_term_debt,
            equity=equity,
            cash=cash,
            current_assets=current_assets,
            total_assets=total_assets,
            interest_expense=interest_expense,
            profit_before_tax=profit_before_tax,
            receivables=receivables,
            source=source,
            fetched_at=now_utc(),
        )
        session.add(row)
        await session.flush()
        return row

    async def issue(
        self,
        session: AsyncSession,
        issuer: Issuer,
        *,
        external_id: str | None = None,
        coupon_type: CouponType = CouponType.FIXED,
        coupon_rate: Decimal | None = Decimal("17.200000"),
        floater_spread: Decimal | None = None,
        placement_price_percent: Decimal = Decimal("100"),
        placement_date: date = date(2026, 1, 20),
        maturity_date: date = date(2027, 1, 20),
        cashflows: tuple[tuple[date, Decimal, FlowType], ...] = (),
        issuer_name: str | None = None,
        is_demo: bool = True,
        status: str | None = None,
        assumed_key_rate: Decimal | None = None,
        extraction_status: ExtractionStatus = ExtractionStatus.COMPLETE,
    ) -> DfaIssue:
        """Создать выпуск ЦФА (при необходимости — с графиком выплат)."""
        issue = DfaIssue(
            ois_name="Атомайз",
            external_id=external_id or f"TEST-{self.next_index():03d}",
            issuer_inn=issuer.inn,
            issuer_name=issuer_name or issuer.short_name or issuer.name,
            title="Тестовый выпуск ЦФА",
            coupon_type=coupon_type,
            nominal=Decimal("1000"),
            issue_volume=Decimal("300000000"),
            placement_price_percent=placement_price_percent,
            coupon_rate=coupon_rate,
            floater_spread=floater_spread,
            assumed_key_rate=assumed_key_rate,
            placement_date=placement_date,
            maturity_date=maturity_date,
            is_qualified_only=False,
            has_call_option=False,
            validation_status=ValidationStatus.VALIDATED,
            extraction_status=extraction_status,
            status=status,
            is_demo=is_demo,
        )
        session.add(issue)
        await session.flush()
        for payment_date, amount, flow_type in cashflows:
            session.add(
                CashFlowRecord(
                    issue_id=issue.id,
                    payment_date=payment_date,
                    amount=amount,
                    flow_type=flow_type,
                )
            )
        await session.flush()
        return issue

    async def rating(
        self,
        session: AsyncSession,
        issuer: Issuer,
        *,
        agency: str = "acra",
        rating: str = "AAA(RU)",
        outlook: str | None = "Стабильный",
        rating_date: date | None = date(2026, 6, 1),
        is_withdrawn: bool = False,
        source_url: str | None = "https://www.acra-ratings.ru/ratings/test",
    ) -> IssuerRating:
        """Создать кредитный рейтинг эмитента (реестр АКРА или Эксперт РА)."""
        row = IssuerRating(
            issuer_inn=issuer.inn,
            agency=agency,
            rating=rating,
            outlook=outlook,
            rating_date=rating_date,
            is_withdrawn=is_withdrawn,
            source_url=source_url,
            fetched_at=now_utc(),
        )
        session.add(row)
        await session.flush()
        return row

    async def bond(
        self,
        session: AsyncSession,
        issuer: Issuer,
        *,
        secid: str | None = None,
        ytm: Decimal = Decimal("16.100000"),
        maturity_date: date = date(2028, 6, 15),
        liquidity_tier: LiquidityTier = LiquidityTier.HIGH,
        is_traded: bool = True,
        num_trades: int | None = 312,
        turnover_rub: Decimal | None = Decimal("48200000.00"),
    ) -> MoexBond:
        """Создать облигацию Мосбиржи."""
        bond = MoexBond(
            secid=secid or f"TESTBOND{self.next_index():02d}",
            issuer_inn=issuer.inn,
            short_name="Тестовая облигация",
            ytm=ytm,
            maturity_date=maturity_date,
            liquidity_tier=liquidity_tier,
            is_traded=is_traded,
            turnover_rub=turnover_rub,
            num_trades=num_trades,
        )
        session.add(bond)
        await session.flush()
        return bond

    async def key_rate(
        self,
        session: AsyncSession,
        *,
        effective_date: date = date(2026, 7, 27),
        rate: Decimal = Decimal("14.000000"),
    ) -> CbrKeyRate:
        """Создать строку ключевой ставки ЦБ."""
        row = CbrKeyRate(effective_date=effective_date, rate=rate, fetched_at=now_utc())
        session.add(row)
        await session.flush()
        return row

    async def ofz_curve(
        self,
        session: AsyncSession,
        *,
        curve_date: date = date(2026, 12, 9),
        points: tuple[tuple[str, str], ...] = (
            ("0.25", "14.7825"),
            ("1.00", "14.6974"),
            ("3.00", "15.8927"),
            ("10.00", "17.3533"),
        ),
    ) -> tuple[OfzYieldCurve, ...]:
        """Создать точки кривой ОФЗ."""
        rows = tuple(
            OfzYieldCurve(
                curve_date=curve_date,
                tenor_years=Decimal(tenor),
                ytm=Decimal(value),
                fetched_at=now_utc(),
            )
            for tenor, value in points
        )
        session.add_all(rows)
        await session.flush()
        return rows

    async def metrics(
        self,
        session: AsyncSession,
        issue: DfaIssue,
        *,
        gross_xirr: Decimal | None = None,
        net_xirr_13: Decimal | None = None,
        spread_to_ofz_bps: Decimal | None = None,
        spread_to_moex_bps: Decimal | None = None,
        computed_at: datetime | None = None,
    ) -> IssueMetrics:
        """Создать материализованные метрики выпуска (для тестов сортировки)."""
        row = IssueMetrics(
            issue_id=issue.id,
            cbr_key_rate_used=None,
            gross_xirr=gross_xirr,
            net_xirr_13=net_xirr_13,
            net_xirr_15=None,
            days_to_maturity=365,
            moex_benchmark_secid=None,
            moex_benchmark_ytm=None,
            spread_to_moex_bps=spread_to_moex_bps,
            ofz_benchmark_ytm=None,
            spread_to_ofz_bps=spread_to_ofz_bps,
            computed_at=computed_at or now_utc(),
        )
        session.add(row)
        await session.flush()
        return row


@pytest.fixture
def factory() -> DbFactory:
    """Фабрика тестовых сущностей."""
    return DbFactory()
