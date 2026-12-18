"""Конфигурация приложения (pydantic-settings).

Все настройки читаются из переменных окружения и/или файла `.env`
в корне репозитория. Единственная точка входа для конфигурации —
`get_settings()` (кэшируется), чтобы тесты могли переопределять значения.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, RedisDsn
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/src/core/config.py -> parents[2] == backend, parents[3] == корень репозитория
BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Типизированные настройки сервиса."""

    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Приложение ---
    environment: Literal["local", "ci", "staging", "production"] = "local"
    log_level: str = "INFO"
    api_prefix: str = "/api/v1"
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    # --- PostgreSQL (asyncpg) ---
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/dfa_analyzer"
    db_echo: bool = False
    db_pool_size: int = 5
    db_pool_timeout_seconds: int = 10

    # --- Redis ---
    redis_url: RedisDsn = RedisDsn("redis://localhost:6379/0")
    redis_health_timeout_seconds: float = 2.0

    # --- Хранилище сырых данных ---
    storage_backend: Literal["local", "s3"] = "local"
    storage_dir: Path = BACKEND_DIR.parent / "storage"

    # --- Внешние рыночные источники (ЦБ РФ DailyInfo, MOEX ISS) ---
    #: Таймаут одного HTTP-запроса коннекторов, секунды.
    market_http_timeout_seconds: float = 25.0
    #: Сколько раз повторять запрос при сетевой ошибке / 429 / 5xx.
    market_http_max_retries: int = 3
    #: Базовая пауза экспоненциального backoff между попытками, секунды.
    market_http_backoff_seconds: float = 0.7
    #: Явный User-Agent: официальные API просят идентифицировать клиента.
    market_http_user_agent: str = "DFA-Analyzer/0.1 (+https://example.local/dfa-analyzer)"
    #: Проверять TLS-сертификат. Отключать только осознанно (dev, самоподписанный прокси).
    market_http_verify_tls: bool = True
    #: Дополнительный CA-bundle (PEM). Нужен для iss.moex.com на чистом Windows:
    #: цепочка Мосбиржи выпущена УЦ Минцифры («Russian Trusted Root CA»).
    market_http_ca_bundle: Path | None = None
    #: Глубина истории ключевой ставки при синхронизации, дней.
    cbr_key_rate_history_days: int = 730
    #: Сколько облигаций эмитента максимум загружать из MOEX ISS.
    moex_bonds_per_issuer: int = 10
    #: Пауза между запросами к MOEX ISS (вежливость к бесплатному API), секунды.
    moex_request_pause_seconds: float = 0.15
    #: Вежливая пауза между запросами к публичным API ОИС (`sync-ois`), секунды.
    ois_request_pause_seconds: float = 0.2
    #: Сколько свежих выпусков забирать с площадки ОИС по умолчанию (0 — без лимита).
    ois_sync_limit: int = 15
    #: Вежливая пауза между запросами к ГИР БО ФНС (`sync-issuers`), секунды.
    girbo_request_pause_seconds: float = 0.5
    #: Вежливая пауза между запросами к реестрам рейтинговых агентств
    #: (`sync-ratings`), секунды: АКРА и Эксперт РА не любят частые запросы.
    ratings_request_pause_seconds: float = 1.0
    #: Дополнительный CA-bundle для источников рейтингов. `acra-ratings.ru`
    #: отдаёт неполную TLS-цепочку (без промежуточного сертификата GlobalSign),
    #: поэтому проверка TLS требует этого файла; `raexpert.ru` проходит и без него.
    ratings_http_ca_bundle: Path | None = Path(
        "backend/certs/globalsign_gcc_r46_ov_tls_ca_2025.pem"
    )

    #: Вежливая пауза между запросами к `e-disclosure.ru`
    #: (`scripts.audit_issuers --disclosure`), секунды.
    edisclosure_request_pause_seconds: float = 1.0

    # --- Мониторинг арбитражных исков и банкротств (Федресурс + Checko API v2) ---
    #: API-ключ Checko (бесплатный тир: до 100 запросов/сутки; пусто — только Федресурс).
    checko_api_key: str | None = None
    #: Суточный бюджет запросов Checko API (с запасом под бесплатный лимит 100/сутки).
    checko_daily_budget: int = 90
    #: Включить проверку банкротных сообщений и статуса через fedresurs.ru.
    fedresurs_enabled: bool = True
    #: Вежливая пауза между запросами к Федресурсу / Checko, секунды.
    litigation_request_pause_seconds: float = 0.5

    # --- Локальная LLM для аналитических отчётов (Ollama, этап 3В-3) ---
    #: Адрес локального Ollama API (`ollama serve`).
    ollama_base_url: str = "http://localhost:11434"
    #: Модель генерации отчётов. Пустая строка — автоопределение через
    #: `GET /api/tags` (первая chat-модель; embedding- и coder-модели
    #: пропускаются, если есть альтернатива).
    ollama_model: str = "qwen2.5:14b"
    #: Таймаут одного запроса к Ollama, секунды: 14B-модель на локальном CPU с
    #: `num_ctx=8192` и полным досье генерирует отчёт до ~210 с, поэтому запас
    #: увеличен до 420 с (этап 5.4).
    ollama_timeout_sec: float = 420.0
    #: Размер контекста модели, токенов. Полное досье эмитента (справка, выпуски,
    #: облигации MOEX, рейтинги, аудит и факты) заметно больше компактных фактов
    #: выпуска, поэтому контекст увеличен с 4096 до 8192.
    ollama_num_ctx: int = 8192

    # --- Краткая справка о компании из публичных источников (досье эмитента) ---
    #: Разрешить запрос публичной справки, если в PDF/карточках/аудите её нет.
    #: В окружении `ci` всегда отключено — тесты не ходят в сеть.
    company_profile_fetch_enabled: bool = True
    #: Таймаут запроса публичной справки, секунды (короткий: не задерживать анализ).
    company_profile_timeout_seconds: float = 8.0
    #: Сколько дней считать сохранённую публичную справку актуальной.
    company_profile_cache_days: int = 90

    # --- Радар скорых размещений ЦФА: публичные анонсы (этап 6.1) -------------
    #: Разрешить сбор анонсов из публичных источников (`sync-upcoming`,
    #: `POST /api/v1/upcoming/sync`). В окружении `ci` всегда отключено.
    upcoming_radar_enabled: bool = True
    #: Публичные Telegram-каналы (`https://t.me/s/<channel>`), из которых радар
    #: читает анонсы. Живая проверка 14.12.2026: публичное веб-превью отдают
    #: только профильные ленты ЦФА; каналы площадок (`atomyze`, `tokeon`,
    #: `cfahub`, `sber`, `vtb`, `spbexchange`) публичных постов не публикуют.
    upcoming_tg_channels: list[str] = Field(default_factory=lambda: ["cfa_rf"])
    #: RSS/Atom-ленты финансовых СМИ и регулятора (ЦБ РФ, Интерфакс). Ленты ОИС
    #: (`tokeon.ru/rss`, `cfahub.ru/rss`) отдают HTML SPA, а не RSS — их в списке нет.
    upcoming_rss_feeds: list[str] = Field(
        default_factory=lambda: [
            "https://www.cbr.ru/rss/RssNews",
            "https://www.cbr.ru/rss/eventrss",
            "https://www.interfax.ru/rss.asp",
        ]
    )
    #: Cbonds как web-источник открытых книг (`web:cbonds`): публичный JSON
    #: `cbonds.ru/api/get-cfa-assets/` (без `www` — там самоподписанный TLS).
    upcoming_cbonds_enabled: bool = True
    upcoming_cbonds_url: str = "https://cbonds.ru/api/get-cfa-assets/"
    #: Вежливая пауза между запросами к источникам радара, секунды.
    upcoming_request_pause_seconds: float = 0.5
    #: Сколько последних постов/новостей просматривать в одном источнике.
    upcoming_limit_posts: int = 40
    #: Публикации старше стольких дней в радар не попадают (кроме подтверждённых).
    upcoming_max_age_days: int = 45

    # --- Финансовые константы (используются в расчётах и подписях UI) ---
    ndfl_base_rate: Decimal = Decimal("0.13")
    ndfl_progressive_rate: Decimal = Decimal("0.15")
    ndfl_progressive_threshold_rub: Decimal = Decimal("5000000")
    # Ставка-ориентир ЦБ РФ для моделирования флоатеров (обновляется вручную).
    assumed_key_rate_percent: Decimal = Decimal("16.50")

    @property
    def is_local(self) -> bool:
        """Локальный режим разработки."""
        return self.environment == "local"

    @property
    def public_profile_enabled(self) -> bool:
        """Можно ли ходить в публичный источник за справкой о компании.

        В CI сеть запрещена: тесты должны быть быстрыми и детерминированными.
        """
        return self.company_profile_fetch_enabled and self.environment != "ci"

    @property
    def upcoming_radar_fetch_enabled(self) -> bool:
        """Можно ли собирать анонсы радара из сети (в CI — никогда)."""
        return self.upcoming_radar_enabled and self.environment != "ci"

    @property
    def upcoming_sources(self) -> list[tuple[str, str]]:
        """Список источников радара: ``[(source_kind, locator), …]``.

        Первый элемент — тип источника (``telegram`` / ``rss``), второй — канал
        или адрес ленты. Идентификатор строки в БД строится как ``tg:<канал>``
        или ``rss:<хост>``.
        """
        sources: list[tuple[str, str]] = [
            ("telegram", channel.strip().lstrip("@"))
            for channel in self.upcoming_tg_channels
            if channel.strip()
        ]
        sources.extend(("rss", feed.strip()) for feed in self.upcoming_rss_feeds if feed.strip())
        if self.upcoming_cbonds_enabled and self.upcoming_cbonds_url.strip():
            sources.append(("web", self.upcoming_cbonds_url.strip()))
        return sources

    @property
    def resolved_storage_dir(self) -> Path:
        """Абсолютный путь к локальному хранилищу."""
        directory = self.storage_dir
        if not directory.is_absolute():
            directory = (REPO_ROOT / directory).resolve()
        return directory

    @property
    def resolved_market_ca_bundle(self) -> Path | None:
        """Абсолютный путь к дополнительному CA-bundle (если задан и существует)."""
        bundle = self.market_http_ca_bundle
        if bundle is None:
            return None
        path = bundle if bundle.is_absolute() else (REPO_ROOT / bundle)
        return path if path.is_file() else None

    @property
    def resolved_ratings_ca_bundle(self) -> Path | None:
        """Абсолютный путь к CA-bundle источников рейтингов (если файл есть).

        Отдельная настройка, потому что требования разные: `iss.moex.com`
        нужен корневой сертификат Минцифры, а `acra-ratings.ru` — промежуточный
        сертификат GlobalSign (свой корень уже есть в `certifi`).
        """
        bundle = self.ratings_http_ca_bundle
        if bundle is None:
            return None
        path = bundle if bundle.is_absolute() else (REPO_ROOT / bundle)
        return path if path.is_file() else None

    @property
    def database_dsn(self) -> str:
        """DSN для alembic/asyncpg."""
        return self.database_url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Вернуть закэшированный экземпляр настроек."""
    return Settings()
