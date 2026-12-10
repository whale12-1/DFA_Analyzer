# Архитектура DFA Analyzer

Документ описывает модульный монолит после этапа 2В: что где живёт, как данные
идут от источника до экрана и какие границы нельзя нарушать.
Правила в жёсткой форме — в [`.clinerules/01-architecture.md`](../.clinerules/01-architecture.md).

## 1. Принципы

1. **Модульный монолит.** Один деплой, но жёсткие внутренние границы модулей
   (см. ADR [0001](adr/0001-modular-monolith-python.md)). Выделение сервисов —
   только когда появится реальная потребность в масштабировании.
2. **API-First.** Контракт (OpenAPI из Pydantic-схем) — единственный источник
   правды для Web и будущего Flutter/Dart-клиента. Клиенты генерируют типы,
   а не договариваются «на словах».
3. **Домен без инфраструктуры.** Вся математика (XIRR, НДФЛ, спред, скоринг)
   живёт в `domain` и покрыта юнит-тестами. Её можно запустить без БД и HTTP.
4. **Decimal везде, где деньги** (ADR [0003](adr/0003-decimal-financial-math.md)).
5. **Тонкий frontend** (ADR [0002](adr/0002-nextjs-thin-frontend.md)):
   Next.js — presentation/SSR-слой, который не считает финансы и не ходит в БД.
6. **Raw отделён от аналитики.** Сырые ответы источников хранятся как есть,
   нормализация — отдельный шаг, который можно перезапустить.

## 2. Карта модулей

