# Статус проекта DFA Analyzer

Живой трекер: что готово, что проверено и что делаем дальше.
Обновляется по завершении каждой задачи (требование DoD, `.clinerules/04-docs-and-git.md`).

**Текущий этап:** Синхронизация фронтенда завершена (`frontend/`): перегенерирован
`openapi.d.ts`, добавлены словари и бейджи качества/гигиены данных
(`metrics_skip_reason`, `document_unavailable_reason`, `instrument_kind`,
`ofz_curve_clamped`, `key_rate_source`, `moex_bond_gspread_clamped`,
`issuer_kind` из `risk_factors`, мягкий индикатор полноты данных в `RiskAnalysis`),
68 unit-тестов Vitest, `typecheck`/`lint`/`build` — зелёные.
Опциональный бэкенд-бэклог: вынести `issuer_kind` и `risk_data_status` на верхний
уровень схем API (`IssueListItem` / `IssuerCardResponse`).
Далее — Этап 8 (портфель и календарь выплат).
**Последнее обновление:** 2026-12-18

---

## 1. Готовность по этапам

| Этап | Содержание | Статус |
| --- | --- | --- |
| 1 | Фундамент: инфраструктура, схема БД, домен, API, UI, документация | ✅ завершён |
| 2А | Живые коннекторы ЦБ РФ и MOEX ISS, `issue_metrics`, SQL-сортировка и пагинация | ✅ завершён |
| 2Б | Коннекторы ОИС (Токеон, ЦФА Хаб), PDF решений, нормализатор, матчинг MOEX по ИНН | ✅ часть 1 завершена |
| 2В | PDF-экстрактор (PyMuPDF, локально), валидатор условий, юр. оговорки, карточка выпуска | ✅ часть 1 завершена |
| 2В | LLM-экстрактор и OCR сканов | ⏳ следующий |
| 2Г | ГИР БО (БФО по годам), ЕГРЮЛ (ИНН по ОГРН), `sync-issuers` | ✅ шаг 1 завершён |
| 2Г | Живой «светофор» на БФО, детектор долговой спирали, `recompute-risks` в API | ✅ шаг 2 (backend) завершён |
| 2Г | UI «Рентгена эмитента»: коэффициенты, спираль, структурированные факторы, шапка ГИР БО | ✅ шаг 3 завершён |
| 3Б | Кредитные рейтинги: коннекторы АКРА и Эксперт РА, `issuer_ratings`, `sync-ratings` | ✅ шаг 1 (backend) завершён |
| 3Б | Рейтинги в риск-скоринге, `ratings[]`/`best_rating`/`issuer_rating` в API | ✅ шаг 2 (backend) завершён |
| 3Б | UI рейтингов: бейджи, блок «Кредитные рейтинги», индикатор в рыночной шапке | ✅ шаг 3 завершён |
| 3Г-1 | Разведка **всех 25 ОИС** реестра ЦБ РФ, карта Tier 1–4, рекомендация площадок для 3Г-2 | ✅ завершён |
| 3Г-2 | Коннекторы **Уралсиб, ВТБ Капитал Трейдинг, Лайтхаус** (PDF/ZIP решений → Raw) | ✅ шаг 1 (backend) завершён |
| 3В | Монте-Карло симуляция риск-скорректированной доходности (10 000 сценариев): движок, API и интерактивный блок в карточке выпуска | ✅ завершён |
| 3 | История метрик, алерты, планировщик, сравнение сценариев | 📋 запланирован |
| 4 | Аутентификация, роли, публичный API, мобильный клиент (Flutter) | 📋 запланирован |

## 2. Что сделано на этапе 2А

### Слой `ingestion/` — официальные рыночные коннекторы

- ✅ `http.py` — `MarketHttpClient` (httpx async): таймаут, ретраи с экспоненциальным
  backoff (408/425/429/5xx + транспортные ошибки), явный `User-Agent`,
  структурированный лог, TLS-контекст «certifi + дополнительный CA-bundle»;
- ✅ `raw.py` — идемпотентная запись снимков в `raw_documents` (SHA-256 + FileStorage),
  XML ЦБ упаковывается в JSON-конверт;
- ✅ `cbr.py` — SOAP `KeyRateXML` (`cbr.ru/DailyInfoWebServ`), парсер схлопывает
  ежедневные повторы в **изменения** ставки, даты по Москве, upsert в `cbr_key_rates`;
- ✅ `moex.py` — MOEX ISS: поиск бумаг эмитента `securities.json?q=…&group_by_filter=stock_bonds`,
  строгий фильтр по `emitent_inn`, карточка режима торгов (YTM, `VALTODAY`,
  `NUMTRADES`, `MATDATE`), кривая ОФЗ `zcyc` (11 точек), `liquidity_tier`,
  отбраковка погашенных/неторгуемых бумаг, пометка `is_traded = false` для
  исчезнувших из выгрузки;
- ✅ `runs.py` — журнал `sync_runs` + `run_sync_step` (шаги в отдельных транзакциях,
  ошибка одного источника не откатывает остальные).

### Домен (чистая математика, без I/O)

- ✅ `domain/ofz.py` — интерполяция G-curve (линейная, clamping на краях),
  `spread_to_ofz_bps`, `years/days_to_maturity`;
- ✅ `domain/benchmark.py` — `BondCandidate` + правила выбора бенчмарка MOEX
  (торгуемость → валидная YTM → не погашена; приоритет ликвидности, затем срок);
- ✅ `domain/schedule.py::rescale_coupon_flows` — пересчёт купонов флоатера по живой
  ключевой ставке с сохранением дат графика и погашения;
- ✅ `domain/tax.py::net_position_flat` — сценарии НДФЛ 13% / 15% без прогрессии.

### Схема БД: миграция `0002`

- ✅ `cbr_key_rates` (`effective_date` PK), `ofz_yield_curve` (составной PK
  `(curve_date, tenor_years)`), `sync_runs`, `issue_metrics` (PK = `issue_id`,
  FK CASCADE) + 5 B-tree индексов по полям серверной сортировки;
- ✅ `moex_bonds`: `is_traded`, `turnover_rub`, `num_trades` (прозрачность ликвидности);
- ✅ `alembic upgrade head` на живой БД и `alembic check` — без дрейфа.

### Сервисы, API и CLI

- ✅ `services/metrics.py::recompute_metrics` — материализация метрик: контекст рынка
  (актуальная КС + последняя кривая ОФЗ), пересчёт XIRR (gross/13%/15%), G-spread,
  премия к MOEX, upsert + удаление устаревших строк;
- ✅ `services/issues.py` — фильтры, `ORDER BY … NULLS LAST` и `LIMIT/OFFSET` в SQL,
  семантический порядок риска (`low < medium < high`);
- ✅ `GET /api/v1/issues`: `sort_by` (`gross_xirr`, `net_xirr_13`, `spread_to_ofz_bps`,
  `spread_to_moex_bps`, `maturity_date`, `risk_level`), `sort_dir`, `limit`, `offset`,
  `total`; новые поля `ofz_benchmark_ytm`, `spread_to_ofz_bps`, `days_to_maturity`,
  `yield_net_15_percent`;
- ✅ `GET /api/v1/issuers/{inn}`: живые облигации MOEX (тикер, YTM, погашение,
  ликвидность, оборот, сделки, `updated_at`) + `benchmark_for` (для каких ЦФА выбрана);
- ✅ `GET /api/v1/meta/market`: ключевая ставка ЦБ, дата/число точек кривой ОФЗ,
  последние `sync_runs` по источникам, счётчики базы;
- ✅ `scripts/sync_market.py` (ЦБ → MOEX → метрики), `scripts/recompute.py` (без сети);
- ✅ `seed.py`: fallback ключевой ставки и кривой ОФЗ при пустых таблицах + вызов
  `recompute_metrics()`, чтобы локальный старт работал без интернета;
- ✅ `dev.ps1`: команды `sync-market` и `recompute`, расширенный `status`.

### Frontend

- ✅ рыночная шапка (`MarketHeader`): ключевая ставка ЦБ и дата, кривая ОФЗ,
  статусы синхронизаций (RSC → `/api/v1/meta/market`);
- ✅ скринер: сортировка и пагинация — **серверные** (`sort_by`/`sort_dir`/`offset`,
  `manualSorting` в TanStack Table), счётчик «строки 1–N из M», кнопки страниц;
- ✅ колонка «Спред к ОФЗ» рядом с премией к облигации MOEX;
- ✅ карточка эмитента: блок облигаций MOEX с подсветкой выбранного бенчмарка,
  отметкой «не торгуется», оборотом/сделками и временем обновления;
- ✅ типы перегенерированы (`./scripts/dev.ps1 gen-api`), `tsc --noEmit` и `next build`
  проходят.

### Тесты и фикстуры

- ✅ реальные фикстуры в `backend/tests/fixtures/`: `cbr_key_rate.xml` (SOAP ЦБ),
  `moex_zcyc.json`, `moex_securities_search.json`, `moex_bond_detail.json`;
- ✅ юнит-тесты: парсеры ЦБ/MOEX, `liquidity_tier`, интерполяция G-curve и G-spread,
  выбор бенчмарка, пересчёт флоатера по живой ставке, плоский НДФЛ;
- ✅ интеграционные (отдельная БД `dfa_analyzer_test`, auto-skip без PostgreSQL):
  `recompute_metrics` (метрики, идемпотентность, живая КС), `NULLS LAST`,
  пагинация, фильтры, журнал `sync_runs`.

## 3. Что сделано на этапе 2Б (часть 1): живые коннекторы ОИС

### Разведка и выбор площадок

Проверены каталоги Атомайз, Токеон, А-Токен, ЦФА Хаб (подробности —
[`ois-connectors.md`](ois-connectors.md)). Выбраны две площадки с публичным
машиночитаемым источником и ссылками на PDF «Решения о выпуске»:

- ✅ **Токеон** — `GET https://partnerapi.tokeon.ru/dfa` (224 выпуска) и
  `GET /dfa/{dfa_id}`: номинал, цена размещения, ставка/формула флоатера,
  календарь выплат, ссылка на PDF решения;
- ✅ **ЦФА Хаб** — `GET https://cfahub.ru/api/Emission` (352 эмиссии, Swagger
  `cfahub.ru/swagger/v1/swagger.json`): эмитент, статус, срок обращения,
  подписанный PDF решения (`img.cfahub.ru/files/emission/...`).

### Слой `ingestion/ois/`

- ✅ `base.py` — `BaseOisConnector`, `RawOisIssue`, `OisCatalog`: единый контракт
  (общий `MarketHttpClient`, пауза между запросами, лимит выпусков);
- ✅ `tokeon.py` — парсер каталога и карточки, `profit_percent` → тип купона
  (`23%` → fixed, `КС-0.7%` → floater со спредом), календарь выплат;
- ✅ `cfahub.py` — парсер эмиссий, `external_id` из URL PDF, дата решения;
- ✅ `raw.py` (расширен) — идемпотентное сохранение PDF: SHA-256, ключ
  `raw/<source>/<sha256[:2]>/<sha256>.pdf`, проверка сигнатуры `%PDF-` и лимита
  25 МБ, повторный прогон файл не скачивает;
- ✅ `http.py` — `get_bytes` для бинарных документов (общая логика ретраев).

### Миграция `0003` и нормализатор

- ✅ `issuers.is_demo`, `dfa_issues.is_demo` — демо-данные отделены от живого рынка;
- ✅ `dfa_issues.extraction_status` (`complete` / `needs_extraction` / `failed`),
  `source_url`, `document_raw_id` (FK → `raw_documents`, `ON DELETE SET NULL`),
  `issuer_name`; `issuer_inn` и параметры выпуска стали `NULL`-совместимыми;
- ✅ `seed.py` помечает демо-эмитентов и демо-выпуски `is_demo = true`
  (существующие строки обновляются миграцией);
- ✅ `normalizer.py` — **чистая** функция `normalize_raw_issue` (Raw → поля +
  график) и идемпотентный `normalize_and_upsert` по естественным ключам;
  правила «не выдумывать»: нет номинала/ставки/календаря или есть амортизация →
  `needs_extraction`, `cashflows` пустые, метрики не считаются;
- ✅ `services.metrics` пересчитывает только `complete`-выпуски; доходность
  отсутствующих — `NULL`, сортировка `NULLS LAST` отправляет их в конец.

### Сопоставление с облигациями Мосбиржи по ИНН

- ✅ `domain/names.py` — консервативное сравнение наименований юрлиц (значимые
  токены + раскрытие сокращений: «АБ» → «Акционерный Банк», «ГТЛК» →
  «Государственная транспортная лизинговая компания»);
- ✅ `ingestion.moex.resolve_issuer_inns` — ИНН берётся из официального индекса
  ISS (`emitent_inn`) только при совпадении названий; неоднозначность → связи нет;
- ✅ `sync_moex_bonds` загружает выгрузки досок `TQCB`/`TQOB` один раз на запуск
  (индекс «бумага торгуется»), поиск по эмитенту фильтруется по `emitent_inn`
  **и** по наличию в выгрузке доски; погашенные/неторгуемые бумаги пропускаются.

### API, CLI и UI

- ✅ `GET /api/v1/issues`: `data_scope` (`all` / `live` / `demo`),
  `extraction_status`, поля `is_demo`, `extraction_status`, `source_url`,
  `has_document`; `issuer_inn`, `risk_level`, `coupon_type`, `nominal`,
  `maturity_date` могут быть `null`;
- ✅ `GET /api/v1/issues/{issue_id}/document` — PDF «Решение о выпуске» из
  `FileStorage` (`application/pdf`, `inline`), защита от path traversal, 404;
- ✅ `GET /api/v1/meta/market` — счётчики `live_issues_count`,
  `demo_issues_count`, `needs_extraction_count` и статусы синхронизаций ОИС;
- ✅ `scripts/sync_ois.py` + `./scripts/dev.ps1 sync-ois -Limit 15`
  (`ois_tokeon` → `ois_cfahub` → `moex_issuer_link` → `metrics`, каждый шаг —
  отдельная транзакция и строка `sync_runs`);
- ✅ UI: переключатель **Все / Живые ОИС / Демо**, бейджи «Демо» и «Ждёт разбора
  PDF», колонка «Документы» (PDF + страница ОИС), счётчики живых/демо в шапке.

## 4. Что сделано на этапе 2В (часть 1): локальный разбор PDF и юридические оговорки

### Домен (чистый, без I/O)

- ✅ `domain/extraction.py` — DTO `ExtractedIssueTerms` (номинал, количество,
  объём, тип/ставка купона, спред, даты, график, ИНН/ОГРН/наименования, круг
  инвесторов) и `LegalClauseFlag` (`code`, `title`, `detected`, `quote`, `page`);
- ✅ `validate_extracted_terms` — вердикт `complete` / `needs_review` /
  `needs_extraction`: контрольные суммы ИНН (10/12) и ОГРН (13/15), точная
  арифметика `issue_volume == quantity × nominal` (Decimal), ставка
  `0 < rate < 100`, порядок дат и купоны внутри срока обращения, скан без
  текстового слоя → `needs_review`; обязательные поля → `needs_extraction`;
- ✅ `ExtractionStatus.NEEDS_REVIEW` в домене (значение `needs_review`).

### Слой `backend/src/extraction/`

- ✅ `reader.py` — PyMuPDF-чтение постранично (`page_number` с 1), нормализация
  пробелов/переносов, `is_scanned` (нет текстового слоя), лимит 400 страниц;
  единственное место импорта `pymupdf` в проекте;
- ✅ `base.py` — контракт `BasePdfExtractor` (будущий LLM-экстрактор реализует
  тот же интерфейс);
- ✅ `schemas.py` — Pydantic v2 `ExtractedPdfResult` (плоская JSON Schema под
  Structured Outputs: строковые Decimal, `Literal`-коды, `extra="forbid"`);
- ✅ `text.py` — помощники: суммы с разрядами, даты, проценты, короткая цитата
  150–300 символов, отрицания, пары дат графика;
- ✅ `deterministic.py` — правила под **реальные** шаблоны: ЦФА Хаб (13 стр.),
  Токеон «РЕШЕНИЕ О ВЫПУСКЕ ЦИФРОВЫХ ПРАВ» (14–16 стр.) и «СПЕЦИАЛЬНЫЕ УСЛОВИЯ»
  (14 стр.); ИНН эмитента берётся из раздела 2 (а не ИНН оператора/рейтингового
  агентства), ставка — из формулы «C = 24% годовых» / «I = Nom × 16,0% / 365»
  или «ПрС = КС + 3,5%»; таблица процентных периодов → даты выплат;
  юридические оговорки: `call_option`, `put_option`, `collateral_or_guarantee`,
  `default_terms` с цитатой и страницей (`detected = false` для «не предусмотрено»);
- ✅ `service.py` — оркестратор: Raw → PDF → валидатор → аккуратное слияние
  (не перезаписывает заполненные поля ОИС), ИНН → `issuers` (`is_demo = false`),
  `legal_terms`, `extraction_notes`, `extracted_at`, график выплат только для
  `complete` и только если он пуст; идемпотентность подтверждена `-Force`-прогоном.

### Миграция `0004` и модель

- ✅ `dfa_issues.has_put_option`, `has_collateral`, `legal_terms` (JSONB),
  `extraction_notes` (JSONB), `extracted_at` (TIMESTAMPTZ);
- ✅ CHECK `extraction_status` расширен значением `needs_review`;
- ✅ `alembic upgrade head` и `alembic check` — без дрейфа.

### API и CLI

- ✅ `GET /api/v1/issues/{id}` — карточка выпуска: параметры, метрики
  (`gross_xirr`, `net_xirr_13/15`, спреды к ОФЗ и MOEX), полный `cashflows`,
  `legal_terms` с цитатами и страницами, `extraction_notes`, `document_url`,
  `source_url`; 404 для неизвестного выпуска;
- ✅ `GET /api/v1/issues` — фильтр `extraction_status` принимает `needs_review`,
  в строке появились `has_put_option` / `has_collateral`;
- ✅ `GET /api/v1/meta/market` — `needs_review_count` и `last_pdf_extraction`;
- ✅ `scripts/extract_pdfs.py` + `./scripts/dev.ps1 extract-pdfs [-Limit N] [-Force]`:
  шаг `pdf_extraction` в `sync_runs` → `recompute_metrics()`; сеть не нужна.

### Frontend

- ✅ страница `/issues/[id]`: SEO-метаданные (`generateMetadata`), параметры,
  доходности и сравнение с ОФЗ/облигацией MOEX, блок «Условия и подводные камни
  из PDF» (карточки с цитатой, страницей и кнопкой «открыть оригинал PDF»),
  таблица графика выплат, замечания валидатора для `needs_review`, 404;
- ✅ скринер: название выпуска — ссылка на карточку, компактные индикаторы
  `Call` / `Put` / `Обеспечение`, бейдж «На проверке»;
- ✅ шапка: счётчик «на проверке», источник синхронизации «Разбор PDF решений».

### Тесты, фикстуры и проверки

- ✅ текстовые фикстуры в `backend/tests/fixtures/`: ЦФА Хаб (полный выпуск с
  ОГРН и «ИНН рейтингового агентства»), ЦФА Хаб в стиле ОЗОН (put-опцион
  «отсутствует»), битый документ (`invalid_inn` + `volume_mismatch` +
  `dates_order`), Токеон-флоатер с call-опционом, Токеон «Специальные условия»;
