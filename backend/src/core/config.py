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
    def resolved_storage_dir(self) -> Path:
        """Абсолютный путь к локальному хранилищу."""
        directory = self.storage_dir
        if not directory.is_absolute():
            directory = (REPO_ROOT / directory).resolve()
        return directory

    @property
    def database_dsn(self) -> str:
        """DSN для alembic/asyncpg."""
        return self.database_url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Вернуть закэшированный экземпляр настроек."""
    return Settings()
