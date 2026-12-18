# 02 — Команды разработки (Windows / PowerShell)

Все команды выполняются из корня репозитория. Требования: Windows 10/11,
PowerShell 5.1+, Docker Desktop, `uv` (`winget install astral-sh.uv`), Node.js 20+.

## Быстрый цикл

```powershell
Copy-Item .env.example .env        # один раз
./scripts/dev.ps1 infra            # Postgres 16 + Redis 7 (healthcheck)
./scripts/dev.ps1 migrate          # alembic upgrade head
./scripts/dev.ps1 seed             # идемпотентные демо-данные + fallback рынка
./scripts/dev.ps1 sync-ois         # ОИС (Токеон, ЦФА Хаб) → PDF → ИНН → метрики
./scripts/dev.ps1 sync-issuers     # ИНН по ОГРН + годовая БФО ФНС (ГИР БО)
./scripts/dev.ps1 sync-ratings     # кредитные рейтинги АКРА и Эксперт РА
./scripts/dev.ps1 sync-market      # ЦБ РФ → MOEX ISS → пересчёт метрик
./scripts/dev.ps1 extract-pdfs     # разбор PDF «Решений о выпуске» (PyMuPDF) → метрики
./scripts/dev.ps1 recompute        # метрики выпусков + риски эмитентов (без сети)
cd backend; uv run python -m scripts.sync_upcoming   # радар: анонсы из Telegram/RSS → БД
cd backend; uv run python -m scripts.sync_all        # единое обновление всей базы (17 ОИС + обогащение)
cd backend; uv run python -m scripts.sync_cfarf --dry-run      # сверка полноты с агрегатором цфа.рф
cd backend; uv run python -m scripts.backfill_pdfs --ois gazprombank --limit 20  # возобновляемая докачка PDF
cd backend; uv run python -m scripts.data_gaps                 # аудит пробелов данных (только чтение)
cd backend; uv run python -m scripts.link_issuers --moex       # добор привязок выпусков к эмитентам
./scripts/dev.ps1 backend          # API на http://127.0.0.1:8000
./scripts/dev.ps1 frontend         # Next.js на http://localhost:3000
```

`dev.ps1` поддерживает: `infra`, `migrate`, `seed`, `sync-market`, `sync-ois`,
`sync-issuers`, `sync-ratings`, `extract-pdfs`, `recompute`, `backend`, `frontend`,
`gen-api`, `check`, `test`, `lint`, `format`, `reset`, `status`, `help`.

`sync-issuers` — официальная бухотчётность ФНС: восстановление ИНН по ОГРН
(ГИР БО `bo.nalog.gov.ru` + ЕГРЮЛ `egrul.nalog.ru`) и загрузка годовой БФО в
`issuer_financials` (`-Limit N`, по умолчанию 15, `0` — все эмитенты; суммы
ГИР БО переводятся из тысяч рублей в рубли). Пауза между запросами —
`GIRBO_REQUEST_PAUSE_SECONDS` (по умолчанию 0.5 с). Эквивалент без PowerShell:
`cd backend; uv run python -m scripts.sync_issuers --limit 0`.

`sync-ratings` — актуальные кредитные рейтинги живых эмитентов (`is_demo=false`,
валидный ИНН) из официальных реестров **АКРА** и **Эксперт РА** в таблицу
`issuer_ratings` (идемпотентный upsert по `(issuer_inn, agency)`, сырые ответы —
в `raw_documents`). Принимает `-Limit N` (`0` — все эмитенты) и `-Source`
(`acra`, `raexpert`; по умолчанию оба). АКРА ищется **строго по ИНН** (её AJAX-поиск
принимает ИНН), Эксперт РА — по названию с обязательной сверкой ИНН в карточке
компании. Каждое агентство — отдельный шаг `sync_runs` (`ratings_acra`,
`ratings_raexpert`). Эквивалент без PowerShell:

```powershell
cd backend; uv run python -m scripts.sync_ratings --limit 0
cd backend; uv run python -m scripts.sync_ratings --source acra --limit 15
```

`--attempts N` (по умолчанию 2) — сколько раз пробовать шаг агентства, если
реестр ответил временной ошибкой (5xx, обрыв TLS, смена вёрстки страницы-входа):
каждая попытка пишется в `sync_runs` отдельной строкой (`failed`, затем
`success`), уже записанные рейтинги сохраняются.

`data-gaps` — аудит пробелов данных **только на чтение**: сколько живых
эмитентов без годовой БФО ГИР БО (с разбивкой по `issuer_kind`), без рейтингов,
сколько выпусков без ИНН (всего и `CFARF-*`), распределение
`issue_metrics.metrics_skip_reason` и таблица полноты по площадкам ОИС
(`--top N` — сколько наименований без ИНН показать):