- ✅ 15 юнит-тестов (`tests/unit/test_pdf_extraction.py`): чтение реального PDF
  (рендер кириллицы в PyMuPDF), скан без текста, цифры, ИНН/ОГРН, цитаты и
  страницы оговорок, все три вердикта, round-trip схемы Structured Outputs;
- ✅ 5 интеграционных тестов (`tests/integration/test_pdf_extraction_service.py`):
  обогащение выпуска, построение `cashflows`, связывание эмитента по ИНН,
  идемпотентность `--force`, `needs_review` с замечаниями, `GET /api/v1/issues/{id}`
  (200/404) вместе с метриками.

## 4.1 Этап 2Г (шаг 1): официальная бухотчётность ФНС

Подключены официальные источники ФНС: **ГИР БО** (`bo.nalog.gov.ru`, домен
`bo.nalog.ru` отдаёт 302; поиск — `GET /advanced-search/organizations/search`,
отчётность — `GET /nbo/organizations/{id}/bfo/`) и **ЕГРЮЛ**
(`egrul.nalog.ru`, `POST /` → токен → `GET /search-result/<token>`) — последний
нужен потому, что поиск ГИР БО не принимает ОГРН, а в PDF «Решение о выпуске»
часто есть только ОГРН. Новый коннектор `ingestion/girbo.py` (чистые парсеры +
`sync_girbo`) переводит суммы ГИР БО из тысяч рублей в рубли строго в `Decimal`,
выбирает последние 3 отчётных года, пишет снимки в `raw_documents`
(`girbo_search`, `girbo_bfo`, `egrul`) и идемпотентно обновляет
`issuer_financials` по ключу `(issuer_inn, year)`; `ingestion/egrul.py` —
связка «ОГРН → ИНН» с проверкой контрольной суммы в `domain.inn`. Миграция
`0005` добавила `dfa_issues.issuer_ogrn` (заполняется при `extract-pdfs`),
строки баланса 1510/1410/1250/1200/1600, `source`/`fetched_at` и сделала
`revenue`/`net_profit`/`total_debt`/`equity` nullable — отсутствующая строка
отчётности не подменяется нулём. Команда `./scripts/dev.ps1 sync-issuers`
(`python -m scripts.sync_issuers --limit N`) восстанавливает ИНН по ОГРН и
грузит БФО: на живом прогоне **15 выпусков без ИНН → 0**, создано 6 эмитентов,
отчётность загружена по 8 эмитентам (20 строк), у 4 банков/компаний БФО в ГИР БО
не публикуется — это штатное «нет данных», а не ошибка.

## 4.2 Этап 2Г (шаг 2): живой «светофор» и детектор долговой спирали

Риск эмитента теперь считается из данных ГИР БО, а не из балльной эвристики.
`domain/ratios.py` считает коэффициенты последнего раскрытого года (долг/капитал,
долг/выручка, доля краткосрочного долга, покрытие деньгами, рентабельность) и
динамику год к году строго в `Decimal`: отсутствующая строка формы остаётся
`None` (никаких фиктивных нулей), `equity <= 0` даёт флаг `negative_equity` без
деления на ноль, YoY считается только между соседними годами. `domain/debt_spiral.py`
ищет объяснимые сигналы по выпускам ЦФА одного эмитента — рефинансирование встык
(±30 дней от погашения предыдущего выпуска), 3+ выпуска за скользящие 12 месяцев,
рост ставки/спреда на ≥ 200 б.п. и активные ЦФА больше 50% капитала или 30%
выручки. `domain/scoring.py::score_issuer` собирает из них структурированные
факторы (`code`/`severity`/`title`/`detail`) и «светофор» `low/medium/high`
(2+ сигнала спирали → `high`); отсутствие БФО у банка и публичного эмитента
(кредитный рейтинг или облигации MOEX) — информационное примечание, а не `high`,
а МСБ без отчётности получает `medium`. Идемпотентный сервис
`services/risks.py::recompute_risks` пишет `risk_level` и `risk_reasons` (JSONB,
ключи `text`/`points` сохранены для текущего UI) и вызывается из
`./scripts/dev.ps1 recompute` и в конце `sync-issuers`. Карточка
`GET /api/v1/issuers/{inn}` отдаёт все строки отчётности с `null` вместо фейковых
нулей, блок `financial_ratios`, структурированные `risk_factors`,
`risk_reasons: list[str]` и `debt_spiral`; `GET /api/v1/meta/market` —
`last_girbo_sync` и `issuers_with_financials_count`. Живой прогон: `low 4 /
medium 12 / high 2` (единственный `high` — ООО «Тальвен»: долг/капитал 13,69 и
долг/выручка 7,55), сигналы долговой спирали — у 12 эмитентов.

## 4.3 Этап 2Г (шаг 3): UI «Рентгена эмитента» на живых данных

`./scripts/dev.ps1 gen-api` перегенерировал TS-типы из готового
`backend/openapi.json` (шаг 2Г-2), `backend/openapi.json` не изменился. Карточка
`/issuers/[inn]` переписана на новые данные и осталась тонким SSR-слоем: ни одна
финансовая величина не пересчитывается в браузере.

**Новые компоненты (`frontend/src/components/`):**

- `issuer-risk.tsx` — «светофор» (`risk_level`, `risk_assessment.score`) и
  структурированные `risk_factors` (`code` / `severity` / `title` / `detail`) с
  сортировкой по серьёзности и цветовым разделением; fallback на `risk_reasons`,
  если факторов нет;
- `issuer-debt-spiral.tsx` — «Долговая спираль и нагрузка ЦФА»: заявленный объём
  активных ЦФА (`active_dfa_volume` в млрд/₽ и полностью), сигналы `debt_spiral`
  с расшифровкой, спокойная плашка при `has_signals === false`;
- `issuer-financials.tsx` — KPI-сетка коэффициентов (долг/капитал,
  долг/выручка, чистая рентабельность, доля краткосрочного долга, покрытие
  деньгами) + динамика выручки и прибыли YoY с цветом роста/падения, красный
  акцент при `negative_equity`, заглушка при `financial_ratios === null`;
  таблица годовой БФО по годам (выручка, ЧП, совокупный долг с расшифровкой
  краткосрочный/долгосрочный, капитал, деньги, активы, источник, `fetched_at`).

**Общие изменения:**

- `badges.tsx` — `SeverityBadge` (`high` красный / `medium` янтарный / `low`
  зелёный / `info` нейтральный);
- `lib/format.ts` — `formatRatio` (`13,69×`), `formatShare` (доля 0..1 → %),
  `RISK_SEVERITY_LABELS`, `financialSourceLabel` (`girbo` → «ГИР БО», `null` →
  «Демо»), подписи источников `girbo` / `egrul`; исправлена опечатка
  `formatoRatio` → `formatRatio`;
- `market-header.tsx` — пятый блок «БФО ФНС (ГИР БО)»: число эмитентов с
  отчётностью (`issuers_with_financials_count`) и статус последней
  синхронизации (`last_girbo_sync`) в едином стиле со ставкой ЦБ и MOEX;
- `lib/api.ts` — типы `RiskSeverity`, `DebtSpiral`, `DebtSpiralSignal`,
  `IssuerFinancialRatios` из сгенерированного контракта.

**Правило `null` → `—`:** любое `null` из API (нераскрытая строка баланса,
отсутствующий коэффициент) рендерится как `—`; `0` остаётся `0`.

**Проверки:** `npx tsc --noEmit`, `npm run lint` (0 ошибок, известное
предупреждение React Compiler про `useReactTable`), `npm run build`
(`/`, `/issuers/[inn]`, `/issues/[id]` — dynamic), `npm run ui:check` —
**99/99**, консоль браузера без ошибок. В `ui-check.mjs` добавлены проверки:
карточка ООО «Тальвен» (ИНН `9715335241`, `high`): структурированные факторы
(`leverage_critical`, `debt_to_revenue_critical`, `dfa_volume_high`), бейджи
серьёзности, блок спирали с 10 млрд ₽, коэффициенты `13,69` / `7,55`, динамика
YoY, таблица БФО за 2025/2024/2023 с расшифровкой долга, источником и датой;
карточка ПАО «СмартТехГрупп» (ИНН `9704168849`) — `—` вместо нераскрытых строк
баланса; карточка АО «АБ «РОССИЯ» (ИНН `7831000122`) — нет падения, уровень
`low`, информационный фактор `financials_not_disclosed_bank`, заглушки
коэффициентов и спирали; рыночная шапка — статус ГИР БО.

## 4.4 Этап 3Б (шаг 1, backend): официальные кредитные рейтинги АКРА и Эксперт РА

Рейтинги перестали быть «полем из seed»: живые эмитенты получают актуальный
уровень из официальных реестров. Новый пакет `ingestion/ratings/` содержит два
коннектора и оркестратор: **АКРА** (`acra.py`) ищет строго **по ИНН** через
публичный AJAX-поиск реестра (`POST /local/ajax/get_rate_person.php` с
CSRF-токеном из `<meta name="api-token">`, ответ `data.items[].info[].rate.value`
— код `AAA(RU)`, прогноз, признак отзыва, дата пресс-релиза), **Эксперт РА**
(`raexpert.py`) ищет по названию (`POST /database/companies/` с `CSRFToken`), но
рейтинг принимает **только если ИНН в карточке компании совпал** с ИНН эмитента
(название — лишь способ добраться до карточки, см. `domain/names.py`);
`sync.py` берёт живых эмитентов (`is_demo=false`, валидный ИНН по контрольной
сумме), идемпотентно пишет `issuer_ratings` по ключу `(issuer_inn, agency)`
(миграция `0006`), сохраняет сырые ответы в `raw_documents`
(`ratings_acra` — JSON по SHA-256, `ratings_raexpert` — HTML-страницы файлом в
`FileStorage`, чтобы не раздувать JSONB), изолирует ошибки по эмитенту (агентство
— отдельный шаг `sync_runs`: `ratings_acra`, `ratings_raexpert`) и
переиспользует `domain/ratings.py` для нормализации кода и прогноза (шкалы
`AAA(RU)` и `ruAAA` **не переводятся** друг в друга, «отозван» — это флаг, а не
код). Живой прогон `./scripts/dev.ps1 sync-ratings -Limit 0` (11.12.2026):
**15 рейтингов** — 7 от АКРА и 8 от Эксперт РА, повторный прогон даёт те же 15
строк (upsert, не insert); ВТБ `AAA(RU)`/`ruAAA`, ТБанк `AA(RU)`/`ruAA`,
Совкомбанк `AA(RU)`/`ruAA`, ГТЛК `AA-(RU)`/`ruAA-`, АФК «Система»
`A+(RU)`/`ruA+`, МТС Банк `A(RU)`/`ruA`, ОЗОН Капитал `ruA`, АБ «Россия»
`AA(RU)`/`ruAA`; АКРА отдаёт неполную TLS-цепочку, поэтому добавлен
`RATINGS_HTTP_CA_BUNDLE` (`backend/certs/globalsign_gcc_r46_ov_tls_ca_2025.pem`)
— проверка TLS остаётся включённой. Компания без рейтинга в базе агентства —
это «нет данных» (`issuers_without_rating`), а не ошибка. Новых тестов 30
(парсеры на урезанных фикстурах реальных ответов, нормализация домена, upsert и
изоляция ошибок на `dfa_analyzer_test`), всего 394.

## 4.5 Этап 3Б (шаги 2–3): рейтинги в риск-скоринге и UI

Кредитный рейтинг перестал быть «полем из seed»: действующий уровень приходит из
официальных реестров **АКРА** и **Эксперт РА** и влияет на «светофор»
(подробности решений — ADR 0008).

**Домен и скоринг (шаг 2).** `domain/ratings.py` даёт единый **грейд** без
перевода шкал: `rating_grade` `0` (`AAA`) … `21` (`D`), группа качества
`RatingQuality` (`investment_prime` / `investment_mid` / `speculative` /
`distressed`), `best_active_rating` / `worst_active_rating`; отозванный рейтинг
— флаг (`is_withdrawn`), а не код, и в скоринге не участвует. Калибровка
`score_issuer`: для `AA-` и выше сигналы `serial_borrowing` / `dfa_volume_high`
понижаются до `info`, сочетание сигналов даёт `debt_spiral_routine_funding`
(`info`) вместо `debt_spiral_combination` (`high`); добавлены факторы
`rating_outlook_negative` (`medium`), `rating_speculative` (`medium`),
`rating_distressed` (`high`), `rating_investment_grade` (`info`).
`recompute_risks` и `sync_ratings` пересчитывают риски после загрузки рейтингов.

**UI (шаг 3).** Перегенерированы TS-типы из готового `backend/openapi.json`
(`npm run gen:api`, файл контракта не менялся):

- `RatingBadge` (`components/badges.tsx`) — компактный бейдж с раскраской по
  группе качества из API: `investment_prime` — изумрудный, `investment_mid` —
  нейтрально-синий, `speculative` — янтарный, `distressed` — красный;
  отозванный рейтинг — приглушённый, зачёркнутый, с подписью «Отозван»;
- **скринер**: бейдж `issuer_rating` рядом с эмитентом (спокойный `—`, если
  действующего рейтинга нет) — колонки и индексы сортировки не изменились;
- **карточка эмитента** `/issuers/[inn]`: `best_rating` в шапке рядом с уровнем
  риска и блок **«Кредитные рейтинги»** (`components/issuer-ratings.tsx`) —
  агентство, код рейтинга, прогноз (янтарный акцент на «Негативный» /
  «Развивающийся» / «На пересмотре»), дата действия, статус отзыва и ссылка на
  первоисточник; пустой список — компактная плашка «Действующих рейтингов АКРА и
  Эксперт РА не найдено»;
- **рыночная шапка**: `issuers_with_ratings_count` и статусы
  `last_ratings_acra_sync` / `last_ratings_raexpert_sync` в стиле ГИР БО и MOEX;
- фронтенд ничего не пересчитывает: группа качества, лучший рейтинг и уровень
  риска приходят из API.

**Проверки.** `tsc --noEmit` — без ошибок, `npm run lint` — 0 ошибок (1 известное
предупреждение React Compiler про `useReactTable`), `npm run build` — успешно,
`npm run ui:check` — **119/119** (22 новые проверки рейтингов), консоль браузера
чистая.

**Живой срез (11.12.2026).** 15 рейтингов (7 АКРА + 8 Эксперт РА) у **8 из 24**
живых эмитентов: ВТБ `AAA(RU)`/`ruAAA` → `medium`, ГТЛК `AA-(RU)`/`ruAA-` →
`low`, АФК «Система» `A+(RU)` «Негативный» / `ruA+` «Развивающийся» → `medium`
(с фактором `rating_outlook_negative`), Тальвен и Финголд без рейтинга → `high`
(сохранён).

## 4.6 Этап 3Г-2 (шаг 1, backend): три площадки Tier 1 — Уралсиб, ВТБ Капитал Трейдинг, Лайтхаус

По рекомендации §10.5 карты рынка подключены три новых ОИС: `ingestion/ois/uralsib.py`
(список прямых PDF решений на `uralsib.ru/investicii/cfa`; вёрстка печатает
«Решени**e** о выпуске» с латинской `e`, поэтому маркер ищется по тексту с заменой
латинских двойников, а `external_id` выводится из имени файла без хэш-суффикса —
`INTLIZ-D-42`, `URALSIB-D-1`), `ingestion/ois/vtbcapital.py` (PDF + `.zip` решения
`vtbcapital.ru`, коды `VTB11`, `VTBFI7`…`VTBFI9`; **22 `.rar` осознанно
пропускаются** — нет `unrar`, пропуск виден в `raw_payload.documents_skipped`)
и `ingestion/ois/lighthouse.py` (блоки `div.documents-item` `cfa.digital`:
заголовок и русская дата берутся из `h2`, ссылки «Скачать» связываются по номеру
`№ N`, `external_id` — `LIGHTHOUSE-10`). Все три работают через общий
`MarketHttpClient` (TLS включён), `ingestion/html.py`, `ArchiveDocumentConnector`
и штатный снимок каталога «раз в сутки» в `raw_documents`; зарегистрированы слаги
`uralsib`, `vtbcapital`, `lighthouse` (`MarketSource.OIS_*`, `sync-ois --source`,
`dev.ps1 -Source`), миграция БД не потребовалась. Живой прогон
`dev.ps1 sync-ois -Source uralsib,vtbcapital,lighthouse -Limit 15` (11.12.2026):
**Уралсиб — 15 выпусков / 15 PDF**, **ВТБ Капитал Трейдинг — 4 / 4** (3 PDF + 1
`.zip`), **Лайтхаус — 10 / 10** (9 PDF + 1 `.zip`), все 29 файлов в `storage/raw/`
с сигнатурой `%PDF-`; повторный прогон — `скачано 0, переиспользовано 15/4/10`,
дублей в `dfa_issues`/`raw_documents` нет. Выпуски сохранены как
`needs_extraction` (ИНН/ставка/график из HTML не выдумываются) — профили
`extract-pdfs` для новых площадок остаются следующей задачей; добавлены 3
урезанные фикстуры реальных страниц, 23 юнит-теста парсеров и 3 интеграционных
теста идемпотентности/изоляции ошибок (`dfa_analyzer_test`), backend-проверки
(`ruff`, `ruff format --check`, `mypy --strict`, `pytest`) — зелёные, 456 тестов.

## 4.7 Скринер: по умолчанию только действующие выпуски

- ✅ `GET /api/v1/issues` получил query-параметр `only_active: bool = True`:
  при `true` из выборки исключаются погашенные выпуски (`maturity_date` раньше
  сегодняшней даты по Москве), при `false` они возвращаются вместе с флагом
  `is_matured`. Выпуски **без** даты погашения погашенными не считаются — дата
  могла не извлечься из PDF, и скрывать такой выпуск нельзя. Из БД ничего не
  удаляется: погашенный выпуск по-прежнему открывается по прямой ссылке
  `/issues/{id}`, виден в карточке эмитента `/issuers/{inn}` и в скринере с
  `?only_active=false`.
- ✅ `IssueFilters.only_active` (`services/issues.py`) фильтрует в SQL
  (`maturity_date is null or maturity_date >= today`); опорная дата —
  `core.time.moscow_today()`, в тестах подменяется полем `IssueFilters.today`.
- ✅ `is_matured` считается на backend (`domain.calendar.is_matured`) и отдаётся
  в `IssueListItem` и `IssueCardResponse` — UI даты не сравнивает.
- ✅ UI: чекбокс **«Только действующие»** в фильтрах скринера (включён по
  умолчанию), выключение пишет в адрес `?only_active=false` (и читается на SSR);
  в колонке «Погашение» вместо `0 дн.` — спокойный серый бейдж **«Погашен»**,
  строка приглушается (`opacity-70`). В карточке выпуска у погашенного выпуска
  тоже бейдж «Погашен».
- ✅ Тесты: `tests/integration/test_issues_active_filter.py` (`only_active=true`
  по умолчанию, `only_active=false`), `tests/unit/test_issue_maturity.py`
  (`domain.calendar.is_matured`). Миграция БД не понадобилась.

## 4.8 Этап 4А: прямой коннектор «Сбер (Цифровые активы)» (backend)

- ✅ `ingestion/ois/sber.py` — публичный JSON-API витрины `dfa.sber.ru` через
  `MarketHttpClient`: каталог `…/smart-contract/list` **только с валидными**
  query-параметрами (`page/size/status/templateIds/sortBy=SUBSCRIPTION_START_DATE/order=DESC`,
  иначе HTTP 500), шаблон `AddressedICO` (legacy `CouponFixedRate` не тянем),
  статусы по умолчанию `OPEN, CREATED, RELEASED` (`BURNED` — явным аргументом
  `statuses=`, `FAILED` не собирается), таймаут 25 с, пауза 0.3 с и не более
  3 одновременных запросов; карточка `…/smart-contract?smartContractId=`
  запрашивается только когда в элементе каталога нет реквизитов эмитента.
