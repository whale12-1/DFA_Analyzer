# DFA Analyzer — правила работы в Google Antigravity

Анализатор и риск-монитор рынка ЦФА РФ (модульный монолит, API-first).
Подсистемы имеют собственные правила — **обязательно учитывай их при работе в соответствующей зоне**:
- работа в `backend/` → [backend/GEMINI.md](backend/GEMINI.md)
- работа в `frontend/` → [frontend/GEMINI.md](frontend/GEMINI.md)

Папка `.clinerules/` сохранена как резерв — не удалять без отдельного указания.

---

## 1. Изоляция задач и границы слоёв

- **Изоляция `backend/` и `frontend/`:** каждая задача выполняется строго в своей зоне. Пересекать границу допускается только при изменении API-контракта (с синхронным обновлением `openapi.json` и `openapi.d.ts`).
- **Слои backend (`backend/src/`):** `api → services → db → domain`, плюс `core`, `ingestion`, `extraction`, `scripts`.
  - `domain/` — чистая логика и математика, **никакого I/O** (запрещены импорты `sqlalchemy`, `fastapi`, `httpx`, `redis`, `asyncpg`, `pymupdf`/`fitz`, `api.*`, `db.*`, `services.*`, `ingestion.*`, `extraction.*`, `core.config`).
  - `pymupdf` импортируется **только** в `extraction/reader.py` (`import fitz` запрещён из-за `FutureWarning`).
- **Финансовая точность:** только `decimal.Decimal` (`NUMERIC(20,2)` / `NUMERIC(10,6)`). `float` запрещён в домене, сервисах, схемах и моделях (единственное исключение — изолированный `numpy` в `domain/monte_carlo.py`). В JSON API `Decimal` сериализуется **строками**.
- **Даты и часовые пояса:** в БД — `DateTime(timezone=True)` в **UTC** (`core.time.now_utc`); графики и даты выплат — **Europe/Moscow** (`core.time.MOSCOW_TZ`). Наивный `datetime.now()` запрещён.
- **Raw и файлы:** `raw_documents` неизменяемы (идемпотентность по `sha256`); работа с файлами — только через `core.storage.FileStorage`.
- **Схема БД:** только миграции Alembic (`backend/alembic/versions/`) + проверка `uv run alembic check`. Ручные правки БД запрещены.
- **Тонкий frontend:** Next.js не ходит в БД и не считает финансовую математику (XIRR, НДФЛ, спреды, скоринг, рейтинги приходят из API). Любой `null` из API рендерится как `—` (`0` остаётся `0`).

---

## 2. API-First контракт

Источник истины: `backend/src/api/schemas/` → `backend/openapi.json` → `frontend/src/api/generated/openapi.d.ts`.

- **Запрещено** править `frontend/src/api/generated/` вручную.
- Обновление контракта одной командой из корня:
  ```powershell
  ./scripts/dev.ps1 gen-api
  ```
  (или пошагово: `cd backend; uv run python -m scripts.export_openapi` → `cd frontend; npm run gen:api`).
- Изменение API-схем, `backend/openapi.json` и `frontend/src/api/generated/openapi.d.ts` всегда коммитятся вместе после проверки `npm run typecheck`.

---

## 3. Локальная LLM (Ollama / `qwen2.5:14b`)

- **Строгий запрет** на фоновые, автоматические или массовые прогоны локальной LLM.
- Модель `qwen2.5:14b` (`OLLAMA_NUM_CTX=8192`, `OLLAMA_TIMEOUT_SEC=420.0`) вызывается **только точечно**: по явному нажатию кнопки ИИ-аудита/отчёта в UI (`POST .../generate`) или по прямому указанию пользователя в CLI.
- `GET /api/v1/issues/{id}/report` и `GET /api/v1/issuers/{id}/audit` работают строго как чтение кэша из БД и никогда не запускают модель.

---

## 4. MCP и инструменты проверки

- **`context7`** — актуальная документация внешних библиотек (Next.js App Router, TanStack Query/Table, FastAPI, Pydantic v2, SQLAlchemy 2.0, Alembic, Tailwind). До 3 вызовов на вопрос; при расхождении с установленной версией ориентироваться на `pyproject.toml` / `package.json`.
- **`dbhub`** — **строго read-only `SELECT`-запросы** для инспекции схемы, счётчиков и метрик после миграций, seed и синхронизаций. Любые изменения данных — только через миграции и CLI-скрипты.
- **Проверка UI:** встроенный браузер Antigravity и/или `cd frontend; npm run ui:check` (при запущенных API и web). Ошибки консоли браузера считаются багом.