```powershell
cd backend; uv run python -m scripts.data_gaps --top 15
```

`link-issuers` — добор привязок выпусков без ИНН: шаг 1 (офлайн)
`ingestion.issuer_linking.link_issues_by_name` связывает выпуск с уже известным
живым эмитентом, если полное или краткое наименование однозначно совпало
(новые эмитенты не создаются, при двух кандидатах ИНН не ставится); шаг 2
(`--moex`) сверяет оставшиеся наименования с официальным индексом MOEX ISS
(`--limit N` ограничивает число наименований в шаге 2):

```powershell
cd backend; uv run python -m scripts.link_issuers
cd backend; uv run python -m scripts.link_issuers --moex --limit 100
```

Внутри `sync-issuers` привязка по наименованию (шаг 1) выполняется
автоматически; `load_issuer_financials` обходит эмитентов **без** отчётности
первыми, поэтому `--limit N` добирает пробелы, а не перечитывает первые по ИНН.
Отсутствие данных не считается ошибкой сети: причина видна в отчёте как
`not_in_girbo`, `not_disclosed_by_kind` (банк / SPV не сдают БФО в ГИР БО),
`empty` или `source_error`.

`sync-ois` принимает `-Limit N` (по умолчанию 15, `0` — без лимита) и передаёт
его в Python CLI `python -m scripts.sync_ois --limit N`. Прогон идемпотентен:
повторный запуск не создаёт дублей и не перекачивает уже сохранённые PDF.

`sync-ois` принимает и `-Source` — слаги площадок через запятую
(`tokeon`, `cfahub`, `spbexchange`, `vtb`, `atomyze`, `uralsib`, `vtbcapital`,
`lighthouse`, `mrz`, `madrigal`, `sber`, `atoken`, `gazprombank`, `rostatus`,
`masterchain`, `efbank`, `sputnik`; по умолчанию все подключённые):

```powershell
./scripts/dev.ps1 sync-ois -Source spbexchange,vtb -Limit 15
cd backend; uv run python -m scripts.sync_ois --source spbexchange,vtb --limit 15
```

Это отдельный прогон новых площадок (СПБ Биржа — 154 решения в `.zip`, ВТБ — 16
архивов), чтобы не ловить rate-limit `403` от Токеона. PDF из архива
распаковывается в `ingestion/archive.py` и сохраняется в `./storage` как обычный
PDF (SHA-256 от распакованного файла); снимок HTML-страницы — один файл на
площадку в сутки.

`sync-ois` принимает и `--since YYYY-MM-DD` — управляемую отсечку по датам для
площадок, которые её поддерживают (`sber`, `atoken`; остальные коннекторы параметр
игнорируют). У Сбера `CREATED`/`OPEN` забираются целиком, а `RELEASED` (каталог
отсортирован по дате размещения DESC) перестаёт листаться на
`subscriptionStartDate < since`, и PDF погашенных до `since` выпусков не
скачивается. У А-Токена лента листается глубже (до 40 страниц), обход
останавливается на `telegram_post_date < since`, а ZIP старше `since` не
скачиваются (уже сохранённые в `FileStorage` переиспользуются):

```powershell
cd backend; uv run python -m scripts.sync_ois --source sber --since 2026-06-01 --limit 0
cd backend; uv run python -m scripts.sync_ois --source atoken --since 2026-06-01 --limit 0
```


`extract-pdfs` — **локальный детерминированный разбор PDF** (PyMuPDF, без сети и
LLM): принимает `-Limit N` (`0` по умолчанию — все выпуски с документом) и
`-Force` (переразобрать и `complete`-выпуски, полезно после правки правил).
Эквивалент без PowerShell:

```powershell
cd backend; uv run python -m scripts.extract_pdfs --limit 0
cd backend; uv run python -m scripts.extract_pdfs --limit 0 --force
```

`--source` (слаги через запятую: `tokeon`, `cfahub`, `spbexchange`, `vtb`,
`atomyze`, `uralsib`, `vtbcapital`, `lighthouse`, `mrz`, `madrigal`, `sber`,
`atoken`)
ограничивает прогон одной-двумя площадками — удобно при правке профиля
`extraction/templates/<площадка>.py`:

```powershell
cd backend; uv run python -m scripts.extract_pdfs --source spbexchange,vtb --limit 0
```