- ✅ PDF «Решения о выпуске» из `multipart/form-data`
  (`smartContractDecisionpdf`/`smartContractDecisionsig`/`response`):
  boundary берётся из `Content-Type`, PDF проверяется по `%PDF-` и сохраняется
  в `FileStorage`/`raw_documents` (идемпотентно по `(source, external_id)`),
  наличие подписи и метаданные `response` фиксируются в `raw_payload`;
  400 `SCIDS_BCH_0002`/`SCIDS_VALIDATION_0006`, 403, битый multipart и
  недоступный файл логируются как пропуск и не роняют прогон.
- ✅ Разбор каталога: эмитент/ИНН из `extra.endorsement.organization`, номинал —
  `attributes.investmentCoefficient` (у корпоративных выпусков не 1 000 ₽),
  объём — `hardcapSum`, дата старта размещения — `subscriptionStartDate`
  (UTC → дата по Москве), дата погашения — `repaymentConditions` (base64 JSON),
  `extra.status` → `SBER_STATUS_MAP`, `extra.type` → тип купона,
  `extra.qualifiedFlag` → `is_qualified_only`; отсутствующие поля не выдумываются.
- ✅ Профиль PDF `extraction/templates/sber.py` (`sber_decision`) и маркер
  детектора «Информационной системе Сбера»/`dfa.sber.ru` (заголовок совпадает
  с Атомайзом): раздел 1 без реквизитов оператора ПАО Сбербанк, «Цена
  приобретения ЦФА Инвесторами…», оба варианта подписи «Срок/Дата выплаты
  Суммы основного долга», ставка «…является фиксированной и составляет N %»,
  таблица Приложения 1 на нескольких страницах с обрывом на Приложении 2/3,
  флоатер «Ключевая ставка Банка России ± N%»; `qualified=None` — круг
  инвесторов приходит из каталога (`qualifiedFlag`), boilerplate про
  «квалифицированных инвесторов» ложного флага не включает.
- ✅ Живой прогон: `sync-ois --source sber --limit 27` — **27 выпусков / 27 PDF**
  (5 OPEN + 7 CREATED + 15 свежих RELEASED, 5 эмитентов, 1 снимок каталога в Raw),
  `extract-pdfs --source sber` — **27/27 `complete`**, 82 `cashflows`, 0 ошибок;
  повторный `sync-ois` — 0 скачиваний, 27 переиспользований, дублей 0
  (после повторного синка нужен штатный повтор `extract-pdfs`, как для всех ОИС).
  Примеры: ООО «СЕРВИС-ИНТЕГРАТОР» (ИНН 7729395092, fixed 18.00%, погашение
  27.12.2027, gross XIRR 19.55%, спред к ОФЗ 496 б.п.), АО «РОСХИМ»
  (ИНН 7716953328, fixed 17.00%, 14.06.2027, XIRR 18.39%, спред 396 б.п.),
  АО «СБЕРБАНК КИБ» (ИНН 7710048970, fixed 14.40%, 12.01.2027, XIRR 15.39%,
  спред 78 б.п.). `GET /api/v1/issues/{id}/simulation` — 10 000 сценариев
  (promised 15.35%, expected 15.14%, PD 0.18%), метрики и риск-скоринг заполнены.
- ✅ Миграция не понадобилась; фикстуры `sber_contract_list.json`,
  `sber_contract_card.json`, `sber_decision_kib.txt`, `sber_decision_split.txt`
  и 25 unit + 1 integration тестов; `ruff`/`mypy`/`pytest` — зелёные.

## 5. Живые данные (срез 2026-12-11)

| Показатель | Значение | Источник |
| --- | --- | --- |
| Ключевая ставка ЦБ РФ | **14,00%** с 27.07.2026 | `cbr.ru/DailyInfoWebServ` (KeyRateXML) |
| История ставки | 11 изменений за ~2 года | там же |
| Кривая ОФЗ (G-curve) | **11 точек** на 10.12.2026 | MOEX ISS `zcyc` |
| Доски MOEX | **3 098** облигаций в выгрузке `TQCB`/`TQOB` | MOEX ISS `boards/.../securities` |
| Облигации MOEX (бенчмарки) | **25 строк** (22 торгуемых + 3 демо «не торгуется») | MOEX ISS |
| Выпуски ЦФА | **75 живых** (Токеон, ЦФА Хаб, СПБ Биржа, ВТБ, Атомайз) + 6 демо = **81** | ОИС |
| Полнота данных ЦФА | **63 `complete`**, **16 `needs_extraction`**, **2 `needs_review`** | каталоги + разбор PDF |
| PDF «Решений о выпуске» | **75** файлов в `./storage` (`raw/ois_*`), 0 повторных скачиваний | ОИС |
| `raw_documents` | 463 снимка (seed 3 + ЦБ + MOEX + каталоги/карточки ОИС + PDF + реестры рейтингов) | — |
| `sync_runs` | `cbr`, `moex`, `metrics`, `ois_*`, `moex_issuer_link`, `pdf_extraction`, `girbo`, `egrul`, `ratings_acra`, `ratings_raexpert` — все `success` | — |
| Отчётность ГИР БО | **18 эмитентов**, **42 годовые строки** | ГИР БО |
| Кредитные рейтинги | **15 рейтингов** (7 АКРА + 8 Эксперт РА) у **8 из 24** живых эмитентов | АКРА, Эксперт РА |
| Риск-профиль эмитентов | `low` 4 / `medium` 17 / `high` 3 (из 24 живых; после калибровки рейтингами) | `domain/scoring.py`, `domain/debt_spiral.py`, `domain/ratings.py` |

Поведение на живых данных:

- демо-облигации (`CHMF02`, `GAZP10`, `NNRK01`), которых нет в актуальной
  выгрузке MOEX, помечены `is_traded = false` и не участвуют в подборе бенчмарка;
- эмитенты ОИС сопоставлены с ИНН из индекса ISS: **5 наименований → 4 эмитента**
  (`АБ «Россия»`, `МТС Банк`, `ГТЛК`, `АФК «Система»`), из них у трёх есть
  торгуемые облигации — премия к MOEX посчитана для 5 живых выпусков;
- флоатеры Токеона пересчитаны по живой ключевой ставке 14,00%:
  `ABROSS1` (КС−0,7%) — 14,1404%, `GTLK3/4/5` (КС+3,5%) — 18,97%, `AFKS4` — 18,39%.
- **разбор 30 PDF (`extract-pdfs`)**: 19 выпусков перешли/остались `complete`
  (у ЦФА Хаб появились номинал, количество, ставка и график из документа),
  11 остались `needs_extraction` (у ОЗОН Капитал нет купонного календаря, у части
  документов Токеона — таблицы периодов), `needs_review` на реальных данных — 0;
- **ИНН из PDF Токеона**: найдены и проверены контрольной суммой 4 новых эмитента —
  ООО «Интегра» (3666141120), ООО ТД «СибЭлектроисточник» (5408227078),
  ООО «Технопром» (7017461443), ПАО «СТГ» (9704168849); ИНН оператора
  (9722023772) и рейтинговых агентств отбрасываются;
- **юридические оговорки**: call-опцион найден в 2 документах (`STG1`, `GTLK4`),
  обеспечение (поручительство) — у 1 выпуска (`YKTC3`), у остальных 29 —
  явное «обеспечение отсутствует»; put-опцион явно исключён в 12 документах
  (Токеон «Специальные условия», ОЗОН Капитал); раздел ответственности
  эмитента найден во всех 30.

Живые выпуски с наибольшей доходностью и G-spread к ОФЗ:

| Выпуск | ОИС | Тип | Gross XIRR | Спред к ОФЗ | Спред к MOEX |
| --- | --- | --- | --- | --- | --- |
| MDB2 | Токеон | fixed 23,92% | 26,7181% | +1 224 б.п. | нет бенчмарка |
| YKTC3 | Токеон | fixed 24,01% | 26,3239% | +1 186 б.п. | нет бенчмарка |
| THPR2 | Токеон | fixed 22,99% | 25,5764% | +1 105 б.п. | нет бенчмарка |
| GTLK3 | Токеон | floater КС+3,5% | 18,9727% | +438 б.п. | −155 б.п. |
| AFKS4 | Токеон | floater КС+3,0% | 18,3900% | +389 б.п. | −903 б.п. |
| ABROSS1 | Токеон | floater КС−0,7% | 14,1404% | −45 б.п. | −39 б.п. |

## 6. Демонстрационные данные (seed)

4 эмитента, **6 выпусков ЦФА** (включая демо-выпуск `MCH-RTF-REVIEW-04` со
статусом `needs_review` и юридическими оговорками), 21 выплата, 3 демо-облигации
MOEX, 3 сырых документа; при пустых таблицах добавляется fallback рынка
(3 точки истории ставки, 11 точек кривой ОФЗ) и пересчитываются метрики.

| Выпуск | Тип | Gross XIRR | Net 13% | Спред к ОФЗ | Спред к MOEX |
| --- | --- | --- | --- | --- | --- |
| SBER-CHMF-DISC-11 | discount | 22,2986% | 19,2719% | +765 б.п. | +612 б.п. |
| MCH-RTF-2026-03 | floater | 19,8231% | 17,0936% | +526 б.п. | нет бенчмарка |
| ATZ-CHMF-CALL-05 | fixed | 19,9024% | 17,2130% | +430 б.п. | +372 б.п. |
| ATZ-NN-01-2026 | fixed | 17,9398% | 15,5239% | +329 б.п. | нет бенчмарка |
| MCH-GAZP-FLOT-02 | floater | 16,7065% | 14,4223% | +187 б.п. | нет бенчмарка |
| MCH-RTF-REVIEW-04 | fixed | — | — | — | — (needs_review, демонстрация ручной проверки) |

## 7. Подключённые источники данных

| Источник | Тип | Статус |
| --- | --- | --- |
| Ключевая ставка ЦБ РФ | SOAP DailyInfo (`KeyRateXML`) | ✅ подключён (этап 2А) |
| MOEX ISS: кривая ОФЗ | JSON `zcyc` | ✅ подключён (этап 2А) |
| MOEX ISS: облигации эмитентов | JSON `securities`, выгрузки досок `TQCB`/`TQOB` | ✅ подключён (2А, матчинг по ИНН — 2Б) |
| MOEX ISS: ИНН эмитентов ОИС | JSON `securities.json?q=` (`emitent_inn`) | ✅ подключён (этап 2Б) |
| **ОИС «Токеон»** | JSON `partnerapi.tokeon.ru/dfa` + PDF решений | ✅ подключён (этап 2Б) |
| **ОИС «ЦФА Хаб»** | JSON `cfahub.ru/api/Emission` + подписанные PDF | ✅ подключён (этап 2Б) |
| Seed-данные (`scripts/seed_data.py`) | ручные реалистичные данные (`is_demo = true`) | ✅ используется |
| **ОИС «СПБ Биржа»** | `ois.spbexchange.ru` — HTML-каталог 154 решений, `.zip` → PDF | ✅ подключён (этап 3А-2) |
| **ОИС «ВТБ»** | `vtb.ru/ir/disclosure/dfa/` — 16 решений в `.zip` → PDF | ✅ подключён (этап 3А-2) |
| **ОИС «Еврофинанс Моснарбанк»** | `efbank.ru/finassets/release_dfa/` — Word + `.sig` | 🔎 разведка 3А-1: Tier 2, следующий шаг 3А-2 |
| ОИС «Атомайз» | `atomyze.ru/oper-docs/releases/` + открытый JSON BFF `gw.atomyze.ru/bff-platform/v1/emissions/public`, zip → PDF | ✅ подключён (этап 3А-4) |
| **ОИС «ВТБ Капитал Трейдинг»** | `vtbcapital.ru/about/information-disclosure/dfa/` — 29 решений (14 PDF + 23 ZIP) | 🔎 разведка 3Г-1: Tier 1, кандидат 3Г-2 |
| **ОИС «Банк Уралсиб»** | `uralsib.ru/investicii/cfa` — 44 решения прямыми PDF | 🔎 разведка 3Г-1: Tier 1, кандидат 3Г-2 |
| **ОИС «Лайтхаус»** | `cfa.digital/disclosure` — 10 решений (9 PDF + 1 ZIP) | 🔎 разведка 3Г-1: Tier 1, кандидат 3Г-2 |
| **ОИС «МРЦ»** | `mrz.ru/company/raskrytie-informatsii-o-platforme-tsfa/` — 2 ZIP с PDF решений | 🔎 разведка 3Г-1: Tier 2, кандидат 3Г-2 |
| НРД / Сбер / А-Токен | НРД — Next.js без публичного реестра; `dfa.sber.ru` — SPA за авторизацией; `alfabank.ru` — WAF 403 | ❌ вне охвата (Tier 3–4) |
| Мастерчейн / Т-Банк / Газпромбанк / СТАТУС / Спутник ЦФА / Волтари | публичного каталога решений нет (маркетинг, правила или JS-SPA) | ❌ вне охвата (Tier 3) |
| Токеник / БКС / Банк Синара / Озон Банк / СПбМТСБ / Мадригал | SPA-стабы, общее раскрытие или 1 решение | ❌ вне охвата (Tier 1-малый / 4) |
| ГИР БО (ФНС) | отчётность эмитентов | ✅ подключён (этап 2Г, шаг 1) |
| ЕГРЮЛ | реквизиты/риски | ⚠️ частично: ИНН по ОГРН (этап 2Г, шаг 1) |

**Разведка 3А-1 (2026-12-10).** Для этапа 3 добавлен переиспользуемый HTML-парсер
`ingestion/html.py` (`extract_document_links` / `extract_text_blocks` /
`detect_spa_markers` + 14 юнит-тестов) и CLI `scripts/recon_ois.py`, который за
1–2 запроса на площадку показывает статус, формат (JSON/HTML/SPA/WAF), число
документов и разбирает один образец PDF. Проверены 7 новых площадок плюс Токеон и
ЦФА Хаб как эталон: **СПБ Биржа** (154 решения, 153 `.zip` + 19 текстовых PDF,
ИНН/ОГРН/ставка внутри), **ВТБ** (16 `.zip`), **Еврофинанс** (12 решений в Word +
`.sig`, рабочий хост `efbank.ru` — основной домен не проходит TLS), **Атомайз**
(реестр публичный, но собирается JS → Tier 3), **НРД** (Next.js + GraphQL без
открытого реестра), **Сбер** (SPA-стаб за Сбер ID) и **А-Токен** (403 WAF).
Карта и план — `docs/ois-connectors.md` §9; в 3А-2 берём СПБ Биржу, ВТБ и Еврофинанс.

**Разведка 3Г-1 (2026-12-11): полный реестр 25 ОИС ЦБ РФ.** Реестр операторов
информационных систем (`cbr.ru/vfs/finmarkets/files/supervision/list_ois.xlsx`,
снимок на 11.12.2026) содержит **25 операторов**: 5 уже подключены (Токеон, ЦФА Хаб,
СПБ Биржа, ВТБ, Атомайз), оставшиеся **20** проверены обновлённым
`scripts.recon_ois` (`--remaining`, 1–2 запроса на площадку, таймаут 15 с, без
ретраев). Найдены четыре площадки с публичными решениями о выпуске: **ВТБ Капитал
Трейдинг** (29 решений: 14 прямых текстовых PDF + 23 ZIP, есть ИНН/ОГРН/ставка/
номинал), **Банк Уралсиб** (44 решения `.pdf` + 44 `.sig`), **Лайтхаус**
(`cfa.digital/disclosure` — 10 решений, PDF 4 стр. со всеми реквизитами) и
**МРЦ** (2 ZIP, внутри — текстовые PDF с ОГРН и ставкой; проверено распаковкой
`ingestion/archive.py`). Остальные: 7 площадок Tier 3 (маркетинг, правила или
JS-SPA — Мастерчейн, НРД, Т-Банк, Газпромбанк, СТАТУС, Спутник ЦФА, Волтари) и
7 Tier 4 (Сбер, А-Токен, Токеник, БКС, Банк Синара, Озон Банк, СПбМТСБ — WAF,
SPA-стабы или 0 публичных выпусков). Скрипт теперь знает все 25 слагов, флаг
`--remaining`, распознаёт формат (`detected_format`) и берёт образец из архива,
если прямого PDF нет; карта рынка и рекомендации — `docs/ois-connectors.md` §10,
в 3Г-2 берём ВТБ Капитал Трейдинг, Уралсиб и Лайтхаус (+ МРЦ как бонус).

**Этап 3А-2 (backend, 2026-12-10).** Добавлены безопасная распаковка архивов
(`ingestion/archive.py`: лимиты `info.file_size`/числа записей, чтение ≤ лимит + 1
байт, отбрасывание `.sig`/`.p7s`/`__MACOSX`, восстановление CP866-имён, выбор
основного PDF среди «изменений»/«приложений»), коннекторы **СПБ Биржа**
(`ingestion/ois/spbexchange.py`) и **ВТБ** (`ingestion/ois/vtb.py`) поверх
`ingestion.html`, общий миксин `ingestion/ois/documents.py` (для `.zip`
сохраняется **распакованный PDF**, а `raw_payload` помнит адрес архива) и фильтр
`--source` / `-Source` в `sync-ois`. Живой прогон
`dev.ps1 sync-ois -Source spbexchange,vtb -Limit 15`: **30 выпусков и 30 PDF**
(15 + 15, все распакованы из `.zip`), снимок HTML-страницы — один файл на площадку
в сутки; повторный прогон даёт `скачано 0, переиспользовано 15` на каждой
площадке, дублей в `dfa_issues`/`raw_documents` нет, выпуски сохранены как
`needs_extraction` с привязанным `document_raw_id` (готовы для `extract-pdfs`).
Тесты: `archive.py` (13), парсеры СПБ Биржи и ВТБ (19), 2 интеграционных теста
идемпотентности; всего **318** backend-тестов, ruff/mypy/format — чисто,
миграция не понадобилась (жёстких `Enum`/`CHECK` на `ois_name`/`source` нет).

**Этап 3А-3 (backend, 2026-12-10).** Детерминированный экстрактор разбит на
модульные профили площадок: `extraction/templates/common.py` (общие хелперы,
базовый конвейер `BaseTermsProfile`, реквизиты эмитента с отсечкой ИНН/ОГРН
**оператора** ОИС, русские даты («03» июня 2026 года), цитаты оговорок),
`templates/cfahub.py`, `templates/tokeon.py` (полное решение + «специальные
условия»), новые `templates/spbexchange.py` и `templates/vtb.py`, а
`extraction/deterministic.py` стал диспетчером (`detect_template` +
`resolve_profile` по `ois_name` с фолбэком на общий профиль). Разобраны реальные
PDF новых площадок: **СПБ Биржа** — 9 из 15 `complete` (фикс 14,25–27 %,
график из таблицы расчётных периодов или единственная выплата в дату
погашения), 5 `needs_extraction` (структурированные выпуски с доходом от
базового актива — числа не выдумываются), 1 `needs_review` (скан без текстового
слоя); **ВТБ** — 15 из 15 `complete` (фикс 14,8–23,4 %, номинал = объём выпуска,
выплата в дату погашения). Найдено 7 эмитентов (Банк ВТБ, АКБФ, УРУС ПЛЮС,
Антерра, Совкомбанк, Финголд, ЗЕТ ГРУП), ИНН ВТБ восстановлен по ОГРН через
ГИР БО, посчитаны XIRR (15,9–28,1 %), НДФЛ-доходность и G-spread к ОФЗ
(132–1 349 б.п.). Перед валидацией условия дополняются недостающими значениями
каталога ОИС (`extraction.service.with_catalog_defaults`), иначе выпуски ВТБ
навсегда оставались бы `needs_extraction` из-за отсутствия даты размещения в
документе. Новые фикстуры реальных решений (`spbexchange_decision_akbf.txt`,
`spbexchange_decision_urus.txt`, `vtb_decision_vtbfi9.txt`) и 16 юнит-тестов
профилей; всего **334** backend-теста, ruff/format/mypy — чисто, миграция не
понадобилась. Повторные прогоны идемпотентны: `--force` даёт `cashflows 0`,
новых эмитентов 0.