```
backend/src/
├── domain/                  ← ЧИСТАЯ ЛОГИКА (без БД, HTTP, файлов)
│   ├── types.py             CouponType, FlowType, RiskLevel, ValidationStatus, PremiumClass,
│   │                        SyncStatus, MarketSource
│   ├── money.py             Decimal-примитивы: ensure_decimal (запрет float), квантование
│   ├── inn.py               валидация контрольной суммы ИНН (10/12 цифр)
│   ├── names.py             сравнение наименований юрлиц (раскрытие сокращений)
│   ├── calendar.py          производственный календарь РФ, переносы на рабочий день
│   ├── cashflow.py          MoneyFlow / CashFlow / InvestmentPosition
│   ├── schedule.py          графики выплат (фикс/флоатер/дисконт), пересчёт купонов флоатера
│   ├── xirr.py              XIRR в Decimal: NPV, discount_factor, бисекция
│   ├── tax.py               НДФЛ 13%/15% (прогрессия и плоские сценарии), база по типам выплат
│   ├── returns.py           доходность до/после налога, спред в б.п., класс премии
│   ├── ofz.py               кривая ОФЗ (G-curve): интерполяция, clamping, G-spread
│   ├── benchmark.py         выбор облигации-бенчмарка MOEX (ликвидность → срок)
│   └── scoring.py           объяснимый риск-скоринг (правила + причины)
│
├── core/                    ← инфраструктура
│   ├── config.py            pydantic-settings, единая точка настроек
│   ├── logging.py           structlog (console локально, JSON в остальных средах)
│   ├── time.py              UTC в БД, Europe/Moscow в бизнес-расчётах
│   └── storage.py           FileStorage (Protocol) + LocalFileStorage
│
├── ingestion/               ← КОННЕКТОРЫ ОФИЦИАЛЬНЫХ ИСТОЧНИКОВ (2А + 2Б)
│   ├── http.py              MarketHttpClient: таймауты, ретраи/backoff, User-Agent, TLS
│   ├── raw.py               идемпотентная запись снимков Raw (sha256), проверка PDF
│   ├── cbr.py               ЦБ РФ DailyInfo (SOAP KeyRateXML) → cbr_key_rates
│   ├── moex.py              MOEX ISS: облигации эмитентов, доски TQCB/TQOB,
│   │                        ИНН эмитентов ОИС, ZCYC ОФЗ → moex_bonds, ofz_yield_curve
│   ├── ois/                 живые коннекторы ОИС (этап 2Б)
│   │   ├── base.py          BaseOisConnector, RawOisIssue, OisCatalog, PDF → Raw
│   │   ├── tokeon.py        Токеон: партнёрский JSON-каталог + PDF решений
│   │   ├── cfahub.py        ЦФА Хаб: каталог эмиссий + подписанные PDF
│   │   ├── normalizer.py    Raw → dfa_issues/cashflows, extraction_status
│   │   └── sync.py          оркестрация площадки: каталог → Raw → нормализация
│   └── runs.py              журнал sync_runs и обвязка шага синхронизации
│
├── extraction/               ← РАЗБОР PDF «РЕШЕНИЙ О ВЫПУСКЕ» (этап 2В, профили — 3А-3)
│   ├── reader.py             PyMuPDF: постраничный текст, is_scanned (единственный импорт pymupdf)
│   ├── base.py               контракт BasePdfExtractor (детерминированный / будущий LLM)
│   ├── schemas.py            Pydantic v2 ExtractedPdfResult (заготовка под Structured Outputs)
│   ├── text.py               чистые помощники: суммы, даты, цитаты, отрицания
│   ├── templates/            профили площадок: common (хелперы + BaseTermsProfile),
│   │                         cfahub, tokeon, spbexchange, vtb
│   ├── deterministic.py      диспетчер: detect_template + resolve_profile по ois_name
│   └── service.py            Raw → PDF → валидатор → dfa_issues/issuers/cashflows
│
├── db/                      ← персистентность
│   ├── base.py              DeclarativeBase, naming convention, enum_column
│   ├── session.py           async engine, sessionmaker, session_scope
│   └── models/              raw.py, issuer.py, issue.py, cashflow.py, moex.py,
│                            rates.py (cbr_key_rates, ofz_yield_curve),
│                            metrics.py (issue_metrics), sync.py (sync_runs)
│
├── services/                ← прикладные сценарии
│   ├── issues.py            фильтры/сортировка/пагинация скринера в SQL
│   ├── issuers.py           карточка эмитента + пересчёт риска
│   ├── risks.py             «светофор» эмитентов: БФО ГИР БО + долговая спираль → issuers
│   ├── metrics.py           материализация метрик: XIRR, G-spread, бенчмарк → issue_metrics
│   ├── documents.py         выдача PDF «Решения о выпуске» из FileStorage
│   ├── market.py            рыночная сводка для шапки UI + счётчики данных
│   └── presenters.py        домен/ORM → Pydantic-схемы (Decimal → строка)
│
├── api/                     ← HTTP
│   ├── main.py              create_app, lifespan, CORS, мидлварь
│   ├── deps.py              зависимости (settings, session, redis, storage)
│   ├── middleware.py        X-Request-ID + структурный лог запроса
│   ├── routers/             health.py, issues.py, issuers.py, meta.py
│   └── schemas/             common.py, health.py, issues.py, issuers.py, market.py
│
└── scripts/                 seed.py, seed_data.py, sync_market.py, sync_ois.py,
                             extract_pdfs.py, recompute.py, export_openapi.py
```

### Направления зависимостей

```
scripts ──────────────► api ──► services ──► db ──► domain
   │                     │         │          │        ▲
   └──────► ingestion ───┴─────────┴──────────┘        │
   └──────► extraction ─────────────────────────────────┤
                  │                                    │
                  └──────────► core ───────────────────┘
```

- `domain` не знает ни о чём, кроме стандартной библиотеки.
- `db` знает `domain` (перечисления), но не `api`.
- `ingestion` знает `db` (пишет нормализованные рыночные таблицы), `core` и `domain`.
- `extraction` знает `db`, `core` и `domain`; `pymupdf` импортируется **только** в
  `extraction/reader.py`, домен получает уже извлечённые значения.
- `api` знает `services` и `core`, но не содержит расчётов.
- `core.storage` не знает про БД и домен.

## 3. Поток данных

