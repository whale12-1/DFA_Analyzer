# Архитектура DFA Analyzer

Документ описывает модульный монолит на этапе 1 (walking skeleton): что где
живёт, как данные идут от источника до экрана и какие границы нельзя нарушать.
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
│   ├── types.py             CouponType, FlowType, RiskLevel, ValidationStatus, PremiumClass
│   ├── money.py             Decimal-примитивы: ensure_decimal (запрет float), квантование
│   ├── inn.py               валидация контрольной суммы ИНН (10/12 цифр)
│   ├── calendar.py          производственный календарь РФ, переносы на рабочий день
│   ├── cashflow.py          MoneyFlow / CashFlow / InvestmentPosition
│   ├── schedule.py          построение графиков выплат (фикс/флоатер/дисконт)
│   ├── xirr.py              XIRR в Decimal: NPV, discount_factor, бисекция
│   ├── tax.py               НДФЛ 13%/15%, налоговая база по типам выплат
│   ├── returns.py           доходность до/после налога, спред в б.п., класс премии
│   └── scoring.py           объяснимый риск-скоринг (правила + причины)
│
├── core/                    ← инфраструктура
│   ├── config.py            pydantic-settings, единая точка настроек
│   ├── logging.py           structlog (console локально, JSON в остальных средах)
│   ├── time.py              UTC в БД, Europe/Moscow в бизнес-расчётах
│   └── storage.py           FileStorage (Protocol) + LocalFileStorage
│
├── db/                      ← персистентность
│   ├── base.py              DeclarativeBase, naming convention, enum_column
│   ├── session.py           async engine, sessionmaker, session_scope
│   └── models/              raw.py, issuer.py, issue.py, cashflow.py, moex.py
│
├── services/                ← прикладные сценарии
│   ├── issues.py            фильтры/сортировка/пагинация скринера
│   ├── issuers.py           карточка эмитента + пересчёт риска
│   ├── metrics.py           ORM → домен: позиция инвестора, XIRR, спред, бенчмарк
│   └── presenters.py        домен/ORM → Pydantic-схемы (Decimal → строка)
│
├── api/                     ← HTTP
│   ├── main.py              create_app, lifespan, CORS, мидлварь
│   ├── deps.py              зависимости (settings, session, redis, storage)
│   ├── middleware.py        X-Request-ID + структурный лог запроса
│   ├── routers/             health.py, issues.py, issuers.py, meta.py
│   └── schemas/             common.py, health.py, issues.py, issuers.py
│
└── scripts/                 seed.py (идемпотентно), seed_data.py, export_openapi.py
```

### Направления зависимостей

```
scripts ──────────────► api ──► services ──► db ──► domain
   │                     │         │          │        ▲
   └─────────────────────┴─────────┴──────────┘        │
                        core ◄─────────────────────────┘ (только stdlib-совместимое)
```

- `domain` не знает ни о чём, кроме стандартной библиотеки.
- `db` знает `domain` (перечисления), но не `api`.
- `api` знает `services` и `core`, но не содержит расчётов.
- `core.storage` не знает про БД и домен.

## 3. Поток данных

```
Источник (ОИС / ЕГРЮЛ / ГИР БО / Мосбиржа)
        │  скрапер (этап 2): httpx + playwright, нормализация ответа
        ▼
raw_documents  ── raw_payload JSONB + sha256 + FileStorage (./storage)
        │  Extraction (этап 2): парсинг, LLM-извлечение, ручная проверка
        ▼
Нормализованные таблицы: issuers, issuer_financials, dfa_issues, cashflows, moex_bonds
        │  services.metrics: ORM → domain (InvestmentPosition)
        ▼
domain: XIRR (gross/net), НДФЛ, спред к бенчмарку, риск-скоринг
        │  services.presenters: Decimal → строки, сборка схем
        ▼
FastAPI /api/v1  ──OpenAPI──►  Next.js (SSR + TanStack Query/Table)  ──►  браузер
                                       └──►  будущий Flutter/Dart-клиент
