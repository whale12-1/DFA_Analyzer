# 02 — Команды разработки (Windows / PowerShell)

Все команды выполняются из корня репозитория. Требования: Windows 10/11,
PowerShell 5.1+, Docker Desktop, `uv` (`winget install astral-sh.uv`), Node.js 20+.

## Быстрый цикл

```powershell
Copy-Item .env.example .env        # один раз
./scripts/dev.ps1 infra            # Postgres 16 + Redis 7 (healthcheck)
./scripts/dev.ps1 migrate          # alembic upgrade head
./scripts/dev.ps1 seed             # идемпотентные демо-данные
./scripts/dev.ps1 backend          # API на http://127.0.0.1:8000
./scripts/dev.ps1 frontend         # Next.js на http://localhost:3000
```

`dev.ps1` поддерживает: `infra`, `migrate`, `seed`, `backend`, `frontend`,
`gen-api`, `check`, `test`, `lint`, `format`, `reset`, `status`, `help`.

## Первичная установка

```powershell
# 1. Python-зависимости (uv сам скачает Python 3.12 по backend/.python-version)
cd backend
uv sync

# 2. Инфраструктура
cd ..
./scripts/dev.ps1 infra

# 3. Схема БД и данные
./scripts/dev.ps1 migrate
./scripts/dev.ps1 seed

# 4. Frontend
cd frontend
npm install
cd ..
```

## Справочник команд (эквиваленты без dev.ps1)

| Задача | Команда |
| --- | --- |
| Поднять инфраструктуру | `docker compose up -d` |
| Статус/логи контейнеров | `docker compose ps` / `docker compose logs -f postgres` |
| Остановить (данные сохраняются) | `docker compose down` |
| Остановить и удалить данные | `docker compose down -v` |
| Миграции: применить | `cd backend; uv run alembic upgrade head` |
| Новая миграция (автогенерация) | `cd backend; uv run alembic revision --autogenerate -m "add x"` |
| Проверить дрейф моделей и БД | `cd backend; uv run alembic check` |
| Откатить последнюю миграцию | `cd backend; uv run alembic downgrade -1` |
| Полный откат | `cd backend; uv run alembic downgrade base` |
| Seed (идемпотентно) | `cd backend; uv run python -m scripts.seed` |
| API (dev, с reload) | `cd backend; uv run uvicorn api.main:app --reload --port 8000` |
| API (без reload) | `cd backend; uv run uvicorn api.main:app --port 8000` |
| Экспорт OpenAPI | `cd backend; uv run python -m scripts.export_openapi` |
| Генерация TS-типов | `cd frontend; npm run gen:api` |
| Тесты backend | `cd backend; uv run pytest` |
| Один тест | `cd backend; uv run pytest tests/unit/test_xirr.py -k discount` |
| Линтер | `cd backend; uv run ruff check .` |
| Форматтер | `cd backend; uv run ruff format .` |
| Типы backend | `cd backend; uv run mypy src tests` |
| Frontend dev | `cd frontend; npm run dev` |
| Типы frontend | `cd frontend; npm run typecheck` |
| Линт frontend | `cd frontend; npm run lint` |
| Сборка frontend | `cd frontend; npm run build` |
| UI smoke-проверка | `cd frontend; npm run ui:check` (нужны запущенные API и web) |
| Всё сразу | `./scripts/dev.ps1 check` |

## Пайплайн `gen-api` (OpenAPI → TypeScript)

```powershell
./scripts/dev.ps1 gen-api
```

Шаги внутри:

1. `uv run python -m scripts.export_openapi` → `backend/openapi.json`;
2. `npm run gen:api` (`openapi-typescript`) → `frontend/src/api/generated/openapi.d.ts`.

Папку `frontend/src/api/generated/` **нельзя** править руками — она перезаписывается.

## Важные особенности Windows

1. **`alembic.ini` — только ASCII.** Alembic читает конфиг с локальной кодировкой
   (cp1251 на RU Windows), кириллические комментарии ломают парсинг.
2. **`tzdata` обязательна** в зависимостях: у Windows нет системной базы IANA,
   без пакета `ZoneInfo("Europe/Moscow")` не работает.
3. **Кодировка консоли.** Логи/psql могут отображать кириллицу как «кракозябры»:
   `[Console]::OutputEncoding = [System.Text.Encoding]::UTF8`.
   На данные в БД это не влияет.
4. **BOM и PowerShell.** `Set-Content -Encoding utf8` в PowerShell 5.1 добавляет BOM —
   не правьте `pyproject.toml`/`.toml`-файлы через PowerShell, используйте редактор.
   Обратное правило для `scripts/dev.ps1`: **файл должен быть UTF-8 с BOM**, иначе
   PowerShell 5.1 прочитает его как cp1251 и русские сообщения превратятся в «кракозябры».
5. **Порты по умолчанию:** 8000 (API), 3000 (Web), 5432 (Postgres), 6379 (Redis).
   Заняты? Поменяйте в `.env` (`BACKEND_PORT`, `FRONTEND_PORT`, `POSTGRES_PORT`, `REDIS_PORT`).
6. **Postgres locale.** `POSTGRES_INITDB_ARGS` содержит `--locale=C.UTF-8`, иначе
   `lower()`/`ILIKE` не работают с кириллицей (поиск по эмитенту ломается).
   После изменения параметров нужен `docker compose down -v` (пересоздание кластера).

## Диагностика

```powershell
# API живо?
curl.exe http://127.0.0.1:8000/health/live
# Зависимости готовы?
curl.exe http://127.0.0.1:8000/health/ready
# Кто занял порт?
Get-NetTCPConnection -LocalPort 8000 -State Listen
# БД напрямую
docker exec -it dfa_postgres psql -U postgres -d dfa_analyzer
```