```
Источники (2А: ЦБ РФ DailyInfo, MOEX ISS; 2Б: ОИС Токеон, ЦФА Хаб)
        │  ingestion: MarketHttpClient (ретраи, backoff, User-Agent) → парсеры (Decimal)
        │  PDF «Решения о выпуске» → FileStorage (проверка %PDF-, sha256)
        ▼
raw_documents  ── raw_payload JSONB + sha256 + path в FileStorage (./storage)
        │  нормализация ОИС (ingestion/ois/normalizer.py): только известные поля,
        │  ничего не «додумываем» → extraction_status = complete | needs_extraction
        ├─► разбор PDF (extraction/service.py, PyMuPDF, офлайн):
        │   параметры + ИНН + юридические оговорки (quote + page) →
        │   complete | needs_extraction | needs_review + extraction_notes
        ▼
Нормализованные таблицы: issuers, issuer_financials, dfa_issues, cashflows,
                         moex_bonds, cbr_key_rates, ofz_yield_curve
        │  services.metrics.recompute_metrics (только extraction_status = complete)
        ▼
issue_metrics  ── XIRR (gross/13%/15%), G-spread к ОФЗ, премия к бонду MOEX
        │  services.issues: фильтры + ORDER BY ... NULLS LAST + LIMIT/OFFSET в SQL
        ▼
FastAPI /api/v1  ──OpenAPI──►  Next.js (SSR + TanStack Query/Table)  ──►  браузер
                                       └──►  будущий Flutter/Dart-клиент
```

Ключевые инварианты потока:

1. скраперы и коннекторы **никогда** не пишут в `issue_metrics` — только в
   `raw_documents` и нормализованные таблицы;
2. API читает **только** аналитические таблицы и `issue_metrics`;
3. UI получает готовые метрики и не пересчитывает их;
4. любая метрика воспроизводима: одинаковые данные → одинаковый ответ
   (`issue_metrics.computed_at` фиксирует срез);
5. каждый запуск синхронизации фиксируется в `sync_runs` (running/success/failed).

## 4. Схема базы данных

```
issuers (ИНН — уникальный ключ)
  ├── issuer_financials (issuer_inn, year)         — отчётность по годам
  ├── dfa_issues (ois_name, external_id)           — выпуски ЦФА
  │      ├── cashflows (issue_id, payment_date, flow_type)
  │      └── issue_metrics (issue_id)              — материализованные метрики
  └── moex_bonds (secid)                           — облигации-бенчмарки

cbr_key_rates (effective_date)                     — ключевая ставка ЦБ РФ
ofz_yield_curve (curve_date, tenor_years)          — кривая бескупонной доходности ОФЗ
sync_runs (id, source, started_at)                 — журнал запусков синхронизации
raw_documents (source, external_id, sha256)        — сырьё, отдельный контур
```

### `raw_documents` — контур Raw

| Колонка | Тип | Смысл |
| --- | --- | --- |
| `id` | BIGSERIAL | PK |
| `source` | VARCHAR(64) | источник: `ois_atomize`, `ois_masterchain`, `gir_bo` |
| `external_id` | VARCHAR(256) | идентификатор документа в источнике |
| `sha256` | VARCHAR(64) | хеш тела документа (адресация в FileStorage) |
| `storage_path` | VARCHAR(512) | `raw/<source>/<sha256[:2]>/<sha256>.json` |
| `content_type` | VARCHAR(128) | MIME |
| `raw_payload` | JSONB | снимок ответа как есть |
| `fetched_at` | TIMESTAMPTZ | момент получения (UTC) |

Уникальность: (`source`, `external_id`, `sha256`) — повторный сбор того же
документа не создаёт дубликат.

### `issuers`

| Колонка | Тип | Смысл |
| --- | --- | --- |
| `inn` | VARCHAR(12) UNIQUE | ИНН (10/12 цифр), проверяется контрольная сумма |
| `name`, `short_name` | VARCHAR | полное и краткое наименование |
| `ogrn` | VARCHAR(15) | ОГРН |
| `credit_rating` | VARCHAR(32) | рейтинг АКРА/Эксперт РА (`ruAA+`) |
| `risk_level` | VARCHAR(16) | `low` / `medium` / `high` (результат пайплайна) |
| `risk_reasons` | JSONB | `[{"code","severity","title","detail","text","points"}]` |
| `is_demo` | BOOLEAN | демо-эмитент seed (не относится к живому рынку) |

