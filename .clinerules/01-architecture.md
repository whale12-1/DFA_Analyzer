# 01 — Архитектура и жёсткие границы модулей

Источник правды по архитектуре: `docs/architecture.md`. Здесь — **правила, которые
нельзя нарушать**, и типовые способы их нарушить.

## 1. Карта слоёв backend (`backend/src/`)

```
domain/     ← чистая логика: математика, валидаторы, скоринг. НИКАКОГО I/O.
core/       ← инфраструктурные примитивы: config, logging, time, storage (FileStorage)
db/         ← SQLAlchemy 2.0 (async): модели, сессии; alembic живёт в backend/alembic/
ingestion/  ← коннекторы официальных API (ЦБ РФ, MOEX ISS), контур Raw, sync_runs
extraction/ ← разбор PDF «Решений о выпуске» (PyMuPDF), валидация условий, обогащение БД
services/   ← прикладные сценарии: запросы к БД + вызовы домена + презентация
api/        ← FastAPI: роутеры, схемы (Pydantic v2), зависимости, мидлварь
scripts/    ← CLI: seed.py, sync_market.py, sync_ois.py, extract_pdfs.py, recompute.py, export_openapi.py
```

**Разрешённые направления импортов (сверху вниз, не наоборот):**

```
api → services → db → domain
api → core            (настройки, логи, хранилище)
services → domain     (расчёты, типы)
ingestion → db, core, domain (пишет нормализованные рыночные таблицы)
extraction → db, core, domain (читает PDF из FileStorage, пишет аналитику)
db → domain           (перечисления CouponType/FlowType/RiskLevel/ExtractionStatus)
scripts → api, services, ingestion, extraction, db, core, domain
```

**Запрещено:**

- `domain` не импортирует `sqlalchemy`, `fastapi`, `httpx`, `redis`, `asyncpg`,
  `pymupdf`/`fitz`, `api.*`, `db.*`, `services.*`, `ingestion.*`, `extraction.*`,
  `core.config` (домен получает только уже извлечённый текст/DTO);
- `pymupdf`/`fitz` импортируется **только** в `extraction/reader.py`;
- `db` не импортирует `fastapi` и `api.*`;
- `ingestion` не импортирует `fastapi`, `api.*`, `services.*`;
- `extraction` не импортирует `fastapi`, `api.*`, `services.*` (презентация — в `api/schemas`);
- `services` не импортирует `fastapi` (кроме случаев, когда сервис возвращает
  HTTPException — так делать не нужно: HTTP-специфика живёт в `api/routers`);
- бизнес-расчёт, живущий в роутере или в ORM-модели (расчёты — только в `domain`).

Проверка: `./scripts/dev.ps1 check` + `rg "import (fastapi|sqlalchemy|pymupdf|fitz)" backend/src/domain`.

## 2. Decimal — единственный тип финансовых величин

- Любая деньги/ставка/коэффициент — `decimal.Decimal`. **`float` запрещён**
  в домене, сервисах, схемах и моделях (`NUMERIC(20,2)` / `NUMERIC(10,6)` в БД).
- `float` не проходит через `domain.money.ensure_decimal()` — бросается `MoneyError`.
- XIRR считается **в Decimal** (бисекция + `Decimal.ln()/exp()`), а не через `float`.
- В JSON API все `Decimal` отдаются **строками** (`api/schemas/common.py`):
  `"18.4200"`, а не `18.42`. Клиенты не должны терять точность в `number`.
- Округление денег — `ROUND_HALF_UP` до копеек; проценты — до `0.0001` п.п.;
  базисные пункты — до целого.

## 3. Даты и часовые пояса

- В БД — только `DateTime(timezone=True)` и значения в **UTC** (`core.time.now_utc`).
- Бизнес-расчёты графиков (даты выплат, переносы на рабочий день) — в
  **Europe/Moscow** (`core.time.MOSCOW_TZ`, `domain.calendar`).
- «Дата выплаты» в `cashflows.payment_date` — календарная дата по Москве (`Date`).
- Нельзя писать `datetime.now()` без tzinfo; нельзя хранить наивное время.

## 4. Raw отделён от нормализованных данных

- `raw_documents` — неизменяемые снимки источников: `raw_payload` (JSONB) +
  `sha256` + `storage_path`. Никогда не перезаписывается: новая версия = новая строка.
- Все аналитические таблицы (`issuers`, `issuer_financials`, `dfa_issues`,
  `cashflows`, `moex_bonds`) — результат нормализации. Только по ним считаются
  метрики и отдаётся API.
- Скраперы и LLM-извлечение (следующий этап) пишут **только** в `raw_documents`
  и в нормализатор, но не в API-схемы.

## 5. Файловое хранилище — только через абстракцию

- Код обращается к `core.storage.FileStorage` (`save/read/exists/delete`).
- Прямые `open()`/`Path.write_bytes()` в прикладном коде запрещены
  (исключение — `LocalFileStorage` и тесты).
- Ключи хранения детерминированные: `raw/<source>/<sha256[:2]>/<sha256>.json`.

## 6. API-First: контракт — единственный источник правды

- Источник истины — Pydantic-схемы в `backend/src/api/schemas/` → `openapi.json`.
- **Запрещено вручную редактировать `frontend/src/api/generated/`** — папка
  перезаписывается командой `./scripts/dev.ps1 gen-api`.
- Изменение контракта = изменение схем + миграция типов фронтенда + проверка
  `tsc --noEmit` в одном коммите.

## 7. Next.js — тонкий presentation/SSR-слой

- Next.js **не подключается к БД**, не знает про SQLAlchemy и не содержит
  финансовой математики. Только: fetch к FastAPI → рендер → интерактив UI.
- XIRR/НДФЛ/спред/скоринг приходят готовыми из API. UI может сортировать и
  форматировать, но не пересчитывать финансовые величины.
- Доходность и суммы приходят строками; для сортировки допускается
  `Number(...)` **только в presentation-коде** (см. `frontend/src/lib/format.ts`).
- Серверные компоненты ходят в `API_BASE_URL`, браузер — в `NEXT_PUBLIC_API_BASE_URL`.

## 8. Прочее

- Все новые публичные функции/классы — с типами (`mypy --strict`) и докстрингами.
- Ошибки домена (ValueError-наследники) не должны «протекать» в 500: сервисный
  слой логирует и пропускает битую запись (`services.metrics.safe_compute_metrics`).
- Новые таблицы/колонки — только через миграцию Alembic (`alembic/versions/`).
  Ручное изменение схемы БД запрещено; проверка дрейфа — `uv run alembic check`.