`atoken` — discovery ссылок из публичной HTML-ленты `https://t.me/s/cfa_rf`
(пагинация `?before=<min_post_id>`, по умолчанию до 8 страниц), скачивание
ZIP/PDF с `alfabank.servicecdn.ru`, распаковка PDF и фиксация подписей
`.sig`/`.sgn` в `raw_documents.raw_payload`. Повторный `sync-ois --source atoken`
не перекачивает ZIP (документы переиспользуются из `FileStorage`):

```powershell
cd backend; uv run python -m scripts.sync_ois --source atoken --limit 15
cd backend; uv run python -m scripts.extract_pdfs --source atoken --limit 0
```


## Радар скорых размещений ЦФА (этап 6.1)

Детерминированный сбор ранних анонсов (без LLM) из публичных источников:
Telegram-каналы через веб-превью `https://t.me/s/<channel>` и RSS/Atom-ленты.
Анонсы сохраняются в `placement_announcements`, матчатся с `issuers` и
`dfa_issues` (подтверждённый анонс помечается `confirmed_by_ois` и в ленте не
дублируется), результат отдаёт `GET /api/v1/upcoming`.

```powershell
cd backend; uv run python -m scripts.sync_upcoming                 # все источники
cd backend; uv run python -m scripts.sync_upcoming --source cfa_rf --limit-posts 20
cd backend; uv run python -m scripts.sync_upcoming --dry-run        # разбор без записи
```

Флаги: `--source` (слаги через запятую: `cfa_rf`, `tg:cfa_rf`,
`rss:cbr.ru/RssNews`), `--limit-posts N` (`0` — без лимита), `--dry-run`.
Настройки (`.env`): `UPCOMING_RADAR_ENABLED`, `UPCOMING_TG_CHANNELS`,
`UPCOMING_RSS_FEEDS`, `UPCOMING_REQUEST_PAUSE_SECONDS`, `UPCOMING_LIMIT_POSTS`,
`UPCOMING_MAX_AGE_DAYS`. Ручной рефреш из UI — `POST /api/v1/upcoming/sync`
(503 в окружении `ci`: сеть в тестах запрещена).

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
| Синхронизация ОИС (живые выпуски) | `cd backend; uv run python -m scripts.sync_ois --limit 15` |
| Синхронизация только новых площадок | `cd backend; uv run python -m scripts.sync_ois --source spbexchange,vtb --limit 15` |
| Синхронизация ОИС Атомайз (JSON-каталог + zip-решения) | `cd backend; uv run python -m scripts.sync_ois --source atomyze --limit 15` |
| Синхронизация ОИС А-Токен (лента `t.me/s/cfa_rf` + ZIP/PDF) | `cd backend; uv run python -m scripts.sync_ois --source atoken --limit 15` |
| Синхронизация рынка | `cd backend; uv run python -m scripts.sync_market` |
| Синхронизация эмитентов и БФО ФНС (ГИР БО) | `cd backend; uv run python -m scripts.sync_issuers --limit 0` |
| Синхронизация кредитных рейтингов (АКРА + Эксперт РА) | `cd backend; uv run python -m scripts.sync_ratings --limit 0` |
| Рейтинги только одного агентства | `cd backend; uv run python -m scripts.sync_ratings --source acra --limit 15` |
| Аудит пробелов данных (только чтение) | `cd backend; uv run python -m scripts.data_gaps --top 15` |
| Добор привязок выпусков к эмитентам (название + MOEX ISS) | `cd backend; uv run python -m scripts.link_issuers --moex` |
| Разбор PDF решений (офлайн) | `cd backend; uv run python -m scripts.extract_pdfs --limit 0` |
| Разбор PDF решений только по площадке | `cd backend; uv run python -m scripts.extract_pdfs --source spbexchange,vtb --limit 0` |
| Пересчёт метрик и рисков | `cd backend; uv run python -m scripts.recompute` |
| Радар: анонсы размещений (Telegram + RSS) | `cd backend; uv run python -m scripts.sync_upcoming` |
| Радар: только Telegram-канал ЦФА.РФ | `cd backend; uv run python -m scripts.sync_upcoming --source cfa_rf` |
| Аналитические отчёты по выпускам (Ollama / fallback) | `cd backend; uv run python -m scripts.issue_reports --limit 15` (флаги `--force`, `--no-llm`, `--all-statuses`; `--limit 0` — все) |
| Полное досье эмитента (+ ИИ-отчёт по выпуску) | `cd backend; uv run python -m scripts.issuer_dossier --inn 7710140679,7703104630` (флаги `--report`, `--force`, `--refresh-profile`, `--no-public`) |
| Разведка площадок ОИС (1–2 запроса на площадку, без записи в БД) | `cd backend; uv run python -m scripts.recon_ois` (флаги `--only slug1,slug2`, `--remaining` — 20 неподключённых ОИС реестра ЦБ, `--skip-pdf`, `--timeout 15`) |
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
| Тесты frontend (Vitest) | `cd frontend; npm test` |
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
7. **TLS Мосбиржи и ОИС.** `iss.moex.com` отдаёт цепочку УЦ Минцифры: без корневого
   сертификата запрос падает с `CERTIFICATE_VERIFY_FAILED`. Положите PEM в
   `backend/certs/russian_trusted_root_ca.pem` и задайте
   `MARKET_HTTP_CA_BUNDLE=backend/certs/russian_trusted_root_ca.pem`.
   Этот же bundle используется живыми коннекторами ОИС (`tokeon.ru`,
   `cfahub.ru`), проверку TLS **не отключайте**. `www.cbr.ru` работает со
   стандартным набором `certifi`.
   Отдельный случай — `acra-ratings.ru`: сайт отдаёт **неполную** TLS-цепочку
   (только листовой сертификат, без промежуточного GlobalSign), поэтому для
   `sync-ratings` нужен `RATINGS_HTTP_CA_BUNDLE`
   (`backend/certs/globalsign_gcc_r46_ov_tls_ca_2025.pem`, значение по умолчанию).
   Проверка TLS остаётся включённой; `raexpert.ru` проходит и без этого файла.
   Сертификат берётся из AIA-ссылки листового сертификата (DER → PEM):
   `http://secure.globalsign.com/cacert/gsgccr46ovtlsca2025.crt`. Каталог
   `backend/certs/` в `.gitignore` (сертификаты получаются локально); без файла
   шаг `ratings_acra` падает с TLS-ошибкой, а данные `ratings_raexpert`
   сохраняются — агентства изолированы.