### `issuer_financials`

| Колонка | Тип | Смысл |
| --- | --- | --- |
| `issuer_inn` | FK → `issuers.inn` | эмитент |
| `year` | INT | отчётный год |
| `revenue`, `net_profit`, `total_debt`, `equity`, `active_lawsuits_sum` | NUMERIC(20,2) | ₽ |

Уникальность: (`issuer_inn`, `year`).

### `dfa_issues`

| Колонка | Тип | Смысл |
| --- | --- | --- |
| `ois_name` | VARCHAR(128) | информационная система (Атомайз, Мастерчейн, Сбер ЦФА, Токеон, ЦФА Хаб) |
| `external_id` | VARCHAR(128) | тикер/идентификатор выпуска в ОИС |
| `issuer_inn` | FK → `issuers.inn`, NULLABLE | эмитент; `NULL` — источник не сообщил ИНН (фейковые ИНН запрещены) |
| `issuer_name` | VARCHAR(512) | наименование эмитента из каталога ОИС, пока ИНН не сопоставлен |
| `title` | VARCHAR(512) | название выпуска |
| `coupon_type` | VARCHAR(16), NULLABLE | `fixed` / `floater` / `discount` (NULL — параметры только в PDF) |
| `nominal` | NUMERIC(20,2), NULLABLE | номинал, ₽ |
| `issue_volume` | NUMERIC(20,2), NULLABLE | объём выпуска, ₽ |
| `placement_price_percent` | NUMERIC(10,6) | цена размещения в % от номинала (100 = по номиналу) |
| `coupon_rate` | NUMERIC(10,6) | ставка купона, % годовых |
| `floater_spread` | NUMERIC(10,6) | спред флоатера к ключевой ставке, п.п. |
| `assumed_key_rate` | NUMERIC(10,6) | допущение по ключевой ставке для моделирования флоатера |
| `placement_date`, `maturity_date` | DATE, NULLABLE | даты по Москве |
| `is_qualified_only` | BOOL | только для квалифицированных инвесторов |
| `has_call_option` | BOOL | есть досрочный выкуп/погашение по инициативе эмитента (call) |
| `has_put_option` | BOOL, NULLABLE | put-опцион; `NULL` — в документе не упомянут |
| `has_collateral` | BOOL, NULLABLE | обеспечение (залог/поручительство); `NULL` — не указано |
| `legal_terms` | JSONB, NULLABLE | оговорки из PDF: `[{code, title, detected, quote, page}]` |
| `extraction_notes` | JSONB, NULLABLE | причины вердикта: `[{code, message}]` |
| `extracted_at` | TIMESTAMPTZ, NULLABLE | момент последнего разбора PDF (UTC) |
| `validation_status` | VARCHAR(32) | `draft` / `validated` / `requires_review` / `rejected` |
| `extraction_status` | VARCHAR(32) | `complete` / `needs_extraction` / `needs_review` / `failed` |
| `source_url` | TEXT | страница выпуска на сайте ОИС |
| `document_raw_id` | FK → `raw_documents.id` (SET NULL) | сохранённый PDF «Решение о выпуске» |
| `is_demo` | BOOLEAN | демонстрационные данные seed |

Уникальность: (`ois_name`, `external_id`).

`placement_price_percent` и `assumed_key_rate` — расширения схемы, без которых
XIRR дисконтного выпуска и форвардная доходность флоатера не определены.

Параметры выпуска допускают `NULL`: каталоги ОИС не всегда публикуют номинал,
ставку и даты (они есть только в PDF). Такой выпуск сохраняется со статусом
`extraction_status = needs_extraction`, без `cashflows` и без метрик — см.
[`ois-connectors.md`](ois-connectors.md) и [ADR 0005](adr/0005-ois-ingestion-and-raw-pdfs.md).

### `cashflows`