**Этап 3А-4 (backend, 2026-12-10).** Подключена пятая живая площадка —
**Атомайз**. Вместо Playwright сработал **Сценарий А**: XHR страницы
`atomyze.ru/oper-docs/releases/` ведёт на открытый BFF-эндпоинт
`gw.atomyze.ru/bff-platform/v1/emissions/public` (363 эмиссии, обязательный
повторяющийся фильтр `status` из 20 значений, `pageSize` до 100), который
отвечает обычному `MarketHttpClient` — `playwright` в зависимости не добавлен.
Новый `ingestion/ois/atomyze.py`: постраничный разбор каталога (`ticker` =
`external_id`, эмитент, дата выпуска из `issuedAt` в UTC → МСК), приоритет
документа `UNITED_EMISSION_DOCUMENT`, скачивание по подписанной ссылке
`/files/<uuid>/stream?h=…`; по этому адресу приходит **zip** с PDF решения и
`.sig`, поэтому `documents.py` научился определять архив **по сигнатуре**
`PK\x03\x04`, а не по расширению. Одноразовый токен в Raw не пишется: добавлен
хук `BaseOisConnector.document_source_url` (стабильный `…/files/<uuid>/stream`),
идемпотентность — по `(ois_name, external_id)`; просроченная ссылка нового
выпуска не роняет шаг. Регистрация: `MarketSource.OIS_ATOMYZE`, слаг `atomyze`
в `sync-ois`/`dev.ps1 -Source`. Живой прогон дважды подряд
`dev.ps1 sync-ois -Source atomyze -Limit 15`: **15 выпусков и 15 PDF** (все
текстовые, 21 стр., ~34 тыс. знаков, ТБАНК/АНТТЕК/ТРИТОН ТРЕЙД), повторный —
`скачано 0, переиспользовано 15`, дублей в `dfa_issues`/`raw_documents` нет,
выпуски `needs_extraction` с `document_raw_id` (готовы для `extract-pdfs`).
Новые фикстура `atomyze_emissions.json` и 13 тестов (12 юнит + интеграционный
идемпотентности), ruff/format/mypy — чисто, миграция не понадобилась.

**Этап 3А-5 (backend, 2026-12-10).** Разбор скачанных PDF Атомайза: профиль
`extraction/templates/atomyze.py` (`atomyze_decision`) вместо общего
`BaseTermsProfile`. Шаблон площадки — «РЕШЕНИЕ О ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ
ФИНАНСОВЫХ АКТИВОВ»: раздел 2 «Сведения об Эмитенте» (**ИНН в таблице нет** —
восстанавливается по ОГРН из ГИР БО), раздел 3 «Сведения об Операторе»
(ООО «АТОМАЙЗ», ОГРН 1207700427714 — отсекается статически **и** по окну вокруг
названия оператора), 4.2 количество, 4.3 номинал, 4.4 «Плановая дата погашения
ЦФА» по-русски, 4.5.2.1 «Процентная ставка – N% годовых» (тире, `19.5`/`13,7`),
таблица процентных периодов, где у первого периода вместо даты начала стоит
«Дата признания выпуска завершенным» (дата его выплаты добавляется отдельно), и
bullet-выплата у однопериодных выпусков («Количество процентных периодов - 1» +
«Выплата Дополнительного дохода – в Дату погашения»). Дата размещения из PDF не
додумывается — её даёт каталог ОИС (`with_catalog_defaults`); структурные
выпуски (золото, курс, индекс) остаются `needs_extraction`. Попутно: в
`deterministic.py` добавлен маркер заголовка, слаг `atomyze` в
`SLUG_TO_OIS_NAME` (без него `extract-pdfs --source atomyze` не работал),
`dev.ps1 extract-pdfs -Source …` теперь прокидывает `--source`, `option_flag`
дочитывает отрицание с начала следующей страницы (заголовок п. 4.9.2 заканчивает
страницу, «Не предусмотрено.» — на следующей, из-за чего выпуск получал
несуществующий call-опцион), а `quote_around` не обрезает цитату короче 150
символов. Живой прогон `dev.ps1 extract-pdfs -Source atomyze` дважды подряд и с
`-Force`: **15 из 15 PDF → `complete`**, 37 строк `cashflows`, повторные прогоны
— `обработано 0` / `cashflows 0`; `sync-issuers` восстановил 2 ИНН по ОГРН
(ООО «АНТТЕК» 7701380579 — риск `low`, ООО «ТРИТОН ТРЕЙД» 1660129411 — `medium`,
по 3 года БФО), `recompute` посчитал метрики (АНТТЕК 19,5 % → XIRR 21,35 %,
+692 б.п. к ОФЗ; ТРИТОН ТРЕЙД 22 % → 24,37 %, +975 б.п.; ТБанк 13–17 % →
13,85–15,76 %, −77…+110 б.п.). Новые фикстуры `atomyze_decision_anttek.txt` и
`atomyze_decision_tbank.txt`, 17 юнит-тестов профиля (всего **364** теста),
ruff/format/mypy — чисто, миграция не понадобилась.


## 8. Результаты автопроверки (2026-12-11)

Backend-строки — по прогону шага 3Б-2, frontend-строки — по прогону шага 3Б-3.

| Проверка | Команда | Результат |
| --- | --- | --- |
| Миграции | `uv run alembic upgrade head` | ✅ `0006` применена (0001 → … → 0006) |
| Дрейф схемы | `uv run alembic check` | ✅ «No new upgrade operations detected» |
| Seed (1-й прогон) | `uv run python -m scripts.seed` | ✅ создан демо-выпуск `needs_review`, метрики 24 |
| Seed (2-й прогон) | то же | ✅ идемпотентно: created 0, счётчики не выросли |
| Разбор PDF (1-й полный) | `./scripts/dev.ps1 extract-pdfs -Limit 0` | ✅ 28 выпусков: 17 `complete`, 11 `needs_extraction`, 20 новых строк `cashflows` |
| Разбор PDF (2-й, `-Force`) | то же + `-Force` | ✅ 30 выпусков, cashflows записано **0**, эмитентов создано **0**, счётчики БД не изменились |
| Живая синхронизация | `./scripts/dev.ps1 sync-market` | ✅ доски 3 098 бумаг, облигации 22 записано / 12 пропущено / 3 помечено неторгуемыми |
| Полный прогон | `./scripts/dev.ps1 check -WithBuild` | ✅ ruff, ruff format, mypy, pytest, tsc, eslint, next build |
| Линтер | `uv run ruff check .` | ✅ All checks passed |
| Формат | `uv run ruff format --check .` | ✅ 113 files already formatted |
| Типы backend | `uv run mypy src tests` | ✅ Success: no issues found in 112 source files |
| Тесты | `uv run pytest` | ✅ **495 passed** (unit + integration, прогон после фикса погашенных выпусков) |
| Типы frontend | `npm run typecheck` | ✅ без ошибок (шаг 3Б-3) |
| ESLint | `npm run lint` | ✅ 0 ошибок (1 известное предупреждение React Compiler про `useReactTable`) |
| Сборка | `npm run build` | ✅ `/`, `/issuers/[inn]`, `/issues/[id]` — dynamic; `/_not-found` — static |
| API live | `GET /health/ready` | ✅ 200, database ok, redis ok |
| API market | `GET /api/v1/meta/market` | ✅ живых 75 / демо 6 / ждут PDF 16 / на проверке 2; эмитентов с рейтингом 8; `ratings_acra`/`ratings_raexpert` — `success` |
| Карточка эмитента | `GET /api/v1/issuers/{inn}` | ✅ 200 с `ratings[]`, `best_rating`, `risk_factors`, `debt_spiral` |
| Карточка выпуска | `GET /api/v1/issues/{id}` | ✅ 200 с метриками, графиком и `legal_terms`; 404 для неизвестного id |
| PDF-документ | `GET /api/v1/issues/{id}/document` | ✅ 200 `application/pdf` для живого выпуска, 404 без документа |
| UI-проверка | `npm run ui:check` | ✅ **130/130** (119 + 10 проверок фильтра «Только действующие» + 1 замечание `volume_mismatch`), консоль браузера без ошибок |

Проверка UI покрывает: рыночную шапку (ставка ЦБ, кривая ОФЗ, счётчики живых/демо/
ждут PDF/на проверке, статусы синхронизаций, **число эмитентов с БФО и время
синхронизации ГИР БО**, **число эмитентов с действующим рейтингом и статусы
`ratings_acra`/`ratings_raexpert`**), переключатель **Все / Живые ОИС / Демо**,
**фильтр «Только действующие»** (по умолчанию погашенные скрыты: `total` 620 из
825, при выключении — `?only_active=false`, бейдж **«Погашен»** вместо `0 дн.` и
приглушённая строка `opacity-70`),
бейджи «Демо», «Ждёт разбора PDF» и «На проверке», индикаторы `Call`/`Put`/`Обеспечение`,
ссылку PDF (`application/pdf` через API) и страницу выпуска ОИС (любой площадки),
**бейдж кредитного рейтинга эмитента в скринере** (`AAA(RU)` и спокойный `—`),
серверную сортировку и пагинацию, фильтры, поиск по кириллице, карточки демо- и
живого эмитента (с бенчмарком Мосбиржи), **«рентген» эмитента на живых данных
ГИР БО** (светофор, структурированные факторы с серьёзностью, долговая спираль с
объёмом активных ЦФА, коэффициенты и YoY, таблица БФО по годам с `—` вместо
нераскрытых строк, карточка банка без БФО), **блок «Кредитные рейтинги»** (АКРА
`AAA(RU)` и Эксперт РА `ruAAA`, дата действия, ссылки на первоисточники,
негативный прогноз «Негативный»/«Развивающийся» у АФК «Система», заглушка
отсутствия рейтингов у Тальвена, `medium` вместо `high` у ВТБ),
**карточку выпуска `/issues/[id]`** (SEO-заголовок, доходности, блок
«Условия и подводные камни из PDF» с цитатой и номером страницы, график выплат,
замечания валидатора для `needs_review`, 404), чистую консоль.

## 9. Особенности окружения (важно для следующих сессий)

1. **TLS Мосбиржи.** `iss.moex.com` отдаёт цепочку УЦ Минцифры («Russian Trusted
   Root CA»), которого нет в `certifi` и в хранилище Windows: без него
| 2026-12-14 | **Этап 6.1 (backend): мульти-источниковый радар скорых размещений ЦФА.** Ревизия статусов 12 коннекторов ОИС: Сбер отдаёт `subscriptionEndDate` (срок сбора заявок) — теперь сохраняется в `dfa_issues.subscription_end_date`; Токеон терял открытые книги (состояние `registered` отфильтровывалось) — добавлено (`status=open`, `dfa_listing_start/end_date`, защита от даты-заглушки `0001-01-01`); ЦФА Хаб `acception` мапится в `open`; МРЦ и Мадригал переводят текстовый статус («В обороте»/«Погашен»/«Сбор заявок») в машинный код; Атомайз публикует только плановый `issuedAt` без статуса; СПБ Биржа, ВТБ, ВТБ Капитал, Уралсиб и Лайтхаус публикуют решения только постфактум. Добавлена таблица `placement_announcements` (миграция 0012; уникальность `(source_name, external_id)`, стадии `open_book`/`scheduled`/`early_announcement`/`confirmed_by_ois`/`expired`, связи с `issuers`/`dfa_issues`), чистый парсер `domain/upcoming.py` (ставка «22,5 % годовых»/«КС + 3%», объём в млн/млрд, сроки сбора «с 27 ноября до 2 декабря» и «20.12.2026–25.12.2026», погашение/срок, «только квалы», площадка, эмитент; отсев дайджестов, обзоров и рекламы; авто-матчинг по ИНН/нормализованному имени/дате/ставке), коннекторы `ingestion/announcements/` (веб-превью `t.me/s/<channel>` и RSS/Atom на stdlib, честная фиксация 403/таймаута/non-RSS в `sync_runs`), `services/upcoming.py` (объединённая лента без дублей, обогащение рейтингом/`risk_score`/G-spread/кэшем аудита, `days_left`/`hours_left`), `GET /api/v1/upcoming` + `POST /api/v1/upcoming/sync`, CLI `scripts.sync_upcoming` (`--source`, `--limit-posts`, `--dry-run`), `openapi.json`, `.env.example` и `.clinerules/02-dev-commands.md`. Живая проверка: `cfa_rf` (20 постов → 2 анонса: Termoland 22,5 % годовых, 270 дней, сбор 27.11–02.12; «Токеон и Гознак готовятся выпустить УЦП»), RSS ЦБ/Интерфакс доступны (0 анонсов — общие новости отсеяны), `GET /upcoming` вернул 21 карточку (15 `open_book`, 5 `scheduled`, 1 `early_announcement`; открытые книги Сбера с дедлайном 14.12.2026 17:30 МСК, Токеон MDB3 до 22.12.2026, ЦФА Хаб `acception`), `sync-upcoming` идемпотентен (повтор: новых 0, обновлено 2). Тесты: юнит-парсер и матчинг, Telegram/RSS на фикстурах, интеграционный `GET /upcoming` (дедупликация, обогащение, фильтры, `counts`, `sources_status`); `ruff`, `ruff format --check`, `mypy`, `pytest` (все зелёные), `alembic check` — без дрейфа. |

   `CERTIFICATE_VERIFY_FAILED` (`self-signed certificate in certificate chain`).
   Решение: PEM в `backend/certs/russian_trusted_root_ca.pem` (в `.gitignore`) +
   `MARKET_HTTP_CA_BUNDLE=backend/certs/russian_trusted_root_ca.pem`.
   `www.cbr.ru` работает со стандартным набором, TLS-проверка **не отключалась**.
2. **`httpx2` → `httpx`.** Пакет `httpx2` (форк) удалён из зависимостей, коннекторы
   используют официальный `httpx`. `starlette.testclient` в установленной версии
   требует `httpx2`, поэтому smoke-тесты API ходят через `httpx.ASGITransport`.
3. **Интеграционные тесты** создают отдельную БД `dfa_analyzer_test`
   (`TEST_POSTGRES_DB`), не трогая dev-данные, и пропускаются без PostgreSQL.
4. **Docker Hub CDN недоступен** из этого окружения: контейнер `postgres:16-alpine`
   поднят из локально доступного образа; `docker compose pull` не выполнять.
5. **`POSTGRES_INITDB_ARGS="--locale=C.UTF-8"`** обязателен для кириллического поиска.
6. **`alembic.ini` — только ASCII** (Alembic читает его в локальной кодировке).
7. **`scripts/dev.ps1` — UTF-8 с BOM** (иначе PowerShell 5.1 ломает кириллицу).
8. **eslint закреплён на `^9`** (`eslint-config-next@16.5.1` несовместим с eslint 10).
9. **PyMuPDF 2.x не даёт полных аннотаций** для mypy: в `pyproject.toml` для
   `pymupdf`/`fitz` включён `follow_imports = "skip"`. Импорт `pymupdf` разрешён
   **только** в `backend/src/extraction/reader.py`. `import fitz` в PyMuPDF 2.x
   выдаёт `FutureWarning` (а в тестах `filterwarnings = ["error"]` — падение),
   поэтому используется `import pymupdf`.
10. **Не редактируйте файлы с кириллицей через PowerShell 5.1** (`Get-Content` +
    `Set-Content`): чтение идёт в cp1251 и кириллица превращается в «кракозябры».
    Правьте через редактор; `scripts/dev.ps1` должен остаться UTF-8 **с BOM**.

## 10. Известные ограничения (технический долг)

| # | Ограничение | Влияние | План |
| --- | --- | --- | --- |
| 1 | Облигации MOEX матчатся по ИНН из поиска ISS (в выгрузке доски ИНН нет) | редкие эмитенты без живого бенчмарка | ЕГРЮЛ/ISIN как второй источник |
| 2 | Живые данные синхронизируются вручную | нет автозапуска | планировщик (APScheduler/ARQ) |
| 3 | `issue_metrics` хранит только срез | нет истории доходностей | история метрик на этапе 3 |
| 4 | 11 живых выпусков остаются `needs_extraction` | доходность не считается | LLM-экстрактор, OCR и правила для ОЗОН Капитал |
| 5 | У выпусков ЦФА Хаб нет ИНН эмитента (в PDF только ОГРН) | нет карточки эмитента и бенчмарка | восстановление ИНН по ОГРН сделано (ЕГРЮЛ), полный прогон — в планировщике |
| 6 | Правила PDF привязаны к двум шаблонам ОИС | новый шаблон требует правки правил | LLM-экстрактор со Structured Outputs (тот же контракт) |
| 7 | Нет OCR для сканов | такой документ уходит в `needs_review` | OCR (Tesseract) на следующем этапе |
| 8 | Нет кэша (Redis только в health-check) | лишние пересчёты | кэш справочников и метрик |
| 9 | `FileStorage` только локальный | не для мультиинстанса | S3/MinIO |
| 10 | Нет аутентификации и rate-limit | внутренний инструмент | OIDC + лимиты на этапе 4 |
| 11 | Нет E2E в CI (`ui:check` вручную) | регрессии UI ловятся позже | Playwright в CI |

## 11. Следующие задачи (этап 3)

Этап **3Б закрыт полностью**: рейтинги АКРА и Эксперт РА загружаются, влияют на
«светофор» и видны в UI. Этап **3А-2 (backend)** закрыт: подключены **СПБ Биржа**
и **ВТБ** (`.zip` → PDF). Этап **3А-4 (backend)** закрыт: подключён **Атомайз**
(открытый JSON-каталог, zip → PDF). Этап **3Г-2 (шаг 1, backend)** закрыт:
подключены **Уралсиб**, **ВТБ Капитал Трейдинг** и **Лайтхаус** — **8 живых ОИС
из 25**. Ближайший шаг — профили `extract-pdfs` для PDF новых площадок (58
документов) и **Еврофинанс Моснарбанк** (`efbank.ru`, Word + `.sig`); карта
площадок — `docs/ois-connectors.md` §9–10.

1. **LLM-экстрактор** со Structured Outputs (`BasePdfExtractor` + `ExtractedPdfResult`):
   добить 16 выпусков без купонного календаря и новые шаблоны площадок.
2. **OCR сканов** (Tesseract) — сейчас такие документы уходят в `needs_review`.
3. **ЕГРЮЛ: реквизиты и суды** — активные иски и статус ЕГРЮЛ (сейчас берётся
   только ИНН по ОГРН), чтобы заполнять `active_lawsuits_sum` из источника.