8. **`httpx`, а не `httpx2`.** Коннекторы используют официальный `httpx` (async).
   `starlette.testclient` в установленной версии требует форк `httpx2` и кидает
   deprecation-warning, поэтому smoke-тесты API ходят через
   `httpx.ASGITransport`, а не через `TestClient`.
9. **Интеграционные тесты** (`tests/integration/`) создают БД `dfa_analyzer_test`
   (переопределяется `TEST_POSTGRES_DB`) и пропускаются, если PostgreSQL недоступен:
   `uv run pytest` остаётся зелёным и без Docker.

## Аналитические отчёты по выпускам (Ollama, этап 3В-3)

`GET /api/v1/issues/{issue_id}/report` **только читает кэш** `issue_reports`
(модель не вызывается): `status=missing` + `report=null`, если отчёта ещё нет;
`status=ready`, `cached=true` и `is_stale` (сохранённый отчёт построен по другим
фактам) — если есть последний `ollama`-отчёт; `input_hash` — актуальный хэш
фактов. `POST /api/v1/issues/{issue_id}/report/generate` (query `force`,
`use_llm`) запускает генерацию: актуальный отчёт отдаётся из кэша без модели,
`force=true` перегенерирует и перезаписывает строку (upsert), `use_llm=false` —
сразу детерминированный отчёт. Генерация — локальная LLM Ollama
(`POST /api/chat`, `format=json`), вход — канонический JSON фактов (выпуск,
рейтинг, БФО ГИР БО, оговорки PDF, симуляция Монте-Карло). **В `issue_reports`
пишутся только успешные ответы Ollama**; при недоступной модели, таймауте,
невалидном JSON или `use_llm=false` возвращается детерминированный отчёт
(`source=fallback` + `fallback_reason`), который не кэшируется.

Настройки (`.env`):

```powershell
OLLAMA_BASE_URL=http://localhost:11434
# Пустая строка — автоопределение через GET /api/tags (embedding/coder пропускаются)
# Этап 5.1: 14B-модель для качества русского языка (ollama pull qwen2.5:14b).
OLLAMA_MODEL=qwen2.5:14b
# Таймаут с запасом: 14B на локальном CPU с num_ctx=8192 генерирует отчёт до ~210 с.
OLLAMA_TIMEOUT_SEC=420.0
```

Пакетная генерация (идемпотентно, повторный прогон читает кэш):

```powershell
cd backend; uv run python -m scripts.issue_reports --limit 15
cd backend; uv run python -m scripts.issue_reports --limit 0 --no-llm   # офлайн
cd backend; uv run python -m scripts.issue_reports --limit 15 --force   # перегенерировать
```

## Досье эмитента и ИИ-анализ на полном досье (этап 5.4)