---

## 5. Особенности среды Windows / PowerShell 5.1

- Оболочка — **Windows PowerShell 5.1**: не использовать `&&` и `||` (использовать `;` и проверку `$LASTEXITCODE`).
- **`backend/alembic.ini` — строго ASCII** (без кириллицы в комментариях: Alembic читает файл в локальной кодировке cp1251).
- **`scripts/dev.ps1` — строго UTF-8 с BOM** (иначе PowerShell 5.1 ломает кириллицу в выводе).
- Не переписывать файлы с кириллицей через `Get-Content` / `Set-Content` в PowerShell 5.1 — использовать инструменты редактирования файлов.
- **`backend/certs/` (в `.gitignore`):** локальные CA-бандлы для TLS-проверки `iss.moex.com`/ОИС (`MARKET_HTTP_CA_BUNDLE=backend/certs/russian_trusted_root_ca.pem`) и неполной цепочки `acra-ratings.ru` (`RATINGS_HTTP_CA_BUNDLE=backend/certs/globalsign_gcc_r46_ov_tls_ca_2025.pem`). Проверку TLS **не отключать**.
- В зависимостях обязателен `tzdata` для `ZoneInfo("Europe/Moscow")`; Postgres инициализируется с `--locale=C.UTF-8`; `docker compose pull` не запускать (Docker Hub CDN недоступен, используются локальные образы).

---

## 6. Git-дисциплина и документация

- **1 логическая задача = 1 чистый локальный коммит** в формате `<scope>: <императив, до 72 символов>` (`domain:`, `ingestion:`, `extraction:`, `api:`, `db:`, `frontend:`, `docs:`, `chore:`).
- **Без автоматического `git push`** — отправка в удалённый репозиторий только по явному запросу пользователя.
- Никогда не коммитить `.env` (новые переменные добавлять в `.env.example`), `storage/`, `backend/certs/`, `*.log`, `.venv/`, `node_modules/`, `.next/`.
- После каждого значимого этапа обновлять `docs/project-status.md`; архитектурные решения фиксировать в `docs/adr/NNNN-*.md`, новые термины ЦФА — в `docs/domain-glossary.md`.
- Полный гейт качества из корня: `./scripts/dev.ps1 check` (или `-WithBuild`).

---

## 7. Актуальный контекст и дорожная карта

База на 2026-12-18 (коммит `921f21b`): 17 коннекторов ОИС, сверка/добор `цфа.рф`, ГИР БО/ЕГРЮЛ, рейтинги АКРА/Эксперт РА, MOEX/ЦБ, Монте-Карло, ИИ-аудит и досье (`qwen2.5:14b`), радар `/upcoming`, Блоки А/Б аналитики и риск-скоринга, CLI `data_gaps` и `link_issuers`.

Текущие приоритеты:
1. **Фаза 1 (следующий шаг):**
   - добор документов для существующих `CFARF-*` в `scripts/sync_cfarf.py` (резолверы Sber-viewer, Токеона, поддержка DOCX, отсечка протухших `stream`/пустых NSD/flipbook);
   - включение `needs_review` в `extract_pending_documents` с защитой по `sha256`;
   - подключение `cfarf` в `scripts/sync_all.py`;
   - докачка 2 PDF Газпромбанка.
2. **Фаза 2:** детерминированные фиксы парсера и правил ОИС (жадный regex 12-значного ИНН `(\d{10}|\d{12})`, `dates_order`, `MAX_QUANTITY`, правила ЦФА Хаб, СПБ Биржа, А-Токен, Токеон, Мастерчейн, Сбер, Уралсиб).
3. **Фаза 3:** санитарная гигиена остатка — честные статусы/причины для объективно недоступных документов (без маскировки под ошибки парсера).
4. **Синхронизация фронтенда:** обновление `openapi.d.ts` (`./scripts/dev.ps1 gen-api`) и вывод бейджей `ofz_curve_clamped`, `key_rate_source`, `metrics_skip_reason`, `issuer_kind`, `risk_data_status`.
5. **Этап 8:** портфель и календарь выплат.