4. **Планировщик** (APScheduler/ARQ + Redis) и мониторинг пайплайна ОИС/PDF/ГИР БО/
   рейтингов (`ratings_acra`, `ratings_raexpert`).
5. **История метрик** (`issue_metrics_history`) и графики доходности.
6. **Фильтры скринера по факторам риска и рейтингу** (`risk_factors.code`,
   серьёзность, группа качества рейтинга) и алерты.
7. **История рейтинговых действий** (`issuer_rating_events`) и график миграции
   рейтингов агентств.
8. **E2E в CI**: `ui:check` как отдельный job.

## 12. История изменений

| Дата | Изменение |
| --- | --- |
| 2026-12-08 | Этап 1 завершён: инфраструктура, миграция 0001, домен с 66 тестами, API, UI, документация, `.clinerules` |
| 2026-12-09 | Этап 2А завершён: коннекторы ЦБ РФ и MOEX ISS, `issue_metrics` и миграция 0002, SQL-сортировка/пагинация, G-spread к ОФЗ, рыночная шапка UI, 127 тестов, ADR 0004 |
| 2026-12-09 | Этап 2Б (часть 1): живые коннекторы ОИС «Токеон» и «ЦФА Хаб», PDF решений в Raw, миграция 0003, нормализатор с `extraction_status`, матчинг MOEX по ИНН, `sync-ois`, `data_scope`/PDF в API и UI, 187 тестов, 55 UI-проверок, ADR 0005 |
| 2026-12-10 | Этап 2В (часть 1): локальный детерминированный PDF-экстрактор (PyMuPDF) и слой `extraction/`, валидатор условий (`needs_review`), юридические оговорки с цитатами, миграция 0004, `GET /api/v1/issues/{id}`, карточка `/issues/[id]`, `extract-pdfs`, 207 тестов, 74 UI-проверки, ADR 0006 |
| 2026-12-10 | Этап 2Г (шаг 1): коннекторы ГИР БО (`ingestion/girbo.py`) и ЕГРЮЛ (`ingestion/egrul.py`), миграция 0005 (`dfa_issues.issuer_ogrn`, строки баланса 1510/1410/1250/1200/1600, `source`/`fetched_at`, nullable-финансы), `sync-issuers`, восстановлено 15 ИНН по ОГРН, БФО по 8 эмитентам (20 строк), 230 тестов |
| 2026-12-10 | Этап 2Г (шаг 2, backend): `domain/ratios.py` и `domain/debt_spiral.py`, `scoring.score_issuer` («светофор» на БФО), `services/risks.py::recompute_risks` (в `recompute` и `sync-issuers`), карточка эмитента с `financial_ratios`/`risk_factors`/`debt_spiral` и `null` вместо фейковых нулей, `last_girbo_sync` в `/meta/market`, 270 тестов |
| 2026-12-10 | Этап 2Г завершён (шаг 3, frontend): перегенерированы TS-типы, «Рентген эмитента» на `/issuers/[inn]` (светофор + структурированные факторы, долговая спираль, KPI-коэффициенты и YoY, таблица БФО с `—` вместо `null`), индикатор ГИР БО в рыночной шапке, `ui-check` 99/99, ADR 0007 |
| 2026-12-10 | Этап 3А-1 (backend): `ingestion/html.py` (ссылки на документы, текстовые блоки, маркеры SPA/JSON-API; `beautifulsoup4` + `lxml`), `scripts/recon_ois.py` (1–2 запроса на площадку + один образец PDF), разведка 9 ОИС и карта Tier 1–4 в `docs/ois-connectors.md` §9, 14 новых тестов |
| 2026-12-10 | Этап 3А-2 (backend): `ingestion/archive.py` (безопасная распаковка `.zip` → PDF), коннекторы СПБ Биржи и ВТБ (`ingestion/ois/spbexchange.py`, `vtb.py`, миксин `documents.py`), фильтр `sync-ois --source` / `dev.ps1 -Source`, снимок HTML-страницы в Raw файлом, 34 новых теста (318 всего), живой прогон 30 выпусков / 30 PDF из `.zip` |
| 2026-12-10 | Этап 3А-3 (backend): пакет `extraction/templates/` (`common`, `cfahub`, `tokeon`, `spbexchange`, `vtb`) вместо монолитных правил, `deterministic.py` — диспетчер по `ois_name`/шаблону, профили СПБ Биржи и ВТБ по реальным PDF, `extract-pdfs --source`, `with_catalog_defaults` (каталог ОИС дополняет PDF до валидации), 3 фикстуры реальных решений и 16 новых тестов (334 всего); СПБ Биржа 9/15 `complete`, ВТБ 15/15 `complete`, 7 эмитентов, G-spread к ОФЗ 132–1 349 б.п. |
| 2026-12-10 | Этап 3А-4 (backend): коннектор **Атомайз** (`ingestion/ois/atomyze.py`) — Сценарий А: открытый JSON-каталог `gw.atomyze.ru/bff-platform/v1/emissions/public` (без Playwright), постранично, zip-решение по подписанной ссылке распаковывается по сигнатуре `PK\x03\x04` (`documents.py`), стабильный URL без токена (`BaseOisConnector.document_source_url`), `MarketSource.OIS_ATOMYZE` и слаг `atomyze`; живой прогон 15 выпусков / 15 текстовых PDF, повторный — 0 скачиваний, 13 новых тестов |
| 2026-12-10 | Этап 3А-5 (backend): профиль разбора PDF **Атомайза** (`extraction/templates/atomyze.py`), регистрация шаблона/слага `atomyze`, отсечка реквизитов оператора ООО «АТОМАЙЗ», таблица процентных периодов без даты начала первого периода и bullet-выплаты однопериодных выпусков, продолжение отрицания через границу страниц (`option_flag`) и цитаты не короче 150 символов (`quote_around`), `dev.ps1 extract-pdfs -Source`; 15/15 PDF → `complete` (37 `cashflows`, идемпотентно), 2 ИНН восстановлены по ОГРН, 2 фикстуры и 17 тестов (364 всего) |
| 2026-12-11 | Этап 3Б-1 (backend): официальные кредитные рейтинги — пакет `ingestion/ratings/` (АКРА по ИНН через AJAX-поиск реестра, Эксперт РА по названию + обязательная сверка ИНН в карточке), миграция `0006` и таблица `issuer_ratings` (upsert по `(issuer_inn, agency)`), `domain/ratings.py`, CLI `sync_ratings` и `dev.ps1 sync-ratings -Source/-Limit`, `RATINGS_HTTP_CA_BUNDLE` для неполной TLS-цепочки `acra-ratings.ru`; живой прогон — 15 рейтингов (7 АКРА + 8 Эксперт РА), идемпотентно; 3 фикстуры и 30 тестов (394 всего) |
| 2026-12-11 | Этап 3Г-1 (backend): сверен полный реестр ОИС ЦБ РФ `list_ois.xlsx` — **25 операторов** (5 подключены, 20 разведаны), `scripts.recon_ois` расширен до всех 25 слагов (+`--remaining`, `detected_format`, образец PDF из архива через `ingestion/archive.py`, «решение о выпуске» по имени файла с `unquote`), уточнены эвристики WAF/SPA; живой прогон по 20 площадкам нашёл публичные решения у **ВТБ Капитал Трейдинг** (29), **Уралсиб** (44), **Лайтхаус** (10) и **МРЦ** (2 ZIP); карта рынка Tier 1–4 и рекомендация 3Г-2 — `docs/ois-connectors.md` §10, 16 новых тестов (429 всего) |
| 2026-12-11 | Этап 3Б-2 (backend): рейтинги в риск-скоринге — грейдирование `domain/ratings.py` (`rating_grade` 0..21, `RatingQuality`: `investment_prime`/`investment_mid`/`speculative`/`distressed`, `best_active_rating`/`worst_active_rating`, отозванный рейтинг не действующий), `IssuerProfile.ratings` и калибровка «светофора» (для `AA-` и выше `serial_borrowing`/`dfa_volume_high` → `info`, сочетание сигналов → `debt_spiral_routine_funding` вместо `high`; новые факторы `rating_outlook_negative`/`rating_speculative`/`rating_distressed`/`rating_investment_grade`), `recompute_risks` и `sync_ratings` пересчитывают риски после загрузки; API: `ratings[]` + `best_rating` в карточке эмитента, `issuer_rating` в скринере, `issuers_with_ratings_count` и статусы `ratings_acra`/`ratings_raexpert` в `/meta/market`; живой `recompute` — ВТБ и ТБанк `high`→`medium`, ГТЛК `medium`→`low`, АФК «Система» `medium` (+ негативный прогноз), Тальвен/Финголд остались `high`; 19 новых тестов (413 всего) |


