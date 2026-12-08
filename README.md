# DFA Analyzer — анализатор и риск-монитор рынка ЦФА РФ

Сквозной рабочий каркас (walking skeleton) коммерческого продукта для анализа
цифровых финансовых активов (ЦФА): эффективная доходность до и после НДФЛ,
премия за неликвидность к облигациям того же эмитента на Мосбирже, объяснимый
риск-профиль эмитента.

**Статус:** этап 1 — фундамент. Реальные скраперы ОИС и LLM-извлечение ещё не
подключены: работа идёт на реалистичных seed-данных (см. `docs/project-status.md`).

## Что внутри

| Слой | Технологии |
| --- | --- |
| Backend | Python 3.12, `uv`, FastAPI, SQLAlchemy 2.0 (async + asyncpg), Alembic, Pydantic v2, structlog |
| Домен | чистая логика без I/O: ИНН, графики платежей, XIRR, НДФЛ, спред, риск-скоринг |
| Инфраструктура | PostgreSQL 16, Redis 7 (Docker Compose, healthcheck) |
| Frontend | Next.js 16 (App Router), React 19, TypeScript `strict`, Tailwind CSS 4, TanStack Query, TanStack Table |
| Контракт | OpenAPI из Pydantic → `openapi-typescript` → типы TS (единый источник правды) |
| Качество | ruff, mypy `--strict`, pytest (66 тестов), eslint, `tsc --noEmit`, `next build` |

## Быстрый старт (3 команды)

```powershell
Copy-Item .env.example .env          # 1. конфигурация
./scripts/dev.ps1 infra              # 2. Postgres 16 + Redis 7 (+ Docker)
./scripts/dev.ps1 migrate; ./scripts/dev.ps1 seed   # 3. схема и демо-данные
```

Дальше — два терминала:

```powershell
./scripts/dev.ps1 backend     # API   -> http://127.0.0.1:8000/docs
./scripts/dev.ps1 frontend    # Web   -> http://localhost:3000
```

Первичная установка зависимостей (один раз):

```powershell
cd backend;  uv sync;  cd ..
cd frontend; npm install; cd ..
```

Проверка «всё ли живо»: `./scripts/dev.ps1 status`.

## Карта портов

| Сервис | Адрес | Примечание |
| --- | --- | --- |
| API (FastAPI) | http://127.0.0.1:8000 | `BACKEND_PORT` |
| Swagger UI | http://127.0.0.1:8000/docs | ReDoc: `/redoc`, схема: `/openapi.json` |
| Health: liveness | http://127.0.0.1:8000/health/live | процесс жив |
| Health: readiness | http://127.0.0.1:8000/health/ready | реально пингует Postgres + Redis (503 при сбое) |
| Frontend (Next.js) | http://localhost:3000 | `FRONTEND_PORT` |
| PostgreSQL 16 | `postgres:postgres@localhost:5432/dfa_analyzer` | `POSTGRES_PORT`, контейнер `dfa_postgres` |
| Redis 7 | `redis://localhost:6379/0` | `REDIS_PORT`, контейнер `dfa_redis` |

## Переменные окружения (`.env.example`)

Файл `.env` создаётся копированием `.env.example` и в git не попадает.

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `ENVIRONMENT` | `local` | `local` / `ci` / `staging` / `production`; влияет на формат логов |
| `LOG_LEVEL` | `INFO` | уровень structlog |
| `API_PREFIX` | `/api/v1` | префикс бизнес-эндпоинтов (менять не рекомендуется) |
| `CORS_ORIGINS` | `["http://localhost:3000"]` | JSON-массив origin'ов для браузера |
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `postgres` / `postgres` / `dfa_analyzer` | параметры кластера в compose |
| `POSTGRES_PORT` | `5432` | порт на хосте |
| `DATABASE_URL` | `postgresql+asyncpg://postgres:postgres@localhost:5432/dfa_analyzer` | DSN для приложения и Alembic |
| `DB_ECHO` | `false` | печатать SQL в лог |
| `REDIS_PORT` / `REDIS_URL` | `6379` / `redis://localhost:6379/0` | кэш и health-check |
| `STORAGE_BACKEND` | `local` | реализация `FileStorage` (`s3` — задел на прод) |
| `STORAGE_DIR` | `./storage` | папка локального хранилища (в `.gitignore`) |
| `BACKEND_HOST` / `BACKEND_PORT` | `127.0.0.1` / `8000` | адрес API |
| `NEXT_PUBLIC_API_BASE_URL` | `http://localhost:8000` | адрес API для браузера |
| `API_BASE_URL` | `http://localhost:8000` | адрес API для SSR (в Docker — внутренний) |
| `FRONTEND_PORT` | `3000` | порт Next.js |