| Колонка | Тип | Смысл |
| --- | --- | --- |
| `issue_id` | FK → `dfa_issues.id` (CASCADE) | выпуск |
| `payment_date` | DATE | дата выплаты (МСК, скорректирована на рабочий день) |
| `amount` | NUMERIC(20,2) | сумма на единицу номинала, ₽ |
| `flow_type` | VARCHAR(16) | `coupon` / `redemption` |

Уникальность: (`issue_id`, `payment_date`, `flow_type`).

Отток на приобретение в таблице **не хранится**: он восстанавливается из
`placement_price_percent` при расчёте позиции инвестора.

### `moex_bonds`

| Колонка | Тип | Смысл |
| --- | --- | --- |
| `secid` | VARCHAR(32) UNIQUE | код бумаги на Мосбирже |
| `issuer_inn` | FK → `issuers.inn` | эмитент (для подбора бенчмарка) |
| `short_name` | VARCHAR(256) | название |
| `ytm` | NUMERIC(10,6) | доходность к погашению, % годовых (до НДФЛ) |
| `maturity_date` | DATE | погашение |
| `liquidity_tier` | VARCHAR(16) | `high` / `medium` / `low` (по обороту и числу сделок) |
| `is_traded` | BOOLEAN | торгуется ли бумага на дату выгрузки MOEX |
| `turnover_rub` | NUMERIC(20,2) | дневной оборот `VALTODAY`, ₽ |
| `num_trades` | INT | число сделок за день |

Бумаги, которых нет в свежей выгрузке, помечаются `is_traded = false`
(погашены/сняты с торгов) и исключаются из подбора бенчмарка.

### `cbr_key_rates` — ключевая ставка ЦБ РФ

| Колонка | Тип | Смысл |
| --- | --- | --- |
| `effective_date` | DATE PK | дата вступления ставки в силу (МСК) |
| `rate` | NUMERIC(10,6) | ставка, % годовых |
| `fetched_at` | TIMESTAMPTZ | момент получения (UTC) |

Источник: SOAP `KeyRateXML` веб-сервиса `cbr.ru/DailyInfoWebServ`.
Хранятся только **изменения** ставки (ежедневные повторы схлопываются).

### `ofz_yield_curve` — кривая бескупонной доходности ОФЗ (G-curve)

| Колонка | Тип | Смысл |
| --- | --- | --- |
| `curve_date` | DATE PK | дата кривой (день торгов MOEX) |
| `tenor_years` | NUMERIC(8,4) PK | срок, лет (0.25 … 20/30) |
| `ytm` | NUMERIC(10,6) | доходность, % годовых |
| `fetched_at` | TIMESTAMPTZ | момент получения (UTC) |

Источник: MOEX ISS `/iss/engines/stock/zcyc.json` (блок `yearyields`).

### `issue_metrics` — материализованные метрики выпуска

| Колонка | Тип | Смысл |
| --- | --- | --- |
| `issue_id` | BIGINT PK, FK → `dfa_issues.id` (CASCADE) | выпуск |
| `cbr_key_rate_used` | NUMERIC(10,6) | ставка ЦБ, применённая к флоатеру |
| `gross_xirr` | NUMERIC(10,6) | XIRR до НДФЛ, % |
| `net_xirr_13` / `net_xirr_15` | NUMERIC(10,6) | XIRR после НДФЛ по плоским ставкам 13% / 15% |
| `days_to_maturity` | INT | дней до погашения на дату расчёта |
| `moex_benchmark_secid`, `moex_benchmark_ytm` | VARCHAR(32), NUMERIC(10,6) | выбранный бенчмарк |
| `spread_to_moex_bps` | NUMERIC(10,2) | премия к облигации эмитента, б.п. |
| `ofz_benchmark_ytm` | NUMERIC(10,6) | интерполированная доходность ОФЗ, % |
| `spread_to_ofz_bps` | NUMERIC(10,2) | G-spread к кривой ОФЗ, б.п. |
| `computed_at` | TIMESTAMPTZ | момент расчёта (UTC) |

