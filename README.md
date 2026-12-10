# DFA Analyzer — анализатор и риск-монитор рынка ЦФА РФ

Коммерческий продукт для анализа цифровых финансовых активов (ЦФА): эффективная
доходность до и после НДФЛ, G-spread к кривой ОФЗ, премия за неликвидность к
облигациям того же эмитента на Мосбирже, объяснимый риск-профиль эмитента.

**Статус:** этап 2Г завершён — официальная бухгалтерская отчётность ФНС
(ГИР БО + ЕГРЮЛ), живой объяснимый риск-скоринг («светофор») на её данных,
детектор «долговой спирали» по выпускам ЦФА и UI «Рентген эмитента» с
коэффициентами, структурой долга и годами отчётности (см. `docs/project-status.md`,
ADR 0007). Дальше: LLM-экстрактор PDF, OCR сканов, планировщик и история метрик
(этап 3).

## Что внутри

| Слой | Технологии |
| --- | --- |
| Backend | Python 3.12, `uv`, FastAPI, SQLAlchemy 2.0 (async + asyncpg), Alembic, Pydantic v2, structlog, httpx |
| Домен | чистая логика без I/O: ИНН, графики платежей, XIRR, НДФЛ, кривая ОФЗ, бенчмарк, спред, риск-скоринг |
| Коннекторы | `ingestion/`: ЦБ РФ DailyInfo (SOAP), MOEX ISS (JSON), ОИС Токеон и ЦФА Хаб, ГИР БО и ЕГРЮЛ (ФНС), ретраи/backoff, контур Raw (sha256, PDF решений) |
| Инфраструктура | PostgreSQL 16, Redis 7 (Docker Compose, healthcheck) |
| Frontend | Next.js 16 (App Router), React 19, TypeScript `strict`, Tailwind CSS 4, TanStack Query, TanStack Table |
| Контракт | OpenAPI из Pydantic → `openapi-typescript` → типы TS (единый источник правды) |
| Качество | ruff, mypy `--strict`, pytest (unit + integration на PostgreSQL), eslint, `tsc --noEmit`, `next build`, `npm run ui:check` (Playwright) |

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

Живые данные (ЦБ РФ, MOEX ISS, каталоги ОИС и PDF решений, БФО ФНС) подтягиваются командами:

```powershell
./scripts/dev.ps1 sync-ois           # ОИС Токеон + ЦФА Хаб → PDF → ИНН → метрики
./scripts/dev.ps1 sync-market        # ЦБ РФ → MOEX ISS (бенчмарки) → пересчёт метрик
./scripts/dev.ps1 extract-pdfs       # разбор PDF «Решений о выпуске» (PyMuPDF, офлайн) → метрики
./scripts/dev.ps1 sync-issuers       # ИНН по ОГРН (ЕГРЮЛ) + годовая БФО (ГИР БО) → «светофор»
./scripts/dev.ps1 recompute          # только пересчёт метрик и рисков (без сети)
```

`sync-ois` по умолчанию берёт по **15 свежих выпусков** с площадки
(`-Limit 15`); `-Limit 0` — без ограничения. Повторный запуск идемпотентен:
дублей нет, уже скачанные PDF не перекачиваются.

`extract-pdfs` разбирает сохранённые PDF **локально и бесплатно** (PyMuPDF, без
LLM): извлекает номинал, ставку, даты, график, ИНН эмитента и юридические
оговорки (call/put-опционы, обеспечение, ответственность) с цитатой и номером
страницы. Флаги: `-Limit N` (`0` — все выпуски с документом) и `-Force`
(переразобрать и уже `complete`-выпуски).

`sync-issuers` — официальная отчётность ФНС: восстановление ИНН по ОГРН через
ЕГРЮЛ (`egrul.nalog.ru`, поиск ГИР БО не принимает ОГРН) и загрузка годовой БФО
из ГИР БО (`bo.nalog.gov.ru`) в `issuer_financials`. Суммы переводятся из тысяч
рублей в рубли строго в `Decimal`, нераскрытые строки баланса остаются `null`
(в UI — `—`), пауза между запросами — `GIRBO_REQUEST_PAUSE_SECONDS`. Флаг
`-Limit N` (по умолчанию 15, `0` — все эмитенты); в конце пересчитываются метрики
и «светофор» (`recompute_risks`). Банки и публичные эмитенты БФО в ГИР БО не
публикуют — для них отсутствие отчётности это информационное примечание, а не риск.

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
| `MARKET_HTTP_TIMEOUT_SECONDS` | `25` | таймаут запроса к ЦБ РФ / MOEX ISS |
| `MARKET_HTTP_MAX_RETRIES` | `3` | повторы при сетевой ошибке / 429 / 5xx |
| `MARKET_HTTP_BACKOFF_SECONDS` | `0.7` | базовая пауза экспоненциального backoff |
| `MARKET_HTTP_VERIFY_TLS` | `true` | проверка TLS (отключать только осознанно) |
| `MARKET_HTTP_CA_BUNDLE` | — | PEM с дополнительным корневым сертификатом (см. ниже) |
| `CBR_KEY_RATE_HISTORY_DAYS` | `730` | глубина истории ключевой ставки |
| `MOEX_BONDS_PER_ISSUER` | `10` | сколько облигаций эмитента загружать |
| `MOEX_REQUEST_PAUSE_SECONDS` | `0.15` | пауза между запросами к MOEX ISS |
| `OIS_REQUEST_PAUSE_SECONDS` | `0.2` | вежливая пауза между запросами к API ОИС |
| `OIS_SYNC_LIMIT` | `15` | сколько свежих выпусков брать с площадки (`0` — без лимита) |
| `GIRBO_REQUEST_PAUSE_SECONDS` | `0.5` | вежливая пауза между запросами к ГИР БО и ЕГРЮЛ |