## API

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | `/health/live` | liveness |
| GET | `/health/ready` | readiness: `SELECT 1` в Postgres + `PING` в Redis |
| GET | `/api/v1/issues` | скринер: фильтры (ОИС, тип купона, риск, доступность неквалам, поиск), сортировка, пагинация |
| GET | `/api/v1/issuers/{inn}` | карточка эмитента: финансы, факторы риска, выпуски ЦФА, облигации MOEX |
| GET | `/api/v1/meta/filters` | справочники для фильтров |

Особенности контракта:

- все денежные и процентные величины — **строки** (`"18.4200"`), чтобы клиенты не
  теряли точность в `number`;
- доходность считается как **XIRR** в `Decimal` (ACT/365, эффективная годовая);
- `spread_to_benchmark_bps` — премия «до налога» к YTM облигации эмитента
  с ближайшей датой погашения (YTM Мосбиржи публикуется до НДФЛ).

Пример:

```powershell
curl.exe "http://127.0.0.1:8000/api/v1/issues?coupon_type=floater&sort_by=yield_net&sort_order=desc"
```

## Структура репозитория

```
.
├── .clinerules/            правила для следующих сессий (архитектура, команды, MCP, DoD)
├── docs/                   архитектура, глоссарий, ADR, статус проекта
├── scripts/dev.ps1         все команды разработки
├── docker-compose.yml      PostgreSQL 16 + Redis 7
├── backend/
│   ├── alembic/            001-я миграция и окружение (async)
│   ├── src/domain/         ЧИСТАЯ логика: ИНН, графики, XIRR, НДФЛ, скоринг
│   ├── src/core/           config, logging, time (UTC/MSK), storage (FileStorage)
│   ├── src/db/             модели SQLAlchemy 2.0 и сессии
│   ├── src/services/       сценарии: запросы, метрики, презентация
│   ├── src/api/            FastAPI: роутеры, схемы, зависимости
│   ├── src/scripts/        seed.py, export_openapi.py
│   └── tests/unit/         юнит-тесты домена и smoke-тесты API
└── frontend/
    └── src/
        ├── app/            App Router: / и /issuers/[inn]
        ├── components/     таблица выпусков, фильтры, бейджи
        ├── lib/            api-клиент и форматирование
        └── api/generated/  типы из OpenAPI (НЕ редактировать вручную)
```

## Команды

```powershell
./scripts/dev.ps1 help         # полный список
./scripts/dev.ps1 check        # ruff + mypy + pytest + tsc --noEmit + eslint
./scripts/dev.ps1 check -WithBuild   # + next build
./scripts/dev.ps1 gen-api      # openapi.json -> TS-типы
./scripts/dev.ps1 status       # контейнеры, порты, количество строк в таблицах
./scripts/dev.ps1 reset        # пересоздать окружение с нуля
cd frontend; npm run ui:check  # UI smoke-проверка в headless Chrome (22 проверки)
```

## Документация

- [`docs/architecture.md`](docs/architecture.md) — карта модулей, поток данных, схема БД;
- [`docs/domain-glossary.md`](docs/domain-glossary.md) — термины ЦФА и имена полей в коде;
- [`docs/project-status.md`](docs/project-status.md) — что готово, что дальше;
- [`docs/adr/`](docs/adr) — архитектурные решения (модульный монолит, тонкий Next.js, Decimal);
- [`.clinerules/`](.clinerules) — обязательные правила для разработки.

## Ограничения текущего этапа

- данные демонстрационные (`backend/src/scripts/seed_data.py`), скраперов нет;
- сортировка по доходности/премии выполняется в памяти после расчёта домена
  (объём мал; материализация метрик — этап 3);
- `FileStorage` реализован только для локальной папки;
- флоатеры моделируются по допущению о ключевой ставке (`assumed_key_rate`).

Не является инвестиционной рекомендацией.