Индексы (B-tree) — по `gross_xirr`, `net_xirr_13`, `spread_to_ofz_bps`,
`spread_to_moex_bps`, `days_to_maturity` (ровно поля серверной сортировки).
Обоснование — ADR [0004](adr/0004-materialized-issue-metrics.md).

### `sync_runs` — журнал синхронизаций

| Колонка | Тип | Смысл |
| --- | --- | --- |
| `id` | BIGSERIAL PK | — |
| `source` | VARCHAR(64) | `cbr` / `moex` / `metrics` |
| `started_at`, `finished_at` | TIMESTAMPTZ | границы запуска (UTC) |
| `status` | VARCHAR(16) | `running` / `success` / `failed` |
| `records_processed` | INT | сколько записей обработано |
| `error_message` | TEXT | текст ошибки при неуспехе |

Все временные метки (`created_at`, `updated_at`, `fetched_at`) — `TIMESTAMPTZ`
в UTC; календарные даты выплат — `DATE` по Москве (осознанное разделение).

## 5. Расчётный конвейер метрик

```
cbr_key_rates ──► ставка КС (последняя ≤ даты расчёта) ─┐
ofz_yield_curve ─► интерполяция на срок выпуска (G-curve)│
cashflows ──────────────────────────────────────────────┤
placement_price ─► invested = nominal × price/100 ──────┘
        │
        ├─► (флоатер) rescale_coupon_flows(КС + спред) ─► расходы по графику
        ├─► xirr(flows)                                  → gross_xirr
        ├─► net_position_flat(13%) → xirr                → net_xirr_13
        ├─► net_position_flat(15%) → xirr                → net_xirr_15
        ├─► spread(gross, ofz_benchmark_ytm)             → spread_to_ofz_bps
        └─► spread(gross, moex_benchmark.ytm)            → spread_to_moex_bps
```

- **Бенчмарк MOEX** (`domain.benchmark.select_benchmark`): только торгуемые
  бумаги с валидной YTM и непогашенным сроком; приоритет — ликвидность
  (`high > medium > low`), затем близость срока погашения к сроку ЦФА.
- **Кривая ОФЗ** (`domain.ofz.interpolate_ofz_yield`): линейная интерполяция
  между точками, на краях — clamping к ближайшей точке (без ложной точности
  экстраполяции).
- **НДФЛ**: 13% до 5 млн ₽ дохода в год, 15% сверх; для погашения налоговая база =
  погашение − вложения (дисконт), купоны облагаются полностью. Плоские сценарии
  13% и 15% показываются как границы прогрессии.
- **Риск-скоринг**: правила и пороги — в `domain/scoring.py`, описаны в глоссарии;
  уровень = «светофор», причины возвращаются массивом строк.

## 6. Слои API и контракт

- Схемы (`api/schemas`) — единственное место формирования JSON-контракта.
- `Decimal` → строка (`money_to_str`, `percent_to_str`, `bps_to_str`).
- Ошибки: 422 — невалидные параметры/ИНН, 404 — эмитент не найден,
  503 — readiness при недоступной зависимости.
- Любое изменение контракта требует `./scripts/dev.ps1 gen-api`.
- Скринер: `sort_by` (`gross_xirr` / `net_xirr_13` / `spread_to_ofz_bps` /
  `spread_to_moex_bps` / `maturity_date` / `risk_level`), `sort_dir`
  (`asc`/`desc`), `limit`, `offset`; `NULLS LAST` на стороне SQL.
- Живые и демо-данные разделены: `data_scope` (`all` / `live` / `demo`) и
  `extraction_status` (`complete` / `needs_extraction` / `needs_review` /
  `failed`) — фильтры скринера.
- `GET /api/v1/issues/{issue_id}` — карточка выпуска: параметры, метрики
  (`gross_xirr`, `net_xirr_13/15`, спреды к ОФЗ и MOEX), полный график выплат,
  юридические оговорки с цитатой и номером страницы (`legal_terms`),
  `extraction_notes`, ссылки на PDF (`document_url`) и страницу ОИС; 404 —
  если выпуска нет.