### TLS для iss.moex.com (важно на Windows)

Цепочка сертификатов Мосбиржи выпущена УЦ Минцифры («Russian Trusted Root CA»),
которого нет ни в `certifi`, ни в стандартном хранилище Windows. Без него запрос
к `https://iss.moex.com` падает с `CERTIFICATE_VERIFY_FAILED`.

1. Получите официальный корневой сертификат (например, с `gu-st.ru`).
2. Положите PEM в `backend/certs/russian_trusted_root_ca.pem` (папка в `.gitignore`).
3. Укажите в `.env`: `MARKET_HTTP_CA_BUNDLE=backend/certs/russian_trusted_root_ca.pem`.

Сертификат **добавляется** к стандартному набору `certifi` — доверие к публичным
корням не отключается. ЦБ РФ (`www.cbr.ru`) работает со стандартным набором.

## API

| Метод | Путь | Назначение |
| --- | --- | --- |
| GET | `/health/live` | liveness |
| GET | `/health/ready` | readiness: `SELECT 1` в Postgres + `PING` в Redis |
| GET | `/api/v1/issues` | скринер: фильтры (`data_scope`, `extraction_status`, …), серверная сортировка (`sort_by`/`sort_dir`), `limit`/`offset`, `total` |
| GET | `/api/v1/issues/{issue_id}/document` | сохранённый PDF «Решение о выпуске» (`application/pdf`, `inline`), 404 без документа |
| GET | `/api/v1/issuers/{inn}` | «рентген» эмитента: `risk_level` + структурированные `risk_factors`, `financial_ratios`, `debt_spiral`, отчётность ГИР БО по годам (с `null` вместо нулей), выпуски ЦФА, облигации MOEX и бенчмарк |
| GET | `/api/v1/meta/filters` | справочники для фильтров |
| GET | `/api/v1/meta/market` | рыночная шапка: ключевая ставка ЦБ, кривая ОФЗ, статусы `sync_runs` (включая ОИС, PDF и ГИР БО), счётчики живых/демо/ждут PDF, `issuers_with_financials_count` |

Особенности контракта:

- все денежные и процентные величины — **строки** (`"18.4200"`), чтобы клиенты не
  теряли точность в `number`;
- доходность считается как **XIRR** в `Decimal` (ACT/365) и материализуется в
  `issue_metrics` (`gross_xirr`, `net_xirr_13`, `net_xirr_15`);
- `spread_to_benchmark_bps` — премия к YTM торгуемой облигации эмитента
  (ликвидность → близость срока); `spread_to_ofz_bps` — G-spread к кривой ОФЗ;
- сортировка с `NULLS LAST`: выпуски без бенчмарка/кривой не попадают в топ;
- `data_scope=live` отделяет живые выпуски ОИС от демо-данных seed, а
  `extraction_status=needs_extraction` — выпуски, параметры которых ждут разбора PDF
  (доходность у них `null`, `cashflows` пустые — числа не выдумываются).

Примеры:

```powershell
curl.exe "http://127.0.0.1:8000/api/v1/issues?data_scope=live&sort_by=spread_to_ofz_bps&sort_dir=desc&limit=10"
curl.exe "http://127.0.0.1:8000/api/v1/meta/market"
curl.exe -o decision.pdf "http://127.0.0.1:8000/api/v1/issues/16/document"
```

## Структура репозитория