```

Ключевые инварианты потока:

1. скраперы **никогда** не пишут в аналитические таблицы напрямую — только в
   `raw_documents`;
2. API читает **только** аналитические таблицы;
3. UI получает готовые метрики и не пересчитывает их;
4. любая метрика воспроизводима: одинаковые данные → одинаковый ответ.

## 4. Схема базы данных

```
issuers (ИНН — уникальный ключ)
  ├── issuer_financials (issuer_inn, year)         — отчётность по годам
  ├── dfa_issues (ois_name, external_id)           — выпуски ЦФА
  │      └── cashflows (issue_id, payment_date, flow_type)
  └── moex_bonds (secid)                           — облигации-бенчмарки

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
| `risk_reasons` | JSONB | `[{"text": "...", "points": 15}]` |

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
| `ois_name` | VARCHAR(128) | информационная система (Атомайз, Мастерчейн, Сбер ЦФА) |
| `external_id` | VARCHAR(128) | тикер/идентификатор выпуска в ОИС |
| `issuer_inn` | FK → `issuers.inn` | эмитент |
| `title` | VARCHAR(512) | название выпуска |
| `coupon_type` | VARCHAR(16) | `fixed` / `floater` / `discount` |
| `nominal` | NUMERIC(20,2) | номинал, ₽ |
| `issue_volume` | NUMERIC(20,2) | объём выпуска, ₽ |
| `placement_price_percent` | NUMERIC(10,6) | цена размещения в % от номинала (100 = по номиналу) |
| `coupon_rate` | NUMERIC(10,6) | ставка купона, % годовых |
| `floater_spread` | NUMERIC(10,6) | спред флоатера к ключевой ставке, п.п. |
| `assumed_key_rate` | NUMERIC(10,6) | допущение по ключевой ставке для моделирования флоатера |
| `placement_date`, `maturity_date` | DATE | даты по Москве |
| `is_qualified_only` | BOOL | только для квалифицированных инвесторов |
| `has_call_option` | BOOL | есть досрочный выкуп (call) |
| `validation_status` | VARCHAR(32) | `draft` / `validated` / `requires_review` / `rejected` |

Уникальность: (`ois_name`, `external_id`).

`placement_price_percent` и `assumed_key_rate` — расширения схемы, без которых
XIRR дисконтного выпуска и форвардная доходность флоатера не определены.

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
| `liquidity_tier` | VARCHAR(16) | `high` / `medium` / `low` |

Все временные метки (`created_at`, `updated_at`, `fetched_at`) — `TIMESTAMPTZ`
в UTC; календарные даты выплат — `DATE` по Москве (осознанное разделение).

## 5. Расчётный конвейер метрик

```
cashflows ──┐
            ├─► InvestmentPosition(invested = nominal × price/100, acquisition_date)
placement ──┘              │
                           ├─► xirr(flows)                    → yield_gross_percent
                           ├─► net_position(flows) → xirr     → yield_net_percent
                           └─► spread_to_benchmark_bps(gross, benchmark.ytm) → б.п.
```

- **Бенчмарк** — облигация эмитента с минимальной разницей в дате погашения;
  при равенстве — более ликвидная (`services.metrics.select_benchmark`).
- **НДФЛ**: 13% до 5 млн ₽ дохода в год, 15% сверх; для погашения налоговая база =
  погашение − вложения (дисконт), купоны облагаются полностью.
- **Риск-скоринг**: правила и пороги — в `domain/scoring.py`, описаны в глоссарии;
  уровень = «светофор», причины возвращаются массивом строк.

## 6. Слои API и контракт

- Схемы (`api/schemas`) — единственное место формирования JSON-контракта.
- `Decimal` → строка (`money_to_str`, `percent_to_str`, `bps_to_str`).
- Ошибки: 422 — невалидные параметры/ИНН, 404 — эмитент не найден,
  503 — readiness при недоступной зависимости.
- Любое изменение контракта требует `./scripts/dev.ps1 gen-api`.

## 7. Frontend

```
src/app/page.tsx (RSC, force-dynamic)
     └── <Screener initialData filters />        (client)
             ├── фильтры → TanStack Query → GET /api/v1/issues
             └── <IssuesTable />                 TanStack Table, клиентская сортировка

src/app/issuers/[inn]/page.tsx (RSC + generateMetadata)
     ├── финансы, факторы риска
     ├── <IssuesTable items={issuer.issues} />
     └── таблица облигаций MOEX
```

- `page.tsx` — серверные компоненты: получают данные из FastAPI (`cache: "no-store"`).
- `Screener`, `IssuesTable`, бейджи — клиентские компоненты (интерактив).
- Мета-теги карточки эмитента генерируются на сервере (`generateMetadata`).

## 8. Известные ограничения этапа 1

| Ограничение | Причина | План |
| --- | --- | --- |
| Сортировка по доходности в памяти | метрики считаются доменом, в БД их нет | материализовать `issue_metrics` (этап 3) |
| Флоатеры по допущению ключевой ставки | нет прогноза ЦБ и истории ставок | подключить ставки ЦБ + сценарии |
| Нет скраперов и LLM-извлечения | приоритет — фундамент | этап 2 |
| `FileStorage` только локальный | dev-режим | S3/MinIO в прод-конфигурации |
| Нет аутентификации | внутренний инструмент | OIDC на этапе 4 |
| Производственный календарь за 2025–2027 | вручную поддерживаемый список | интеграция с API календаря |