`GET /api/v1/issuers/{inn}/dossier` собирает краткую справку/историю компании
(из `raw_documents.source=issuer_report`; если её нет — Wikipedia REST API через
`MarketHttpClient`), выпуски ЦФА с условиями PDF, финансы и коэффициенты,
ИИ-аудит отчётности, рейтинги, облигации MOEX со спредом к ОФЗ и наблюдаемые
факты детектора (`serial_borrowing`, `refinancing_back_to_back`,
`funding_cost_growth`, `dfa_volume_high`, `moex_*`) с параметрами. Справка
кэшируется в `issuer_profiles` по `(issuer_inn, source)`; неудачные попытки
(`missing`/`unavailable`) тоже кэшируются, чтобы не «долбить» сеть.

Промпт отчёта по выпуску поднят до **v4** и получает всё досье
(`company_profile`, `ratings_all`, `financial_years`, `issues_overview`,
`moex_bonds`, `dossier_facts`, `audit`, `dossier_notes`). Формальные совпадения
дат и частота выпусков не считаются высоким риском для крупного/рейтингованного
эмитента; старые v3-отчёты помечаются `is_stale`.

Настройки (`.env`):

```powershell
OLLAMA_NUM_CTX=8192
COMPANY_PROFILE_FETCH_ENABLED=true
COMPANY_PROFILE_TIMEOUT_SECONDS=8.0
COMPANY_PROFILE_CACHE_DAYS=90
```

```powershell
cd backend; uv run python -m scripts.issuer_dossier --inn 7710140679,7703104630
cd backend; uv run python -m scripts.issuer_dossier --inn 7703104630 --report
cd backend; uv run python -m scripts.issuer_dossier --inn 7703104630 --report --force
cd backend; uv run python -m scripts.issuer_dossier --inn 7703104630 --no-public
```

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


## Единый `sync_all`, агрегатор `цфа.рф` и докачка PDF (этап 7.3)

`sync_all` — полное обновление базы одной командой: 17 ОИС (включая
`masterchain`, `efbank`, `sputnik`) → радар `/upcoming` (Telegram + RSS +
Cbonds) → разбор неразобранных PDF → ГИР БО ФНС → рейтинги АКРА/Эксперт РА →
рынок (ЦБ РФ, MOEX, ОФЗ, G-spread) → пересчёт метрик и скоринга рисков. Ошибка
на одном источнике (например 503 у РО «СТАТУС») не роняет остальные этапы, в
конце печатается сводная таблица по этапам и приросту записей. Для Газпромбанка
действует защитный лимит `--gpb-limit` (по умолчанию 10 `.7z`); `--full-gpb`
снимает его и скачивает весь каталог (~1007 архивов, ~4.5 ГБ) — только осознанно:

```powershell
cd backend; uv run python -m scripts.sync_all
cd backend; uv run python -m scripts.sync_all --ois-limit 15 --gpb-limit 10
cd backend; uv run python -m scripts.sync_all --full-gpb
cd backend; uv run python -m scripts.sync_all --skip ois,upcoming   # только обогащение
```

`sync_cfarf` — сверка нашей `dfa_issues` с открытым агрегатором `цфа.рф`
(`/api/baza.php`, 2411 записей по 15 площадкам; нужен проектный User-Agent,
иначе 403). `--dry-run` печатает таблицу полноты по каждой ОИС (записей в
`цфа.рф`, у нас, сверено, пробелы); `--backfill` добавляет отсутствующие
выпуски как `CFARF-<порядковый номер>` и скачивает до `--limit-pdfs` PDF
решений, не перезаписывая записи официальных коннекторов:

```powershell
cd backend; uv run python -m scripts.sync_cfarf --dry-run
cd backend; uv run python -m scripts.sync_cfarf --backfill --limit-pdfs 30
```

`backfill_pdfs` — возобновляемая докачка и разбор PDF выпусков (по умолчанию
Газпромбанк): каталог берётся одним запросом, `.7z` распаковывается в памяти и
на диск не сохраняется; уже скачанные и разобранные выпуски пропускаются
(`--all-pdfs` — обработать все), прогресс коммитится после каждого выпуска
(`Ctrl+C` не теряет данные), ошибка на одном архиве логируется и не
останавливает прогон, печатается `[i/N] <external_id> -> complete/partial/failed
(<sec>s)`. `--since/--until` ограничивают выборку датой публикации каталога:

```powershell
cd backend; uv run python -m scripts.backfill_pdfs --ois gazprombank --limit 30
cd backend; uv run python -m scripts.backfill_pdfs --ois gazprombank --limit 0 --all-pdfs
cd backend; uv run python -m scripts.backfill_pdfs --ois gazprombank --since 2026-07-01 --until 2026-07-31 --limit 5
```