| 2026-12-11 | Этап 3Б-3 (frontend): перегенерированы TS-типы из готового `backend/openapi.json` (`openapi.json` не менялся), `RatingBadge` с раскраской по группе качества и приглушённым «Отозван», бейдж `issuer_rating` в скринере (спокойный `—` без рейтинга), блок «Кредитные рейтинги» и `best_rating` в шапке карточки эмитента (прогноз с янтарным акцентом, дата действия, отзыв, ссылка на первоисточник, заглушка при пустом списке), индикатор `issuers_with_ratings_count` и статусы `ratings_acra`/`ratings_raexpert` в рыночной шапке; `ui:check` 119/119 (22 новые проверки по ВТБ, АФК «Система», Тальвену и шапке), `tsc`/`eslint`/`next build` — зелёные; ADR 0008 |
| 2026-12-11 | Этап 3Г-2 (шаг 1, backend): коннекторы **Банк Уралсиб** (`ois/uralsib.py`, прямые PDF, латинская `e` в «Решениe», `external_id` из имени файла без хэш-суффикса), **ВТБ Капитал Трейдинг** (`ois/vtbcapital.py`, PDF + `.zip`, 22 `.rar` пропускаются и видны в `documents_skipped`) и **Лайтхаус** (`ois/lighthouse.py`, заголовок+русская дата из `h2`, связь по `№ N`); слаги `uralsib`/`vtbcapital`/`lighthouse` в `MarketSource`, `sync-ois --source` и `dev.ps1 -Source`, без миграции БД; живой прогон дважды — Уралсиб 15/15, ВТБ Капитал Трейдинг 4/4, Лайтхаус 10/10 PDF (`%PDF-` в `storage/raw/`), повтор — 0 скачиваний, дублей нет; 3 фикстуры + 26 тестов (456 всего) |
| 2026-12-11 | Этап 3Г-3 (backend): профили разбора реальных PDF трёх площадок 3Г-2 — `extraction/templates/uralsib.py` (`uralsib_decision`: реквизиты оператора ПАО «БАНК УРАЛСИБ» отсекаются, кроме случая «эмитент — сам банк»; ОГРН эмитента и ИНН из ГИР БО; номинал/максимальное количество/ставка текстом «Процентная ставка Процентного периода составляет – 14,7 %» или из таблицы «ГРАФИК ВЫПЛАТЫ ПРОЦЕНТНОГО ДОХОДА» (37 периодов, ставка в колонке «СТАВКА В % ГОДОВЫХ»), bullet при одном периоде, разделы 6/8 как `collateral`/`default_terms`), `vtbcapital.py` (`vtbcapital_decision`: тот же макет, что у ОИС «ВТБ», площадка выбирается по каталогу, добавлена подпись «Дата начала приема Заявок» и `with_catalog_defaults` как фолбэк), `lighthouse.py` (`lighthouse_decision`: мультиэмитентная площадка, отсечка ИНН/ОГРН ООО «Лайтхаус», флоатер «увеличенной на 0,2 % годовых Ключевой ставки», эквивалентная ставка ACT/365 из суммы к погашению 1.3.1, срок/дата погашения из 1.3.2/1.3.4, честный отказ для валютных (юани) и нестандартных решений); слаг-маппинг `uralsib`/`vtbcapital`/`lighthouse` для `extract-pdfs --source`; живой прогон `extract-pdfs` дважды + `-Force` — 29 выпусков (Уралсиб 15/15, ВТБ Капитал Трейдинг 4/4, Лайтхаус 7 complete + 3 `needs_extraction`), 194 `cashflows`, повтор — 0 новых строк (идемпотентно), `sync-issuers` восстановил ИНН по ОГРН (Интерлизинг 7802131219, СОЮЗ Лизинг 7707638440, Рейл ТМ 9704097073, НТС «Градиент» 7720125736), `sync-ratings` подтянул ruA Эксперт РА для Интерлизинга и ruAA для ВТБ Факторинга; 5 фикстур + 21 тест (477 всего) |
| 2026-12-11 | Этап 3Г-4 (backend): последние точечные площадки реестра ЦБ подключены штатными коннекторами — **МРЦ** (`ois/mrz.py`, слаг `mrz`: таблица раскрытия 47 строк, решения в `.zip`, `external_id` через транслит имени архива `Элемент_Лизинг.zip` → `MRZ-ELEMENT-LIZING`, архив с Word вместо PDF пропускается как `ois_document_skipped`) и **Мадригал ОИС** (`ois/madrigal.py`, слаг `madrigal`: таблица раскрытия + прямой PDF 8.5 МБ, код выпуска из первой ячейки `msb-ML-052026-00001`); общий помощник `ingestion/html.extract_table_rows` (`TableRow` — ячейки + ссылки строки) вместо парсинга «плоского» списка ссылок, `MarketSource.OIS_MRZ`/`OIS_MADRIGAL`, `SOURCE_OIS_*` в `ingestion/raw.py`, слаги в `CONNECTOR_TYPES`, `sync-ois` и `dev.ps1 -Source`; массовый прогон `sync-ois -Limit 0` по 10 подключённым ОИС, затем `extract-pdfs -Limit 0`, `sync-issuers -Limit 0`, `sync-ratings -Limit 0` и `recompute`; итог в БД — **825 выпусков** (411 `complete`, 379 `needs_extraction`, 35 `needs_review`) в 12 источниках, 1 963 `cashflows`, 411 метрик, 118 эмитентов, 269 строк БФО, 40 рейтингов, риски `low`/`medium`/`high` = 23/52/43, дублей 0; 2 фикстуры + 14 новых тестов (491 всего) |
| 2026-12-11 | **Шаг 3В-1 (backend)**: движок Монте-Карло на 10 000 сценариев — `domain/monte_carlo.py` (однофакторная модель Мертона `A = √ρ·Z_macro + √(1−ρ)·ε`, ρ = 0.20; траектория ключевой ставки как процесс Орнштейна—Уленбека с волатильностью 2.5 п.п. и отрицательной корреляцией с макро-фактором; потеря при дефолте = неполученные купоны после `τ ~ U(0.1T, T)` + recovery из Beta-распределения с центром 50% при обеспечении и 20% без него; call-опцион при падении ставки ниже купона более чем на 200 б.п. с реинвестированием остатка по ставке −2 п.п.), прозрачная калибровка годовой PD (`rating_anchor` по таблице грейдов 0..21 с лог-интерполяцией ступеней `+/-`, `AAA` 0.05% → `D` 90%, негативный прогноз ×1.35; `financials_anchor` — база непубличного заёмщика 3.50% с детерминированными множителями по коэффициентам ГИР БО: отрицательный капитал ×2.2, долг/выручка > 3 ×1.6, долг/капитал > 4 ×1.4, покрытие денег < 20% ×1.3, убыток ×1.35, падение выручки ×1.25, сильный баланс ×0.65, clamp `[0.05%, 95%]`; `sme_baseline` 5.00% без данных эмитента), каждый сработавший фактор — в `drivers` (`code`/`label`/`impact`); стресс-тест `key_rate_shift_bps` (−1000..1000) и `revenue_shock_pct` (−80..50) сдвигает PD; результат — `expected/median/p10/p90/VaR95 XIRR`, `default_probability_pct`, `call_probability_pct`, `assumed_annual_pd_pct`, `assumed_recovery_rate_pct`, `pd_anchor_source` и гистограмма из 14 корзин (сумма `count` = `n_simulations`), все проценты — `Decimal` (2 знака), `numpy` изолирован строго в этом модуле (бухгалтерия и XIRR остального домена остались на `Decimal`), 10 000 сценариев — 0.05 с; сервис `services/simulation.py::simulate_issue` (выпуск + метрики + эмитент + рейтинги + БФО ГИР БО + оговорки `legal_terms` + ключевая ставка ЦБ; `422` с машинным кодом `extraction_incomplete`/`maturity_date_missing`/`issue_matured`/`promised_yield_missing`/`key_rate_unavailable`, `404` — выпуск не найден, данные не выдумываются) и `GET /api/v1/issues/{issue_id}/simulation` с query-параметрами `key_rate_shift_bps`/`revenue_shock_pct`/`n_simulations`, `openapi.json` перегенерирован; живая проверка на dev-БД (64 действующих выпуска с горизонтом ≥ 180 дней): ТБанк `AA(RU)` — promised 15.76% / expected 15.62% / VaR95 15.76% / PD 0.24% (`credit_rating`), ООО «Пиццамейкер Щекино» `high` без рейтинга — promised 23.00% / expected 14.81% / VaR95 −60.41% / PD 9.98% (`girbo_financials`, драйверы `negative_equity`, `debt_to_revenue_critical`, `net_loss`, `collateral`); 9 юнит-тестов движка + 4 интеграционных теста API (508 всего), миграций БД нет |
| 2026-12-12 | **Шаг 3В-2 (frontend)**: перегенерированы TS-типы из готового `backend/openapi.json` (сам `openapi.json` не менялся), в `lib/api.ts` — `fetchIssueSimulation(issueId, {keyRateShiftBps, revenueShockPct})` с мягкой обработкой `422` (`{unavailable, code, message}` вместо исключения, страница не падает); на `/issues/[id]` после параметров и графика выплат — клиентский блок «Симуляция Монте-Карло (10 000 сценариев)»: 4 карточки (ожидаемая доходность рядом с обещанной и медианой, вероятность дефолта за срок выпуска, VaR 95% с красным/янтарным акцентом при уходе в минус, источник якоря PD `credit_rating`/`girbo_financials`/`sme_baseline` и recovery rate), слайдеры стресс-теста ставки (−500…+500 б.п., шаг 100) и выручки (−50…+20%, шаг 5%) с debounce 300 мс и кнопкой «Сбросить стресс-тест», SVG-гистограмма 14 корзин с подписями `bin_start…bin_end`, долями сценариев и цветовым разделением отрицательных/положительных доходностей, список драйверов риска с меткой по `impact`, компактная плашка недоступности с причиной из API без выдуманных цифр и графиков; `ui:check` 150/150 (24 новые проверки симуляции, стресс-теста и `422`-плашки), `tsc`/`eslint`/`next build` — зелёные; backend не менялся |
| 2026-12-12 | **Шаг 3В-3 (backend)**: аналитические отчёты по выпускам на локальной LLM — `domain/analyst.py` (чистый домен: `AnalystFacts` — компактный снимок выпуска, эмитента, действующего рейтинга, мультипликаторов ГИР БО, оговорок PDF и симуляции; канонический JSON + SHA-256 `compute_facts_hash`; строгая схема `AnalystReportContent` — `verdict` attractive/neutral/cautious/high_risk, `verdict_label`, `summary`, 1–5 `pros`, 0–5 `red_flags`, 2–4 `checklist`; `parse_llm_report` вырезает ```json-обёртки, нормализует и валидирует поля; детерминированный `build_fallback_report` прямо называет отсутствие рейтинга, БФО и симуляции), `services/analyst.py` (сборка фактов из БД + `simulate_issue`; клиент Ollama `GET /api/tags` с автоопределением модели при пустом `OLLAMA_MODEL` — пропуск embed/nomic-embed/bge и coder-моделей при наличии альтернативы; `POST /api/chat` с `format=json`, `stream=false`, temperature 0.2, num_ctx 4096; любая ошибка сети/JSON → fallback), миграция `0007` и таблица `issue_reports` (`issue_id` FK CASCADE, `input_hash`, `prompt_version=v1`, `source` ollama/fallback, `model_name`, `report_json` JSONB, `generation_ms`, `created_at`; UNIQUE `(issue_id, input_hash, prompt_version)` + индексы `(issue_id)` и `(issue_id, created_at)`), настройки `OLLAMA_BASE_URL` / `OLLAMA_MODEL` / `OLLAMA_TIMEOUT_SEC`, эндпоинты `GET /api/v1/issues/{issue_id}/report` — **только чтение кэша** без вызова модели (`status=missing|ready`, `report=null` при отсутствии, актуальный `input_hash`, `is_stale` при расхождении фактов, `cached`, `fallback_reason`) и `POST /api/v1/issues/{issue_id}/report/generate` (query `force`, `use_llm` — актуальный отчёт из кэша, upsert-перезапись `report_json`/`model_name`/`generation_ms`/`created_at` при `force=true`, детерминированный fallback с причиной и **без записи в БД** при сбое Ollama); в `issue_reports` кэшируются только успешные ответы Ollama (старые `fallback`-записи удалены из dev-БД), CLI `scripts.issue_reports` (`--limit`, `--force`, `--no-llm`, `--all-statuses`); `openapi.json` перегенерирован; миграция применена, `alembic check` — без дрейфа; живой прогон на dev-БД (issue #12, Токеон «ГТЛК-5»): `GET /report` → `status=missing` → `POST /report/generate` → `source=ollama`, модель `qwen2.5:3b`, `generation_ms=18619` → повторный `GET /report` → `status=ready`, `cached=true`, `is_stale=false` без вызова модели, `#999999` → 404 на обоих эндпоинтах; 13 интеграционных тестов отчётов (542 всего), ruff/format/mypy зелёные |
| 2026-12-12 | **Шаг 3В-4 (frontend)**: перегенерированы TS-типы из готового `backend/openapi.json` (`openapi.json` не менялся), в `lib/api.ts` — `fetchIssueReport(issueId)` (только чтение кэша) и `generateIssueReport(issueId, {force, useLlm})` без клиентского таймаута (локальная Ollama отвечает 20–90 с); на `/issues/[id]` после симуляции Монте-Карло — клиентский блок «Аналитический отчёт (ИИ)» (`analyst-report-panel.tsx`): при открытии только `GET /report` (LLM не запускается автоматически), состояние `missing` с пояснением про однократную генерацию и кэш в БД и кнопками «Сгенерировать ИИ-отчёт» / «Быстрый разбор без LLM», pending-индикатор с блокировкой кнопок, готовый отчёт с цветным бейджем вердикта (`attractive`/`neutral`/`cautious`/`high_risk`), янтарной плашкой `is_stale` («Обновить отчёт»), информационной плашкой fallback с `fallback_reason` и кнопкой «Сгенерировать через LLM», резюме, списками pros / red_flags (заглушка «Явных красных флагов не выявлено») / checklist, футером (`Ollama · model` или «Алгоритмический разбор», «Из кэша» / «Сгенерировано сейчас», время генерации, дата ru-RU, «Перегенерировать») и `disclaimer`, аккуратным сообщением об ошибке сети/5xx с кнопкой повтора; `ui:check` 173/173 (23 новые проверки: missing → клик «Быстрый разбор без LLM» и сверка вердикта/резюме/списков/причины/disclaimer с API, а также кэшированный выпуск #12 `GTLK5` с меткой «Из кэша»), `tsc`/`eslint`/`next build` — зелёные; backend не менялся |
| 2026-12-13 | **Этап 4Б (backend)**: коннектор **«А-Токен» (Альфа-Банк)** (`ingestion/ois/atoken.py`, слаг `atoken`, `MarketSource.OIS_ATOKEN`) — discovery ссылок из публичной HTML-ленты `https://t.me/s/cfa_rf` (посты `.tgme_widget_message`, `data-post`, `<time>`, блок «А-Токен»; пагинация `?before=<min_post_id>`, до 8 страниц с ранней остановкой), скачивание ZIP/PDF с `alfabank.servicecdn.ru` (семафор на 3 загрузки, лимит ZIP 64 МБ), распаковка PDF (`ingestion.archive`, CP866/UTF-8 имена) с фиксацией `.sig`/`.sgn` в `raw_payload` и метаданными discovery (`telegram_post_url/date`, фрагмент поста, `document_url`); детерминированный `external_id` из имени `reshenie_<КОД>_<дата>` или хэш URL, идемпотентность (повторный прогон — 0 скачиваний); профиль PDF `extraction/templates/atoken.py` (`atoken_decision`: реквизиты строго из раздела 2.1 — ИНН Альфа-Банка не отсекается, когда банк сам эмитент, блок оператора 2.2 обрезается; цена 2.4, hardcap 2.6, дата размещения 2.7, фикс-ставка и флоатер «ДД% = ∑КС/T + спред», таблица расчётных периодов с датами «г.», call/put «по усмотрению Эмитента / инициативе Пользователя»), маркер детектора, слаги в `sync-ois`/`extract-pdfs`; живой прогон: 18 уникальных ссылок в ленте → 15 ZIP скачано (8–33 МБ), `extract-pdfs` 13 `complete` / 2 `needs_extraction` (Термолэнд — амортизация частями, KHD — благотворительное погашение 0,01 ₽ без купона; причины в `extraction_notes`), XIRR 14.93–15.96% (спред к ОФЗ), `/simulation` 200 OK (АЛРОСА, 2000 сценариев, promised 15.96%), повторный `sync-ois` — 0 скачиваний и сохранение `complete`-статусов (общий фикс `ingestion/ois/sync.py`: каталог без чисел больше не обнуляет извлечённые из PDF поля и график); миграция не понадобилась; 3 фикстуры PDF + HTML-лента, 24 новых теста |
| 2026-12-13 | **Этап 4А (backend)**: прямой коннектор **«Сбер (Цифровые активы)»** (`ingestion/ois/sber.py`, слаг `sber`, `MarketSource.OIS_SBER`) — внутренний JSON-API `dfa.sber.ru` (list только с валидными параметрами, шаблон `AddressedICO`, статусы `OPEN, CREATED, RELEASED`, `BURNED` опционально; карточка только при отсутствии реквизитов; PDF решения из `multipart/form-data` с проверкой `%PDF-`, фиксацией `.sig` в метаданных и идемпотентным сохранением в FileStorage; 400 `SCIDS_BCH_0002`/`SCIDS_VALIDATION_0006`/403 — пропуск без ретраев), профиль PDF `extraction/templates/sber.py` (`sber_decision`: реквизиты эмитента без оператора ПАО Сбербанк, обе подписи «Срок/Дата выплаты Суммы основного долга», ставка «…фиксированной и составляет N %», таблица Приложения 1 через страницы с обрывом на Приложении 2/3, флоатер «Ключевая ставка Банка России ± N%», `qualified=None`), маркер детектора Сбера (отличает от Атомайза с тем же заголовком), слаг в `sync-ois`/`extract-pdfs --source`; живой прогон — 27 выпусков / 27 PDF (5 эмитентов), `extract-pdfs` 27/27 `complete`, 82 `cashflows`, повторный `sync-ois` — 0 скачиваний и 0 дублей, примеры XIRR 15.39–19.55% (спред к ОФЗ 78–511 б.п.), симуляция 10 000 сценариев и риск-скоринг заполнены; миграция не понадобилась, 4 фикстуры + 26 тестов |





| 2026-12-13 | **Этап 4В (backend)**: управляемая отсечка по датам `--since YYYY-MM-DD` в `sync-ois`/`sber`/`atoken` (`supports_since`; у Сбера `CREATED`/`OPEN` забираются целиком, `RELEASED` останавливает пагинацию на `subscriptionStartDate < since`, PDF погашенных до `since` не скачивается; у А-Токена лента листается до 40 страниц и стопорится на `telegram_post_date < since`, ZIP старше `since` не качаются, сохранённые переиспользуются); сохранён нормализованный статус выпуска (`dfa_issues.status`, миграция 0008) и добавлены параметры `GET /api/v1/issues` `placement_from/to`, `maturity_from/to`, `lifecycle=all\|active\|upcoming\|matured` + сортировка по `placement_date`; проверено восстановление ИНН по ОГРН (`sync-issuers`: 24/24 А-Токен-эмитента получили ИНН); живой прогон Сбера (471 выпуск, 435 PDF → 430 `complete`, 1016 cashflows) и А-Токена (68 документов, 51 ZIP, лента до 2026-05-28); обогащение — 122 эмитента с БФО ГИР БО, 32 с действующим рейтингом, 890 метрик; контроль: `lifecycle=upcoming` = 21 (Атомайз 9, Сбер 12), симуляция АЛРОСА (AAA(RU), `pd_anchor_source=credit_rating`, PD 0.04%) и Сбербанк-КИБ (ruAAA, PD 0.00%) |
| 2026-12-13 | **Этап 5.1 (backend)**: риски v2 + рыночный G-spread MOEX + LLM `qwen2.5:14b`. Скоринг больше не штрафует за сам факт частых выпусков: серийность/объём ЦФА — `info`, если у эмитента инвестиционный рейтинг (`BBB-` и выше) или сильное покрытие долга; штраф включается только в связке «частые выпуски + нет инвестрейтинга + (высокая доля краткосрочного долга / низкое покрытие деньгами / рост стоимости новых выпусков / нет ликвидного бенчмарка)». Добавлены кредитные коэффициенты ГИР БО: покрытие процентов (`EBIT / проценты к уплате`: `<1.5` — medium, `<1.0` — high), доля краткосрочного долга, нагрузка дебиторкой (доля к выручке > 50% и опережение роста выручки > 30 п.п.); выжимка ГИР БО расширена nullable-строками 2330/2300/1230 (миграция 0009). Рыночный барометр: `domain/market_risk.py` (медианный G-spread ликвидных облигаций эмитента к интерполированной кривой ОФЗ), `services/market_risk.py` материализует `issuers.moex_bond_gspread_bps/count/updated_at` (в `recompute` и шаге METRICS `sync-market`), в скоринге `>=600 б.п.` — medium, `>=1000 б.п.` — high; в Монте-Карло рыночный стресс повышает PD (×1.25/×1.5) с демпфированием 40% для рейтингов `AA-`/`AAA`, чтобы не ломать рейтинговый якорь. `AnalystFacts` получил новые коэффициенты и G-spread (промпт `v2`, старые отчёты помечаются `is_stale`), API-карточка эмитента — `moex_bond_gspread_bps/count/updated_at`, `interest_coverage`, `receivables_*`; `openapi.json` перегенерирован. Живой прогон на dev-БД: G-spread рассчитан у 4 эмитентов с облигациями (АФК «Система» 952 б.п. → medium, ГТЛК 403, Северсталь 107), `sync-issuers -Limit 30` заполнил 60 строк процентов к уплате и 70 строк дебиторки, на реальных данных сработали `interest_coverage_critical`/`receivables_high` (АО «Русский Холодъ» — high), `receivables_growth_outpacing_revenue` и `interest_coverage_low` (ООО «Железно Финанс»), серийность у Сбербанк КИБ/ВТБ/ОЗОН/Совкомбанка переведена в `info` (`debt_spiral_routine_funding`); `ruff`/`mypy`/`pytest`/`alembic check` — зелёные |
| 2026-12-13 | **Этап 5.2 (backend) + фикс отчёта v2**: `verdict_label` больше не берётся из ответа LLM — заголовок детерминированно формируется по `verdict` (`domain.analyst.verdict_label_for`), поэтому противоречие «attractive + высокий риск» не попадает в кэш/API; промпт отчёта поднят до **v3** (`PROMPT_VERSION`) с явным разделением дебиторской задолженности (`receivables_*` — оборачиваемость и расчёты с покупателями, **не** долговая нагрузка/кредитный долг) и запретом чисел вне `AnalystFacts` (старые отчёты помечаются `is_stale`). ИИ-аудит свежих отчётов эмитента: `domain/audit.py` — детерминированная вырезка целевых разделов (аудиторское заключение/going concern, кредиты и ковенанты, связанные стороны, поручительства и условные обязательства, события после отчётной даты; лимиты фрагментов и общего контекста), строгая схема ответа (`risk_level low/medium/high/unknown`, `summary`, `red_flags` с `quote`/`source_section`/`page`, заметки) со сверкой каждой цитаты по тексту (`quote_verified=false` + явная пометка, если цитата придумана) и детерминированный fallback; `services/audit.py` — конвейер «источник → вырезка → Ollama → кэш», источники: локальный PDF/текст, `girbo_excerpt` из уже загруженной БФО ГИР БО, PDF-ссылки из снимка ГИР БО; кэш `issuer_audits` по `(issuer_id, source_doc_hash, prompt_version)` (миграция **0010**, FK CASCADE, индексы `(issuer_id)` и `(issuer_id, created_at)`), fallback не кэшируется; `ingestion/disclosure.py` — толерантная проверка e-disclosure по ИНН с честной фиксацией недоступности (JS-челлендж/капча/403) в `raw_documents`, без обхода защиты; API `GET /api/v1/issuers/{issuer_id}/audit` (только кэш, `status`, `is_stale`, `sources[]`, `disclosure`) и `POST .../audit/generate` (`force`, `use_llm`, `raw_document_id`, 422 с машинным кодом), `openapi.json` перегенерирован; CLI `scripts.audit_issuers` (`--issuer`, `--pdf`, `--period`, `--disclosure`, `--girbo-pdf`, `--from-girbo-excerpt`, `--force`, `--no-llm`). Живой прогон на dev-БД: e-disclosure вернул `403 Forbidden` (снимок сохранён, `available=false`), для ПАО «СТГ» (9704168849) и ООО «ИНТЕГРА» (3666141120) собраны выписки ГИР БО, `qwen2.5:14b` оценил риск `medium`, фрагменты `audit_opinion`+`debt`, цитаты проверены (`generation_ms` 146 224 и 91 558), повторный прогон — `cached=true`, чтение 39 мс, без вызова Ollama, live REST отдаёт тот же аудит; `ruff`/`format`/`mypy`/`pytest` (650 passed)/`alembic check` — зелёные |

| 2026-12-13 | **Этап 5.3 (frontend)**: перегенерированы TS-типы клиента из актуального `backend/openapi.json` — новые query-параметры `GET /api/v1/issues` (`placement_from/to`, `maturity_from/to`, `lifecycle`), поля эмитента (`moex_bond_gspread_bps/count/updated_at`, `interest_coverage`, `receivables_*`) и строгие типы `IssuerAuditResponse`/`IssuerAuditFlagItem` без `any`. В контракт `IssuerCardResponse` добавлено одно аддитивное поле `issuer_id` (единственная разрешённая правка backend: схема + presenter), чтобы блок ИИ-аудита мог обращаться к `GET/POST /api/v1/issuers/{issuer_id}/audit`; `openapi.json` и `openapi.d.ts` перегенерированы. Главная витрина: сегментированный переключатель жизненного цикла **«Будущие и открытые» (с бейджем количества) / «Действующие» / «Погашенные» / «Все»**, сворачиваемая панель «Даты и параметры» (`placement_from/to`, `maturity_from/to`), серверная сортировка по `placement_date` (свежие сверху) и `maturity_date` (ближайшие сверху), пресет **«Крупные и интересные»** (upcoming + доступно неквалам + сортировка по дате размещения, повторный клик снимает), короткие бейджи площадок («Сбер», «А-Токен») в фильтре и таблице, русские подписи статусов выпуска (`open`/`created`/`released`/`burned`), `tabular-nums` и единый формат дат. Карточка эмитента: блок **рыночного G-spread MOEX** (значение в б.п., число облигаций в медиане, дата обновления; подсветка `<600` / `600–999` / `≥1000` б.п.), коэффициенты **покрытие процентов** (`2,45x`, стресс `<1.0x`, предупреждение `<1.5x`) и **дебиторка/выручка + динамика** с явной пометкой «оборачиваемость, а не кредитный долг»; `null` везде как `—`, бейдж `verdict_label` в ИИ-отчёте по выпуску выровнен по `verdict` и не ломается на длинных формулировках. Новый блок **«ИИ-аудит отчётности эмитента»** на `/issuers/[inn]`: при открытии только `GET` (кэш, без Ollama), статус (`ready`/`missing`/`is_stale`) и уровень риска (`low`/`medium`/`high`/`unknown`), метка «Из кэша»/время генерации, `summary` и заметки по аудиторскому заключению/связанным сторонам/поручительствам, `red_flags` с цитатой, разделом/страницей и бейджами сверки **«Цитата подтверждена» / «Неточное совпадение»**, компактная строка `sources[]` и `disclosure` («e-disclosure недоступен: 403; аудит по выписке ГИР БО»), кнопки «Запустить/Обновить аудит» → `POST …/audit/generate` с честным индикатором «обычно 1–2 минуты» без короткого таймаута и понятной обработкой `422`. Тесты: Vitest + Testing Library (`vitest.config.ts`, 21 тест — `buildIssuesQuery` (lifecycle/даты/сортировка), `formatCoverage`/`oisShortLabel`/`issueStatusLabel`, переключение lifecycle и дат в `Screener`, G-spread и кредитные коэффициенты, блок аудита с кэшем, `quote_verified true/false`, запуском и `422`), `npm test` 21/21, `ui:check` **185/185** (новые проверки радара, дат, пресета, G-spread и аудита), `eslint` (0 ошибок), `tsc --noEmit` и `next build` — зелёные; `ruff`/`ruff format`/`mypy` для аддитивной правки — зелёные |
| 2026-12-13 | **Этап 5.4 (backend): досье эмитента и ИИ-анализ на полном досье.** Детектор v3 записывает рефинансирование встык, серийность, рост ставки и объём ЦФА как наблюдаемые факты с параметрами (`params`) и не поднимает риск эмитенту с инвестиционным рейтингом, сильным покрытием или крупным здоровым бизнесом; штраф остаётся только при подтверждённом давлении рефинансирования. Новый `IssuerDossier` (`domain/dossier.py`, `services/dossier.py`, миграция 0011 `issuer_profiles`) собирает справку/историю компании из PDF/карточек/аудита и при нехватке — из Wikipedia через `MarketHttpClient` с кэшем (включая `missing`/`unavailable`), выпуски ЦФА с условиями PDF, финансы и коэффициенты, ИИ-аудит, рейтинги и список облигаций MOEX со спредом к ОФЗ. `GET /api/v1/issuers/{inn}/dossier` отдаёт досье; `domain.analyst`/`services.analyst` подняты до промпта **v4**: `qwen2.5:14b` получает полное досье (`company_profile`, `ratings_all`, `financial_years`, `issues_overview`, `moex_bonds`, `dossier_facts`, `audit`, `dossier_notes`), обязан взвешивать всю совокупность данных, явно называть противоречия/пробелы и не считать формальные даты/частоту выпусков высоким риском; `is_stale` работает для старых v3-отчётов. Тесты: unit (детектор v3), integration (досье, кэш справки/неудачи, PDF-приоритет, расширенный контекст и кэш отчёта, `is_stale` при смене версии/фактов); `ruff`, `ruff format --check`, `mypy`, `pytest`, `alembic check` — зелёные; живой прогон на Т-Банке, АФК «Система» и эмитенте с отчётностью/аудитом. |


| 2026-12-13 | **Этап 5.4 (оптимизация промпта + frontend): компактный `issues_overview` и вывод досье.** `OLLAMA_TIMEOUT_SEC` поднят до 420 с: полное досье на `qwen2.5:14b` с `num_ctx=8192` генерирует до ~210 с. В `AnalystFacts` добавлена сводка `issues_aggregate` по **всей** программе выпусков (всего/активные/будущие/погашенные, объём, диапазон ставок, распределение по типам купона и ОИС), а `issues_overview` сокращён до 12 самых свежих/крупных выпусков (целевой выпуск включается всегда; `input_hash` учитывает новую структуру). Frontend: перегенерированы TS-типы (`IssuerDossierResponse`, `params` факторов без `any`), блок «О компании» на `/issuers/[inn]` и компактно на `/issues/[id]` (справка/история, бейдж и ссылка на источник, честные `missing`/`unavailable`, сноски досье), факторы риска разделены на «средние/высокие» и справочные `info`-наблюдения, `params` выводятся читаемыми чипами (разрыв дней, ставка «было → стало», G-spread, сделки), G-spread MOEX и таблица облигаций подсвечивают выбросы спреда и малоликвидные бумаги. Тесты: backend unit на лимит/агрегаты + `ruff`/`format`/`mypy`/`pytest` зелёные; frontend Vitest 33/33 (справка, `missing`/`unavailable`, `params`, разделение info/риск, выбросы G-spread), `eslint` 0 ошибок, `tsc --noEmit`, `next build`; Playwright: Т-Банк (`low 0/100`, Wikipedia, 7 info-наблюдений), АФК «Система» (`medium`, Wikipedia, 3 выброса спреда + малоликвидная бумага), СТГ (`missing` + кэшированный ИИ-аудит), 0 ошибок консоли, без горизонтального скролла на 1024/1440 px. Контрольная генерация `POST /api/v1/issues/403/report/generate?force=true` (Т-Банк): тёплый прогон **137 с** против прошлых ~208 с (−34%), холодный первый прогон 299 с включал загрузку 14B-модели. |
| 2026-12-13 | **Фикс ИИ-аудита из UI и пакетный режим `scripts.audit_issuers`**: `POST /api/v1/issuers/{id}/audit/generate` больше не падает с 422 `report_not_found`, если в `issuer_financials` уже есть БФО ГИР БО. `services/audit.generate_issuer_audit` (параметр `allow_girbo_excerpt`) теперь выбирает источник автоматически: указанный `raw_document_id` или последний сохранённый отчёт, иначе строит и **коммитит** выписку `girbo_excerpt` из `issuer_financials` (идемпотентно по SHA-256) и сразу запускает аудит; только при отсутствии и отчёта, и строк ГИР БО отдаётся 422 с понятным русским текстом без CLI-команд. Добавлен `issuer_audit_is_current` — проверка актуального кэша по текущему источнику без вызова модели. CLI переведён в пакетный режим: `--all` (все не-демо эмитенты), `--limit` (при `--all` по умолчанию без лимита), `--skip-cached` (по умолчанию включён при `--all` без `--force`); очередь `select_audit_issuers` ставит эмитентов с данными первыми и сортирует по убыванию объёма и количества активных выпусков ЦФА, `process_issuers` коммитит после каждого эмитента, перечитывает эмитента из БД перед обработкой (rollback на ошибке не роняет следующие), печатает прогресс `[i/N] Название (ИНН) ...` и итоговую сводку (обработано, из кэша, пропущено без данных, ошибки, распределение риска). UI `issuer-audit-panel`: красная плашка показывает только пользовательское сообщение бэкенда (без технических кодов и CLI-подсказок), успешный `POST` сразу перерисовывает результат и скрывает старую ошибку. Тесты: backend integration (авто-выписка с LLM и `use_llm=false`, дружелюбная 422, пакетный `--all --limit --skip-cached`, пропуск без данных, устойчивость к ошибке на одном эмитенте) и frontend Vitest (чистая ошибка, скрытие старой ошибки); `ruff`, `ruff format --check`, `mypy`, `pytest`, `eslint` (0 ошибок), `tsc --noEmit`, `next build` — зелёные. Живой прогон на dev-БД: `POST /issuers/11/audit/generate?use_llm=false` вернул 200 с источником `girbo_excerpt` (сохранён `raw_document_id=2682`), без 422; мини-пакет `--all --limit 5 --skip-cached` — 4 `generated` (medium, medium, medium, high) и 1 `skipped: cached`, сводка «обработано 5, сгенерировано 4, из кэша 1, пропущено без данных 0, ошибок 0, риск medium 3 и high 1», число `issuer_audits` 2 → 6; в браузере `/issuers/7017461443` кнопка «Быстрый разбор без LLM» отрисовала отчёт с «Выписка ГИР БО», красной плашки `report_not_found` нет, консоль без ошибок. |


| 2026-12-14 | **Этап 6.2 (frontend): вкладка «Скорые размещения» (`/upcoming`).** Перегенерированы TS-типы из `backend/openapi.json` (`UpcomingResponse`, `UpcomingItem`, `UpcomingCountsSchema`, `UpcomingSourceStatusSchema`, `UpcomingSyncResponse`, `AnnouncementStage`), в `lib/api.ts` — типизированные `fetchUpcoming` (`stage`/`source_kind`/`ois`/`only_non_qual`/`search`/`limit`/`offset`, `buildUpcomingQuery`) и `syncUpcoming` (`POST /api/v1/upcoming/sync`). В шапке — пункт «Скорые размещения» с числовым бейджем (открытые книги, иначе `total`; лёгкий запрос `limit=1` после гидратации, шапка не блокирует рендер). Страница `/upcoming` (SSR `force-dynamic` + клиентский `UpcomingRadar`): полоса счётчиков стадий (клик по счётчику включает фильтр), раскрываемый статус источников (`ok`/`success` — доступен, `failed` помечается явно, `missing` — «не собирался»), кнопка «Обновить радар» со спиннером, понятной ошибкой 503/422 без кодов и перечитыванием ленты после успеха; фильтры стадии, источника (ОИС/Telegram/RSS), площадки ОИС, тумблер «Доступно неквалам» и поиск; лента сгруппирована «Идёт сбор заявок» → «Скоро старт» → «Ранние анонсы», в карточке — обратный отсчёт (`days_left`/`hours_left`, меньше суток — акцентный бейдж срочности), эмитент с ИНН и ссылкой на `/issuers/[inn]`, выпуск `/issues/[id]`, рейтинг/риск-бейдж/балл/G-spread/«Есть аудит», ставка и объём (либо честная подпись «Условия до выхода PDF»), квал/неквал, бейдж ОИС, ссылки на источник и ранние анонсы. Тесты Vitest: 5 сценариев `upcoming-radar.test.tsx` + `buildUpcomingQuery` в `api.test.ts` (41 тест всего). Живая проверка на dev-БД: `/upcoming` — 16 карточек (10 `open_book`, 5 `scheduled`, 1 `early_announcement`), фильтры уходят в API корректными параметрами (`stage=scheduled` → 5, `ois=tokeon` → 2, `search=сбер` → 3, `only_non_qual=true` → 5), `POST /api/v1/upcoming/sync` → 200 («анонсов 2, новых 0, обновлено 2, проверено публикаций 125»), консоль без ошибок и предупреждений, горизонтального скролла нет на 1024 и 1440 px; `eslint` (0 ошибок), `tsc --noEmit`, `next build` — зелёные; `ui:check` 183/185 (2 падения — устаревшее ожидание `high` у ВТБ при фактическом `medium` в БД, к этапу не относится). |
| 2026-12-15 | **Этап 7.2 (backend): коннекторы Газпромбанка и РО «СТАТУС», Cbonds в радаре и транслитерация в матчере.** Добавлены `ingestion/ois/gazprombank.py` (Next.js SSR `__NEXT_DATA__`: все метаданные выпусков одним запросом, `py7zr` распаковывает только PDF решения в память с проверкой путей/лимита; `--limit` ограничивает скачивание `.7z` свежими выпусками, при `limit=0` действует предел 10; профиль PDF `gazprombank_decision`), `ingestion/ois/rostatus.py` (публичный JSON `public-offers` + `/api/v1/layout`, защита от просроченных статусов 2/3: после срока сбора — `released`/`burned`, а не `open`), справочник ОИС `ingestion/ois/registry.py` (ИНН/ОГРН/URL, все 14 коннекторов), слаги в `MarketSource`/`raw`/`templates`/`domain.upcoming`, `extract_pdf_from_7z` в `ingestion/archive.py`; в радаре — `ingestion/announcements/cbonds.py` (`web:cbonds`, `cbonds.ru/api/get-cfa-assets/`, `UPCOMING_CBONDS_ENABLED/URL`), структурированный `ParsedAnnouncement`, фильтр `source_kind=web`; в `domain/names.py` — транслитерация латинских брендов (`Termoland` → `термолэнд`/`термоленд`) и «УК» как служебный токен без ложных совпадений на коротких токенах; тесты unit/integration + фикстуры; живой прогон: Газпромбанк — 1007 уникальных выпусков (1010 записей, 3 дубля кода) и 10 свежих PDF `complete`, `.7z` на диске не остаются; `sync_upcoming` — `web:cbonds`: 17 анонсов, 15 сматчено с эмитентами, 16 подтверждено выпусками, 1 `open_book`; `tg:cfa_rf` — `Termoland` сматчился с `ООО "УК "ТЕРМОЛЭНД"` (`TERL-1-DTPU-092027-00012`, `confirmed_by_ois`); API СТАТУС на момент прогона отдаёт 503 «ведутся технические работы» (`ois_rostatus` — `failed`), коннектор проверен фикстурами; `ruff`/`mypy`/`pytest`/`alembic check` зелёные, `openapi.json` перегенерирован. |


| 2026-12-15 | **Этап 7.3 (backend): подключены все оставшиеся рабочие ОИС (17 коннекторов), сверка/добор через `цфа.рф`, калибровка Газпромбанка и единый `sync_all`.** Добавлены `ingestion/ois/masterchain.py` (5 страниц `masterchain.ru/disclosure/resheniya-o-vypuske/`, HTML+PDF, `.sig` игнорируются), `ingestion/ois/efbank.py` (`efbank.ru/finassets/release_dfa/`: PDF/DOCX/DOC + `.sig`; для DOCX — лёгкий stdlib-экстрактор `extraction/office.py` через `zipfile`+`xml.etree`, legacy `.doc` сохраняет метаданные и помечается `needs_review` без падения), `ingestion/ois/sputnik.py` (`POST ui.sputnik-cfa.ru/api/dfa-gw/api/FinancialAsset/list`, пустой реестр `totalCount: 0` — штатный 0 выпусков), профили `masterchain_decision`/`efbank_decision`, регистрация в `registry.py`/`CONNECTOR_TYPES`/`MarketSource`/`templates`/`domain.upcoming`; `ingestion/aggregators/cfarf.py` + `scripts/sync_cfarf.py` (проектный UA, добор `CFARF-<номер>`, без перезаписи официальных записей): dry-run 2411 записей по 15 площадкам → сверено 1057, `--backfill --limit-pdfs 30` добавил 1354 выпуска и 16 PDF, повторный dry-run — 2411/2411 сверено (0 пробелов); калибровка `gazprombank_decision` на выборке 30 PDF за июль–декабрь 2026 (`backfill_pdfs --since/--until`, разные серии GPB/GPBF, ставки 12,10–14,80%, сроки 30–365 дней) — 30/30 `complete`, массовая докачка вынесена в возобновляемый `scripts/backfill_pdfs.py` (`.7z` только в памяти, коммит после каждого выпуска, живой прогресс `[i/N]`); `scripts/sync_all.py` (17 ОИС с `--ois-limit/--gpb-limit/--full-gpb` → радар → PDF → ГИР БО → рейтинги → рынок → пересчёт, сводная таблица и прирост БД, ошибка этапа не роняет остальные) — живой прогон `--skip ois,upcoming`: PDF 474 (18 complete/2 needs_review), ГИР БО 420 записей (85 эмитентов), рейтинги 38, MOEX 119 облигаций / 27 G-spread, 953 метрики / 27 рисков; попутно исправлен реальный баг MOEX — YTM 10343% не проходит в `NUMERIC(10,6)`, добавлен `is_plausible_ytm` (0<YTM≤1000%); СТАТУС после восстановления API — 6 офферов/PDF (4 complete), Мастерчейн — 28 PDF (3 complete, 7 needs_review, остальные `needs_extraction`), Еврофинанс — 8 документов (2 complete, 2 legacy `.doc` в `needs_review`), Спутник ЦФА — 0; итоговая БД: 3774 выпуска (953 complete, 48 needs_review), 1446 PDF в Raw, 168 эмитентов, 49 рейтингов, 397 строк ГИР БО, 122 облигации MOEX, 19 анонсов; `ruff check`/`ruff format --check`/`mypy src tests`/`pytest` (все тесты зелёные, добавлены unit-тесты новых коннекторов, cfarf, backfill, sync_all, DOCX/DOC и расширенные кейсы GPB)/`alembic check` — зелёные, `openapi.json` без изменений. |

| 2026-12-17 | **Этап 7.4 (frontend): синхронизация под новые ОИС и Cbonds, загрузка PDF-отчёта в ИИ-аудит и редизайн интерфейса.** Перегенерированы TS-типы из `backend/openapi.json`, добавлены короткие подписи и бейджи площадок этапов 7.2–7.3: Газпромбанк — «ГПБ», РО «СТАТУС» — «СТАТУС», Мастерчейн, Еврофинанс Моснарбанк — «Еврофинанс», Спутник ЦФА — «Спутник» (`OIS_SHORT_LABELS`) и слаг-подписи (`OIS_SLUG_LABELS`/`oisSlugLabel`), веб-источник радара подписан «Веб / Cbonds», в фильтре источника на `/upcoming` добавлен вариант «Веб / Cbonds» (`source_kind=web`). Загрузка PDF-отчёта (РСБУ/МСФО) прямо в блоке ИИ-аудита эмитента: новый backend-эндпоинт `POST /api/v1/issuers/{issuer_id}/audit/upload` (`multipart/form-data`, поле `file`, до 25 МБ; 400 — пустой файл, 415 — не PDF, 422 — превышение лимита/нет сигнатуры `%PDF-`, 404 — эмитент не найден), `services/audit.upload_issuer_report` сохраняет документ в Raw/FileStorage (`local_pdf`) идемпотентно по SHA-256 и возвращает свежий кэш аудита (`is_stale`), модель при загрузке не вызывается; зависимость `python-multipart`; `openapi.json` перегенерирован. В UI (`issuer-audit-panel.tsx`): зона «Загрузить PDF отчёта» (`input[type=file][accept*=pdf]`), локальная проверка типа/размера, статус загрузки, имя прикреплённого отчёта и кнопки «Запустить/Обновить аудит по отчёту», ошибки 400/415/422 — человекочитаемым текстом (`IssuerAuditUploadError`). Редизайн «собранный финтех-терминал»: глубокая графитовая палитра и спокойный бирюзово-изумрудный акцент в `globals.css`, sticky-шапка и активная навигация (`nav-link.tsx`, бейдж `/upcoming`), приподнятые панели с тонкой hairline-границей и hover-выделением, `tabular-nums` на числах, `overflow-x-hidden`/`min-w-0` на контейнерах и адаптивность на 1440/1024 px. Тесты: backend unit (OpenAPI-контракт загрузки, 415/400/422) и integration (загрузка PDF → `is_stale`, идемпотентность по SHA-256, 404), `ruff`/`ruff format --check`/`mypy`/`pytest` зелёные; frontend Vitest 54/54 (новые тесты `format.ts`, `api.ts`, `upcoming-radar`, `issuer-audit-panel`), `eslint` 0 ошибок, `tsc --noEmit`, `next build`; `ui:check` дополнен проверками `/upcoming` (фильтр «Веб / Cbonds», короткие подписи ОИС), загрузки PDF в аудите, отсутствия горизонтального скролла на 1024/1440 px и исправленными (устаревшими) ассертами по ВТБ (`risk_level=low`). |

| 2026-12-17 | **Блок А (backend): качество аналитики и метрик — правдоподобие YTM MOEX, отбор бенчмарков, клэмпинг кривой ОФЗ и флоатеры.** `is_plausible_ytm` заменён на коридор от ключевой ставки (`domain.benchmark.ytm_upper_bound`: `0 < YTM <= КС + 30 п.п.`, но не ниже 40%; без КС — 50%) — котировки ISS 200–800%+ больше не принимаются за доходность; в `BondCandidate` добавлены `num_trades`/`turnover_rub`, бенчмарк MOEX и рыночный G-spread эмитента выбираются только среди бумаг с реальными сделками и правдоподобной YTM, относительные выбросы YTM в пуле отсекаются медианой (`trim_ytm_outliers`), а премия ЦФА к бенчмарку вне ±2000 б.п. не публикуется (искажённый бенчмарк отбрасывается, `metrics_skip_reason=missing_benchmark`). `domain.ofz.lookup_ofz_yield` возвращает `OfzYieldQuote(clamped, clamped_edge)` — клэмпинг края кривой (срок < минимального тенора 0.25 г. или > максимального) явно помечается в `issue_metrics.ofz_curve_clamped` и `issuers.moex_bond_gspread_clamped`; `ofz_curve_date` и `rates_as_of` разграничивают дату кривой и дату сопоставления (as_of для обращающихся выпусков, дата размещения для будущих), для погашенных выпусков спреды к ОФЗ/MOEX не считаются (`metrics_skip_reason=matured`). Флоатеры: `rescale_coupon_flows(..., as_of=...)` пересчитывает только будущие выплаты (`payment_date > as_of`), прошедшие купоны не переписываются; `issue_metrics.key_rate_source` (`cbr`/`assumed`/`missing`) показывает, какая ключевая ставка применена. Строка `issue_metrics` теперь пишется для каждого выпуска (`metrics_skip_reason`: `needs_extraction`/`needs_review`/`failed`/`incomplete_data`/`calculation_error`/`matured`/`missing_ofz_curve`/`missing_benchmark`), upsert идёт батчами по 500 строк (лимит 32767 параметров asyncpg); миграция **0013**, API-поля `metrics_skip_reason`, `ofz_curve_clamped`, `ofz_curve_date`, `rates_as_of`, `key_rate_source`, `moex_bond_gspread_clamped`, `openapi.json` перегенерирован. Живой прогон на dev-БД (`sync_all --skip ois,upcoming` + `recompute`): 87 торгуемых облигаций (36 мусорных помечены неторгуемыми `is_traded=false`), 3774 строки метрик (1918 рассчитано, 1808 `needs_extraction`, 502 `matured`, 701 `missing_benchmark`, 48 `needs_review`), премий ниже −2000 б.п. — 0 (было 582, худшая −79 908 б.п.), погашенных выпусков со спредом к ОФЗ — 0, 749 спредов помечены клэмпингом кривой, 12 флоатеров с `key_rate_source=cbr`, рыночный G-spread эмитентов пересчитан у 21 из 29 (3 с клэмпингом). Тесты: unit/integration на коридор YTM, отбор без сделок/с выбросами, клэмпинг кривой, погашенные выпуски, флоатеры и причину пропуска метрик; `ruff check`, `ruff format --check`, `mypy`, `pytest`, `alembic check` — зелёные. |

| 2026-12-17 | **Блок Б (backend): тип эмитента, баланс факторов и честная обработка пробелов данных в риск-скоринге.** Добавлен `domain/issuer_kind.py` (`IssuerKind`: `bank`/`spv`/`leasing`/`corporate`): явное переопределение → справочник ИНН (банки, лизинг, SPV) → название (лизинг, банк/НКО/КИБ, «Финанс»/«Капитал»/SPV) → `corporate`, с объяснением правила; в `IssuerProfile` добавлено переопределение `issuer_kind`, в `IssuerRiskScoring` — итоговый тип и info-фактор `issuer_kind`. Пороги скоринга зависят от типа: для SPV не применяются долг/капитал, долг/выручка и дебиторка, а объём ЦФА к капиталу/выручке не считается сигналом спирали; для лизинга пороги долг/капитал 8/12, долг/выручка и дебиторка не оцениваются; банк оценивается по рейтингу и рынку (промышленные коэффициенты и отсутствие БФО в ГИР БО — `info`). Баланс факторов: «нет облигационного бенчмарка» убрано из давления рефинансирования и вынесено в явный `info`-фактор `data_gap` (`params.gap=missing_market_benchmark`); факторы сгруппированы (`FACTOR_RISK_GROUPS`, балл группы учитывается один раз), а «сочетание сигналов спирали» требует двух независимых групп (`SPIRAL_RISK_GROUPS`: рефинансирование встык и серийность — одна группа). Введён контрбаланс инвестиционного рейтинга: один косвенный `high`-фактор (`market_gspread_stress`, `debt_spiral_combination`) для `AA-` и выше без негативного прогноза переводится в `info`, для `A+`..`BBB-` — в `medium`, фундаментальные факторы не снимаются. Флаги выпуска в `IssueRiskInput` (`has_collateral`, `has_put_option`, `has_call_option`, `is_qualified_only`) согласованы с `domain.monte_carlo`: обеспечение и put-опцион снижают балл, call и квалы повышают, `has_collateral=None` и отсутствие бенчмарка — нулевые «Пробел данных»; `services/issues.py` различает `risk_data_status`/`data_gaps` (`assessed`/`data_insufficient`/`unknown`/`missing_inn`/`missing_metrics`) через `NEUTRAL_FACTOR_CODES`. `_refinancing_signal` переписан с квадратичного перебора пар на O(n log n) (bisect по датам погашения) — массив ~800 выпусков ГПБ считается без квадратичной деградации. Тесты: unit `test_issuer_kind.py` и `test_risk_scoring_block_b.py`, integration `test_risk_scoring_kinds.py` (SPV/лизинг/банк, data gap, data-статусы), обновлены ожидания двух старых тестов под дедупликацию; `ruff check`, `ruff format --check`, `mypy`, `pytest`, `alembic check` зелёные; схема БД и API-контракт не менялись (`openapi.json` без изменений). Живой прогон `sync_all --skip ois,upcoming` на dev-БД: риски low 52 / medium 68 / high 53 (было 43/68/62); ГПБ Финанс (spv) high→low, Сбербанк КИБ (bank, ruAAA) high→low, ИНТЕРЛИЗИНГ (leasing, A) high→low, Балтийский лизинг (leasing) high→medium, Эталон-Финанс (spv, ruBBB+) high→medium, ВБ ИНВЕСТ (без данных) high→medium; МСБ-Лизинг (leasing, ruBB+ с негативным прогнозом и рыночным стрессом) остался high. |




| 2026-12-18 | **Аудит пробелов данных и добор отчётности/обогащения по новым размещениям (backend).** Добавлены read-only CLI `scripts/data_gaps.py` (срез «кто обделён данными»: эмитенты без БФО ГИР БО с разбивкой по `issuer_kind`, без рейтингов, выпуски без ИНН по площадкам ОИС, распределение `metrics_skip_reason`, топ наименований без ИНН) и `scripts/link_issuers.py` (добор привязок: офлайн-связывание по наименованию `ingestion/issuer_linking.py` + `--moex` через индекс MOEX ISS). В конвейере обогащения: `sync_girbo` привязывает выпуски без ОГРН по наименованию (консервативно: только живой эмитент, только при единственном совпадении, новые эмитенты не создаются), `load_issuer_financials` обходит эмитентов **без** отчётности первыми (лимит `--limit N` добирает пробелы, а не перечитывает первые по ИНН), а отсутствие данных больше не смешивается с ошибкой сети — в отчёте причины `not_in_girbo` / `not_disclosed_by_kind` (банк, SPV) / `empty` / `source_error` и тип эмитента; `sync_ratings` повторяет шаг агентства при временной ошибке источника (`--attempts`, по умолчанию 2, каждая попытка — своя строка `sync_runs`); `resolve_issuer_inns` получил `limit`. Живой прогон: `link_issuers --moex` связал 254 наименования (370 выпусков) по названию и 46 наименований через MOEX ISS (2 неоднозначных пропущены); `sync-issuers` дозагрузил БФО; АКРА дала +4 записи (18 всего), после ~37 запросов агентство отвечает 403 (WAF), `raexpert.ru` — сетевой сбой (35 записей без изменений); `sync-market` обновил MOEX и кривую ОФЗ; `recompute` пересчитал метрики и риски. Было → стало: эмитентов с БФО 136 → 155 (живых 169 → 202), с рейтингом 37 → 41, выпусков без ИНН 1780 → 1108 (`CFARF-*` 1338 → 901), метрики рассчитаны 715 → 1134, `missing_benchmark` 701 → 265, G-spread эмитентов 21 → 33, риски low/medium/high 52/68/53 → 61/76/69 (включая 4 демо). Осталось без данных: 20 банков/SPV (`not_disclosed_by_kind` — БФО в ГИР БО не сдают), 27 компаний `not_in_girbo` (Ростелеком, АФК «Система», ГТЛК, ГК «Росатом» и др.), 901 выпуск `цфа.рф` без ИНН (эмитент не найден ни в `issuers`, ни в индексе MOEX: «Цифровые активы» 144, «Промсвязьбанк» 24 и др.), 1808 выпусков `needs_extraction` (нет PDF «Решения о выпуске»); ОИС «Спутник ЦФА» отвечает, но каталог пуст. Тесты: unit `test_issuer_linking.py`, `test_data_gaps.py`; integration `test_issuer_linking.py`, `test_data_gaps.py`, новые сценарии в `test_girbo_sync.py` (приоритет эмитентов без БФО, разделение причин `bank`/`not_found`, привязка по наименованию) и `test_issuer_ratings_sync.py` (ретрай шага агентства); `ruff check`, `ruff format --check`, `mypy`, `pytest`, `alembic check` зелёные, схема БД и контракт API не менялись. |
| 2026-12-18 | **Фаза 1 (backend): добор документов `цфа.рф`, трекинг версии экстрактора и интеграция `cfarf` в `sync_all`.** В `dfa_issues` добавлены штампы `extracted_document_sha256` и `extractor_version` (`50d114b`): `extract_pending_documents` автоматически переразбирает `needs_extraction` и `needs_review` при новом документе или инкременте версии экстрактора (не трогая `complete`). В `scripts/sync_cfarf.py` добавлен режим `--backfill` с резолверами Sber-viewer/Токеона и поддержкой DOCX (`c707cf6`), а сам этап `cfarf` подключён в `scripts/sync_all.py` (`0cc0874`). После полного добора база обновилась до 1 974 живых `complete`, 1 731 `needs_extraction` (982 с документом, 749 без документа), 77 живых `needs_review` (+ 1 демо) и 262 живых эмитентов. |
| 2026-12-18 | **Фаза 2 (backend): фиксы парсера, валидаторов, профилей 7 ОИС (`EXTRACTOR_VERSION = "2"`) и классификации банков.** Коммит `9b1a5df`: `MAX_QUANTITY` поднят до `1_000_000_000` (`NDM_DGA` с 10 млрд без номинала честно остаётся в `needs_review`); в `domain/issuer_kind.py` добавлены `АКБ`/`(АО|ПАО|ООО) КБ`, ИНН `4346013603` (КБ «Хлынов») и `7709129705` (ПАО «Транскапиталбанк»), негативные просмотры `капитал(?!банк)`/`финанс(?!банк)` и `\bфонд\b` (НКО-фонд Грозного → `corporate`, «Фондсервисбанк» остаётся `bank`); в `domain/names.py` добавлена `clean_issuer_name` (срезает хвостовые `№\d+` после кавычек и утёкший хвост «Дата государственной регистрации …», не трогая «ДМК № 1» внутри кавычек), подключена в `cfarf.py`, `moex.py` и `issuer_linking.py` (`clean_polluted_issuer_names` в `scripts/link_issuers.py`). Коммит `8dd78c8`: приоритет 12-значного ИНН `(?<!\d)(\d{12}|\d{10})(?!\d)` с отсечкой физлиц-подписантов (12 знаков принимаются только для ИП/ОГРНИП); `SCHEDULE_HEADERS` очищен от глоссария «Купонный период» на стр. 2 (главная причина `dates_order` в ЦФА Хаб); `TERM_DAYS_RE` поддержал ед.ч. («календарный день») и скобки; `period_pairs` поддержал `г.` и дефис; `quantity_from_labels` переведён на приоритет подписей; `_NAME_STOP` закрыл утечку регистрационных столбцов; `EXTRACTOR_VERSION = "2"`; доработаны профили ЦФА Хаб (4-колоночный раздел 9.2, bullet ОЗОН Капитал), А-Токен (табличный/текстовый номинал, Hardcap vs Softcap, дефисные переносы, русские даты, `ПВ%i`), Токеон (очистка штампа Диадок, обрезка хвоста дат после `maturity`, таблица «Выплата по графику», текстовый ежемесячный график), Сбер (номинал без «при их выпуске», маржа `S`, защита от склейки ячеек таблицы 4), СПБ Биржа (флоатер словами), Атомайз NDM (однопериодный bullet, ставка без `%`), Уралсиб (флоатер, компактная таблица `Ставка P`), Мастерчейн (отсечка формулы `T(1)`, дефисные периоды, bullet). Живой прогон (`extract_pdfs --limit 0` → `link_issuers` → `recompute` → `data_gaps`): переразобрано 1 059 документов (**+500 `complete`**, **2 696** новых `cashflows`); очищено 10 карточек `issuers` (`polluted_issuers=0`), долинковано **280 наименований (288 выпусков)**; итоговая БД (живые, `NOT is_demo`): **2 474 `complete`** (было 1 974), **1 280 `needs_extraction`** (531 с документом, 749 без документа), **28 `needs_review`** (было 77: 16 сканов, 2 legacy `.doc`, 3 А-Токен `volume_mismatch`, 2 ЦФА Хаб `dates_order`, 1 Мастерчейн `dates_order`, 1 Атомайз `quantity_out_of_range`, 1 Токеон `dates_order`, 1 Токеон `volume_mismatch`, 1 Токеон `coupon_rate_out_of_range`), **322 живых эмитента**, **575 выпусков без ИНН** (из них `цфа.рф` 371), **8 297 `cashflows`**, метрики рассчитаны у **1 140** живых активных выпусков (`missing_benchmark` 415, `matured` 923, `needs_extraction` 1 280, `needs_review` 29 с учётом 1 демо, `calculation_error` 1), G-spread у 33 эмитентов, риски `low` 84 / `medium` 120 / `high` 122 (обновлено 39, включая Хлынов и Транскапиталбанк → `bank`, НКО «Фонд …» → `corporate`). Тесты: unit `test_pdf_extraction_phase2.py` + обновлённые `test_issuer_kind.py`, `test_issuer_linking.py`, `test_cfarf.py`, `test_pdf_extraction.py`, `test_extraction_tracking.py`, integration `test_issuer_linking.py`, `test_pdf_extraction_service.py`; `ruff format`, `ruff check`, `mypy src tests`, `alembic check` и полный `pytest` — зелёные; схема БД и контракт API не менялись. |
| 2026-12-18 | **Фаза 3 (backend): санитарная гигиена остатка и устранение `calculation_error`.** Защита от `nominal <= 0` (`23862f7`): `normalize_raw_issue` отбрасывает неположительный номинал в `None`, `evaluate_issue_metrics` переводит `nominal <= 0` в `incomplete_data` вместо `calculation_error` (`DLNA3` → `incomplete_data`, `calculation_error = 0`). Схема БД и API (`5f9178a`, `68e1289`, миграция **0015** DDL-only): в `dfa_issues` добавлены ортогональные поля `document_unavailable_reason` (11 кодов, согласованных с `SkipReason` + `scanned_document` / `legacy_doc_format`) и `instrument_kind` (`debt` / `structured` / `commodity_hybrid` / `equity_like` / `amortizing` / `charity_or_non_debt`), в `MetricsSkipReason` добавлены `document_unavailable` и `non_debt_instrument` (приоритетнее `needs_extraction` и `needs_review`), поля выведены в `IssueListItem`/`IssueCardResponse`, перегенерирован `backend/openapi.json` (`frontend/` не трогался). Персистенция и классификация (`ff19103`, `424e295`): `sync_cfarf` и `backfill_pdfs` фиксируют терминальные причины недоступности в БД и пропускают их при повторных прогонах (добавлен `--retry-unavailable`, при восстановлении документа причина сбрасывается в `None`), `ArchiveDocumentConnector`/`SberConnector` пробрасывают `last_unavailable_reason`; добавлен чистый `domain/instrument_kind.py` (консервативные маркеры без false positives), `EXTRACTOR_VERSION = "3"` (при `complete` ставит `debt` и сбрасывает `document_unavailable_reason`), `scripts/data_gaps.py` разделяет реальные пробелы парсера от честного остатка. Живой прогон (`alembic upgrade head` → `sync_cfarf --backfill --limit-pdfs 0` → `backfill_pdfs` ГПБ/Сбер → `extract_pdfs --limit 0` → `recompute` → `data_gaps`): **2 504** живых `complete` (+30), `calculation_error = 0`, `issue_metrics`: `computed` 1 152, `matured` 940, `document_unavailable` 702 (`empty_url` 588, `cfarf_flipbook` 45, `expired_atomyze_stream` 22, `sber_unavailable` 21, `scanned_document` 16, `unsupported_extension` 6, `legacy_doc_format` 2, `empty_archive` 2), `missing_benchmark` 416, `needs_extraction` 368 (было 1 280), `non_debt_instrument` 223 (`commodity_hybrid` 202, `structured` 9, `charity_or_non_debt` 8, `amortizing` 2, `equity_like` 2), `needs_review` 8 (живых реальных 7 + 1 демо), `incomplete_data` 1. Гейты `ruff check`, `ruff format --check`, `mypy src tests`, `pytest`, `alembic check` — зелёные. |
| 2026-12-18 | **Синхронизация фронтенда (`frontend/`): типы OpenAPI и бейджи качества/гигиены данных.** Перегенерирован `frontend/src/api/generated/openapi.d.ts` (`npm run gen:api`, строго без правок `backend/` и без ручных правок `generated/`), реэкспортированы `MetricsSkipReason`, `DocumentUnavailableReason`, `InstrumentKind`, `KeyRateSource` в `lib/api.ts`. В `lib/format.ts` и `components/badges.tsx` добавлены единые словари русских лейблов/подсказок (с fallback для неизвестных значений и `null` → `—`) и бейджи в палитре тёмного терминала (`MetricsSkipBadge`, `DocumentUnavailableBadge`, `InstrumentKindBadge`, `OfzClampedBadge`, `KeyRateSourceBadge`, `IssuerKindBadge`), в `lib/factor-params.ts` добавлен перевод `kind` (`bank`/`spv`/`leasing`/`corporate`). В скринере (`issues-table.tsx`) и карточке выпуска (`app/issues/[id]/page.tsx`): `DocumentUnavailableBadge` показывается всегда при наличии `document_unavailable_reason` (для сканов/`.doc` с `has_document=true` — рядом со ссылкой PDF), `MetricsSkipBadge` и поясняющая плашка дополняют отсутствующие метрики, не скрывая посчитанную доходность (`missing_benchmark`/`missing_ofz_curve`), добавлены `OfzClampedBadge` (`ofz_curve_clamped` + `ofz_curve_date`), `KeyRateSourceBadge` (`key_rate_source` + `rates_as_of`) и `InstrumentKindBadge` (в таблице — только для недолговых типов, в карточке — в шапке и параметрах). В карточке эмитента (`app/issuers/[inn]/page.tsx`, `issuer-risk.tsx`, `issuer-market-gspread.tsx`): `IssuerKindBadge` в шапке (из `risk_factors` с `code === "issuer_kind"`), `OfzClampedBadge` при `moex_bond_gspread_clamped=true`, спокойный индикатор полноты данных в `RiskAnalysis` строго по кодам `risk_factors` (нейтральный «Без ГИР БО (норма)» для банков/SPV, янтарный «Неполные данные» при пробелах). Опциональный бэкенд-бэклог: вынести `issuer_kind` и `risk_data_status` на верхний уровень схем API (`IssueListItem` / `IssuerCardResponse`). Гейты: `npm run typecheck`, `npm run lint` (0 ошибок), `npm test` (11 файлов, 68 тестов, включая `badges.test.tsx`), `npm run build` — зелёные (`ui:check` требует запущенных локальных API + web). |
| 2026-12-18 | **Аудит и визуальное освежение фронтенда + автономное E2E-тестирование (`frontend/`).** Проведён живой аудит на реально запущенных `:8000` и `:3000` (1440×900 и 1280×800), устранены критичные UX-блокеры и освежена эстетика тёмного терминала (строго CSS + Tailwind без новых библиотек): `MarketHeader` сжат с ~1200 px до 164 px (сводка `N/M источников ок`, статус `Пересчёт метрик` и раскрывающийся список `<details>`), синхронизирован единый `SCREENER_PAGE_SIZE = 20` между SSR (`app/page.tsx`) и клиентом (`screener.tsx`), добавлена клиентская пагинация (`pageSize={15}`) для `IssuesTable` на карточках крупных эмитентов (Сбербанк КИБ: 448 выпусков → компактная страница вместо 64 765 px DOM). Освежены CSS-токены (`globals.css`), добавлены тонкие скроллбары, `prefers-reduced-motion` и лёгкая индикация обновления таблицы без моргания; убран `backdrop-blur` шапки и устаревший футер в `layout.tsx`; объединена панель фильтров скринера, убран горизонтальный скролл таблицы (`tblOverflow = 0` на 1280/1440), обрезаны длинные `external_id`/`title`, устранены дубль «только квалы» и ложный/дублирующийся бейдж «Погашен» в колонке доходности. На `/issues/[id]` при отсутствии доходности показывается компактная плашка «Метрики не рассчитаны», спреды приведены к `formatBpsValue` (со знаком `+`), сетка параметров выровнена 3×3, а `MonteCarloPanel` не шлёт лишний `422` для неразобранных/погашенных выпусков. На `/issuers/[inn]` унифицированы заголовки секций и выровнены по правому краю числовые колонки таблицы БФО. Устранён ESLint warning в `issues-table.tsx` (`0 errors, 0 warnings`), усилен `scripts/ui-check.mjs` (punycode `.xn--p1ai`, высота шапки, `tableOverflow`, пагинация эмитента, новые бейджи, строгие 0 `console.error` и 0 неожиданных HTTP `>= 400`), добавлен регламент автономной проверки UI в `frontend/GEMINI.md`. Гейты: `tsc --noEmit`, `eslint .` (0/0), `vitest run` (68/68), `next build`, живой `npm run ui:check` (**212/212 PASS**). |