- `GET /api/v1/issues/{issue_id}/document` — сохранённый PDF «Решение о выпуске»
  (`application/pdf`, `Content-Disposition: inline`), 404 без документа.
- `GET /api/v1/meta/market` — рыночная шапка: ключевая ставка, кривая ОФЗ,
  последние запуски `sync_runs` (включая `ois_tokeon`, `ois_cfahub`,
  `moex_issuer_link`, `pdf_extraction`), объёмы базы и счётчики
  `live_issues_count` / `demo_issues_count` / `needs_extraction_count` /
  `needs_review_count`, плюс `last_pdf_extraction`.

## 7. Frontend

```
src/app/page.tsx (RSC, force-dynamic)
     ├── <MarketHeader />                        (RSC: /api/v1/meta/market)
     └── <Screener initialData filters />        (client)
             ├── переключатель Все / Живые ОИС / Демо → data_scope
             ├── фильтры, сортировка, страница → TanStack Query → GET /api/v1/issues
             └── <IssuesTable manualSorting />    серверный порядок, TanStack Table
                   ├── бейджи «Демо», «Ждёт разбора PDF», уровень риска
                   └── колонка «Документы»: PDF решения (новая вкладка) + страница ОИС

src/app/issuers/[inn]/page.tsx (RSC + generateMetadata)
     ├── <MarketHeader />
     ├── финансы, факторы риска
     ├── <IssuesTable items={issuer.issues} />   (включая статус разбора и PDF)
     └── таблица облигаций MOEX: тикер, YTM, погашение, ликвидность,
         оборот, время обновления, подсветка выбранного бенчмарка

src/app/issues/[id]/page.tsx (RSC + generateMetadata)
     ├── <MarketHeader />
     ├── параметры выпуска, доходности и сравнение с ОФЗ/облигацией MOEX
     ├── <LegalClauses />       «подводные камни» из PDF: цитата + страница + PDF
     ├── таблица cashflows      график выплат на 1 ЦФА
     └── замечания валидатора   (для статуса needs_review)
```

- `page.tsx` — серверные компоненты: получают данные из FastAPI (`cache: "no-store"`).
- `Screener`, `IssuesTable`, бейджи — клиентские компоненты (интерактив).
- Сортировка/пагинация — серверные: таблица не пересортировывает данные
  (`manualSorting`), а меняет параметры запроса.
- Мета-теги карточек эмитента и выпуска генерируются на сервере (`generateMetadata`).
- Название выпуска в скринере — ссылка на `/issues/{id}`; компактные индикаторы
  `Call` / `Put` / `Обеспечение` показываются только при `has_* = true`
  (`null` = «в документе не упомянуто»).
- UI не считает доходность: `Number(...)` допускается только для сортировки и
  форматирования (`lib/format.ts`); PDF открывается прямой ссылкой на API.

## 8. Известные ограничения

| Ограничение | Причина | План |
| --- | --- | --- |
| Облигации MOEX сопоставляются по ИНН из индекса ISS | ISS не отдаёт ИНН в выгрузке доски, только в поиске | ЕГРЮЛ/ISIN как второй источник |
| 11 из 30 живых выпусков остаются `needs_extraction` | в PDF нет купонного календаря (ОЗОН Капитал) или таблицы периодов | LLM-экстрактор и OCR на следующем этапе |
| У выпусков ЦФА Хаб нет ИНН эмитента | в разделе 2 PDF публикуется только ОГРН | ЕГРЮЛ по ОГРН — следующий этап |
| Живые данные синхронизируются вручную (`sync-market`, `sync-ois`, `extract-pdfs`) | нет планировщика | APScheduler/ARQ + Redis на следующем этапе |
| История `issue_metrics` не хранится | пересчёт перезаписывает строку | история доходностей на этапе 3 |
| `FileStorage` только локальный | dev-режим | S3/MinIO в прод-конфигурации |
| Нет аутентификации | внутренний инструмент | OIDC на этапе 4 |
| Производственный календарь за 2025–2027 | вручную поддерживаемый список | интеграция с API календаря |
