# Backend — правила и гейты качества (`backend/`)

Общие правила проекта, дорожная карта и git-дисциплина описаны в корневом [GEMINI.md](../GEMINI.md).

---

## 1. Архитектура и границы импортов (`backend/src/`)

```text
domain/     — чистая логика: математика, валидаторы, скоринг, Монте-Карло. НИКАКОГО I/O.
core/       — config, logging, time, FileStorage
db/         — SQLAlchemy 2.0 (async): модели, сессии; миграции в backend/alembic/
ingestion/  — коннекторы ОИС, ЦБ РФ, MOEX ISS, ГИР БО, ЕГРЮЛ, рейтинги, радар, агрегатор cfarf
extraction/ — детерминированный разбор PDF/DOCX («Решения о выпуске»), шаблоны ОИС, валидация
services/   — прикладные сценарии (БД + домен + подготовка данных)
api/        — FastAPI: роутеры, Pydantic v2 схемы, зависимости
scripts/    — CLI-инструменты синхронизации, аудита и экспорта OpenAPI
```

Разрешённые направления:
- `api → services → db → domain`; `api → core`; `services → domain`
- `ingestion → db, core, domain`; `extraction → db, core, domain`
- `db → domain` (только перечисления); `scripts → все пакеты`

**Запрещено:**
- импортировать в `domain/` любые I/O-библиотеки (`sqlalchemy`, `fastapi`, `httpx`, `redis`, `asyncpg`, `pymupdf`/`fitz`) и слои `api`/`db`/`services`/`ingestion`/`extraction`/`core.config`;
- импортировать `pymupdf` вне `extraction/reader.py` (использовать `import pymupdf`, не `import fitz`);
- импортировать `fastapi`/`api.*` в `db/`, `ingestion/`, `extraction/`, `services/`;
- выносить бизнес-расчёты в роутеры или ORM-модели;
- использовать `float` для денег/ставок/коэффициентов (только `Decimal`; `ROUND_HALF_UP` для денег до копеек, проценты до `0.0001` п.п., б.п. до целого);
- работать с файлами напрямую через `open()`/`Path.write_bytes()` вне `LocalFileStorage` и тестов;
- использовать `httpx2` или `starlette.testclient` (smoke-тесты API ходят через `httpx.ASGITransport`).

---

## 2. Гейты качества (обязательны перед завершением задачи)

Выполнять из директории `backend/`:

```powershell
uv run ruff check .
uv run ruff format --check .
uv run mypy src tests
uv run pytest -q --tb=short
uv run alembic check
```

Примечания:
- `mypy` работает в режиме `strict = true` с плагином `pydantic.mypy`; все новые публичные функции/классы должны иметь строгие аннотации типов и докстринги.
- `pytest` настроен с `filterwarnings = ["error"]`; интеграционные тесты используют отдельную БД `dfa_analyzer_test` и автоматически пропускаются без PostgreSQL.
- При добавлении/изменении моделей: создать миграцию (`uv run alembic revision --autogenerate -m "..."`), применить (`uv run alembic upgrade head`) и убедиться, что `uv run alembic check` сообщает `No new upgrade operations detected`.
- При изменении `src/api/schemas/` или роутеров: экспортировать контракт `uv run python -m scripts.export_openapi` (или запустить `./scripts/dev.ps1 gen-api` из корня).

---

## 3. Ключевые CLI-скрипты (`backend/`)

```powershell
uv run python -m scripts.sync_all                      # единый прогон 17 ОИС + обогащение
uv run python -m scripts.sync_cfarf --dry-run          # сверка с агрегатором цфа.рф
uv run python -m scripts.backfill_pdfs --ois gazprombank --limit 20
uv run python -m scripts.sync_ois --source <slug> --limit 15
uv run python -m scripts.extract_pdfs --limit 0        # детерминированный разбор PDF (офлайн)
uv run python -m scripts.data_gaps --top 15            # read-only аудит пробелов данных
uv run python -m scripts.link_issuers --moex           # добор привязок выпусков к эмитентам
uv run python -m scripts.sync_issuers --limit 0        # ЕГРЮЛ + БФО ГИР БО
uv run python -m scripts.sync_ratings --limit 0        # рейтинги АКРА и Эксперт РА
uv run python -m scripts.sync_market                   # ЦБ РФ + MOEX ISS + ОФЗ + метрики
uv run python -m scripts.sync_upcoming                 # радар скорых размещений (Telegram/RSS/Cbonds)
uv run python -m scripts.recompute                     # пересчёт метрик и риск-скоринга без сети
```

**LLM-скрипты (`scripts.issue_reports`, `scripts.audit_issuers`, `scripts.issuer_dossier --report`):** не запускать в массовом/фоновом режиме; вызов Ollama (`qwen2.5:14b`) допускается только точечно по явному запросу пользователя.

---

## 4. Критичные особенности Windows (backend)

- **`alembic.ini` — только ASCII** (кириллица ломает парсер Alembic на RU Windows/cp1251).
- **`tzdata`** обязательна в `pyproject.toml` для `ZoneInfo("Europe/Moscow")`.
- **TLS CA-бандлы** хранятся локально в `backend/certs/` (не коммитятся):
  - `MARKET_HTTP_CA_BUNDLE=backend/certs/russian_trusted_root_ca.pem` (MOEX ISS и ОИС);
  - `RATINGS_HTTP_CA_BUNDLE=backend/certs/globalsign_gcc_r46_ov_tls_ca_2025.pem` (неполная цепочка `acra-ratings.ru`).
  Проверку TLS не отключать.
- Не править `pyproject.toml` и `.py`-файлы с кириллицей через PowerShell `Set-Content` (BOM/cp1251).