```
.
├── .clinerules/            правила для следующих сессий (архитектура, команды, MCP, DoD)
├── docs/                   архитектура, глоссарий, ADR, статус проекта
├── scripts/dev.ps1         все команды разработки
├── docker-compose.yml      PostgreSQL 16 + Redis 7
├── backend/
│   ├── alembic/            миграции 0001 (схема), 0002 (рынок и метрики), 0003 (ОИС и PDF), 0004 (разбор PDF и оговорки), 0005 (ГИР БО и строки баланса)
│   ├── certs/              локальные корневые сертификаты (в .gitignore)
│   ├── src/domain/         ЧИСТАЯ логика: графики, XIRR, НДФЛ, кривая ОФЗ, бенчмарк, скоринг на БФО, коэффициенты, долговая спираль, ИНН, имена, валидатор условий PDF
│   ├── src/core/           config, logging, time (UTC/MSK), storage (FileStorage)
│   ├── src/ingestion/      коннекторы ЦБ РФ, MOEX ISS, ОИС (ois/), ГИР БО и ЕГРЮЛ, контур Raw, sync_runs
│   ├── src/extraction/     разбор PDF (PyMuPDF), правила ЦФА Хаб/Токеон, юр. оговорки, обогащение БД
│   ├── src/db/             модели SQLAlchemy 2.0 и сессии
│   ├── src/services/       сценарии: скринер (SQL), метрики, риски, карточка, документы, презентация
│   ├── src/api/            FastAPI: роутеры, схемы, зависимости
│   ├── src/scripts/        seed.py, sync_market.py, sync_ois.py, sync_issuers.py, extract_pdfs.py, recompute.py, export_openapi.py
│   └── tests/              unit (парсеры/домен) + integration (PostgreSQL) + fixtures
└── frontend/
    └── src/
        ├── app/            App Router: /, /issuers/[inn], /issues/[id]
        ├── components/     рыночная шапка, таблица выпусков, фильтры, бейджи, юр. оговорки, блоки «рентгена» эмитента
        ├── lib/            api-клиент и форматирование
        └── api/generated/  типы из OpenAPI (НЕ редактировать вручную)
```

## Команды

```powershell
./scripts/dev.ps1 help         # полный список
./scripts/dev.ps1 sync-ois     # ОИС (Токеон, ЦФА Хаб) → PDF → ИНН → метрики (-Limit 15)
./scripts/dev.ps1 sync-market  # ЦБ РФ → MOEX ISS (бенчмарки) → пересчёт метрик
./scripts/dev.ps1 sync-issuers # ИНН по ОГРН (ЕГРЮЛ) + БФО (ГИР БО) → метрики и риски (-Limit 15)
./scripts/dev.ps1 recompute    # пересчёт метрик и рисков без сети
./scripts/dev.ps1 check        # ruff + mypy + pytest + tsc --noEmit + eslint
./scripts/dev.ps1 check -WithBuild   # + next build
./scripts/dev.ps1 gen-api      # openapi.json -> TS-типы
./scripts/dev.ps1 status       # контейнеры, порты, количество строк в таблицах
./scripts/dev.ps1 reset        # пересоздать окружение с нуля
cd frontend; npm run ui:check  # UI smoke-проверка в headless Chrome (99 проверок)
```

## Документация

- [`docs/architecture.md`](docs/architecture.md) — карта модулей, поток данных, схема БД;
- [`docs/ois-connectors.md`](docs/ois-connectors.md) — разведка ОИС, эндпоинты, маппинг полей,
  статусы полноты данных;
- [`docs/domain-glossary.md`](docs/domain-glossary.md) — термины ЦФА и имена полей в коде;
- [`docs/project-status.md`](docs/project-status.md) — что готово, что дальше;
- [`docs/adr/`](docs/adr) — архитектурные решения (монолит, тонкий Next.js, Decimal,
  материализация метрик, живые коннекторы ОИС и PDF в Raw, БФО ГИР БО и риск-скоринг);
- [`.clinerules/`](.clinerules) — обязательные правила для разработки.

## Ограничения текущего этапа

- ЦФА Хаб не публикует параметры выпуска: такие выпуски сохраняются со статусом
  `needs_extraction` (доходность `null`) до разбора PDF; 11 живых выпусков пока без
  купонного календаря — их добивает LLM-экстрактор/OCR на следующем этапе;
- у части выпусков Токеона нет ИНН — он извлекается из PDF, а для выпусков ЦФА Хаб
  восстанавливается по ОГРН через ЕГРЮЛ (`sync-issuers`);
- БФО в ГИР БО публикуется не для всех: банки и публичные эмитенты сдают отчётность
  по форме Банка России — для них это информационное примечание, а не риск, а
  нераскрытые строки баланса показываются как `—` (никогда `0`);
- облигации MOEX сопоставляются по ИНН из поиска ISS (в выгрузке доски ИНН нет);
- синхронизация данных запускается вручную (`sync-market`, `sync-ois`,
  `extract-pdfs`, `sync-issuers`), планировщик — этап 3;
- `issue_metrics` хранит текущий срез, истории доходностей пока нет;
- `FileStorage` реализован только для локальной папки.

Не является инвестиционной рекомендацией.
