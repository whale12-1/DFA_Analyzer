# Живые коннекторы ОИС (этап 2Б)

Документ фиксирует **разведку площадок** и контракт двух живых коннекторов:
что именно отдаёт источник, какие поля попадают в `dfa_issues`/`cashflows`,
почему часть выпусков остаётся в статусе `needs_extraction` и как эмитенты ОИС
сопоставляются с облигациями Мосбиржи.

Связанные документы: [`architecture.md`](architecture.md),
[ADR 0005](adr/0005-ois-ingestion-and-raw-pdfs.md), [`domain-glossary.md`](domain-glossary.md).

---

## 1. Разведка площадок (декабрь 2026)

Проверялись публичные каталоги выпусков и наличие PDF «Решения о выпуске».
Критерии выбора: стабильный публичный источник (JSON/структурированный HTML без
капчи), машиночитаемые параметры выпуска, ссылка на PDF решения.

| ОИС | Что проверено | Результат |
| --- | --- | --- |
| **Токеон** (`tokeon.ru`) | `GET partnerapi.tokeon.ru/dfa`, `GET /dfa/{dfa_id}`, `userapi.tokeon.ru/files/shared/...` | ✅ **выбран**: 224 выпуска в JSON, номинал/цена/ставка/график, PDF решения по ссылке из карточки |
| **ЦФА Хаб** (`cfahub.ru`) | `GET cfahub.ru/api/Emission`, Swagger `cfahub.ru/swagger/v1/swagger.json`, `img.cfahub.ru/files/emission/...` | ✅ **выбран**: 352 эмиссии, эмитент/статус/срок обращения, PDF решения и подпись `p7s` |
| Атомайз (`atomyze.ru`) | маркетинговый сайт, `atm2-front.atomyze.ru` (Angular-кабинет), `dynamical-config/config.js` | ❌ публичного каталога выпусков нет: платформа за авторизацией, JSON-каталог не отдаётся |
| А-Токен (`a-token.ru`) | HEAD/GET корня и `a-token.alfabank.ru`, `alfabank.ru/cfa/` | ❌ TLS-ошибка/403, публичного API каталога не найдено |
| Мастерчейн (`masterchain.ru`) | сайт-витрина (Bitrix), разделы продуктов | ❌ только маркетинг, каталог выпусков отсутствует; ЦФА Хаб — отдельная площадка того же контура и выбран вместо него |

Итог: **Токеон** (богатые структурированные параметры) и **ЦФА Хаб**
(регуляторный каталог эмиссий с подписанными PDF) — максимально дополняют друг
друга: первый даёт расчётные данные, второй — документы и статусы эмиссий.

## 2. Контракт коннектора

```
backend/src/ingestion/ois/
├── base.py         BaseOisConnector, RawOisIssue, OisCatalog, DocumentRef
├── tokeon.py       TokeonConnector: partnerapi.tokeon.ru
├── cfahub.py       CfahubConnector: cfahub.ru/api/Emission
├── normalizer.py   normalize_raw_issue (чистая функция) + идемпотентный upsert
└── sync.py         sync_ois_connector: каталог → Raw → нормализация
```

`RawOisIssue` — «сырой» выпуск: `ois_name`, `external_id`, `title`, `source_url`,
`pdf_url`, `issuer_name`, `issuer_inn`, `coupon_type`, `nominal`, `issue_volume`,
`placement_price_percent`, `coupon_rate`, `floater_spread`, даты размещения и
погашения, `payment_dates`, `is_qualified_only`, `has_call_option`, `status`,
`payload`. Любое поле может быть `None` — это означает «источник не сообщил»;
подставлять придуманные значения запрещено.

Общие требования, которые реализует `BaseOisConnector`:

- единый `MarketHttpClient` (таймауты, ретраи/backoff, `User-Agent`, TLS-check с
  `MARKET_HTTP_CA_BUNDLE` + `certifi`);
- вежливая пауза между запросами (`OIS_REQUEST_PAUSE_SECONDS`, по умолчанию 0.2 с);
- лимит `limit` свежих выпусков на площадку (`0` — без лимита);
- идемпотентная регистрация PDF в `raw_documents`: файл адресуется SHA-256,
  повторный прогон не скачивает его заново;
- проверка скачанного файла: сигнатура `%PDF-` и размер ≤ 25 МБ (страница ошибки
  HTML/JSON под видом PDF не сохраняется).

## 3. Токеон: эндпоинты и маппинг

| Источник | Поле ОИС | Поле DFA Analyzer |
| --- | --- | --- |
| `GET /dfa` | `ticker` / `dfa_id` | `dfa_issues.external_id` |
| | `dfa_name` | `dfa_issues.title` |
| | `emitent_shortname` / `emitent_name` | `dfa_issues.issuer_name` |
| | `data_params.redeem_price` | `dfa_issues.nominal` |
| | `data_params.emission_price` | `dfa_issues.placement_price_percent` = цена/номинал × 100 |
| | `subscribed_amount` | `dfa_issues.issue_volume` |
| | `profit_percent.value` (`23%`, `КС+3.5%`, `КС-0.7%`) | `coupon_type`, `coupon_rate`, `floater_spread` |
| | `data_params.benchmark` = `key_rate_cb_rf` + `benchmark_spread` | `coupon_type = floater`, `floater_spread` = б.п./100 |
| | `data_params.schedule_redeem_date` | `cashflows.payment_date` |
| | `data_params.planned_redeem_date` | `dfa_issues.maturity_date` |
| | `actual_emission_date` | `dfa_issues.placement_date` |
| | `only_prof` / `qual_limit_rule` | `dfa_issues.is_qualified_only` |
| | `data_params.early_redeem_allow` | `dfa_issues.has_call_option` |
| `GET /dfa/{dfa_id}` | `data_text.issue_decision` | `raw_documents` (PDF) + `dfa_issues.document_raw_id` |
| `userapi.tokeon.ru` | `/files/shared/{dfa_id}/{файл}` | содержимое PDF (проверяется сигнатура) |

Фильтр каталога: `kind` начинается с `debt_` (долговые ЦФА с графиком) и
`state = issued` (погашенные выпуски не нужны скринеру), сортировка — по дате
размещения (сначала свежие).

**График выплат** строится детерминированно (`domain.schedule.build_coupon_schedule_from_dates`)
по фактическим датам календаря: купон = номинал × ставка × дни периода / 365,
погашение — в последнюю дату. Для флоатера ставка на момент нормализации =
`ASSUMED_KEY_RATE_PERCENT + спред`; при пересчёте метрик купоны **пересчитываются**
по живой ключевой ставке ЦБ (`services.metrics.build_position`).

## 4. ЦФА Хаб: эндпоинты и маппинг

| Источник | Поле ОИС | Поле DFA Analyzer |
| --- | --- | --- |
| `GET /api/Emission` | `issuer` | `dfa_issues.issuer_name` |
| | `status` (`active` / `acception` / `upcoming`) | фильтр живых эмиссий |
| | `circulationperiod` (`365 дней`) | сохраняется в `raw_documents` (справочно) |
| | `decision.file.url` | PDF «Решение о выпуске» → `raw_documents` |
| | `decision.caption` (`Решение № 38 от 01.12.2026`) | `title`, `placement_date` (дата решения) |
| | `decision_sign.file.url` (`p7s`) | не скачивается (не PDF), метаданные в Raw |

Каталог **не содержит** номинала, ставки, дат размещения/погашения и ИНН —
всё это есть только внутри PDF. Поэтому после синхронизации выпуски ЦФА Хаб
сохраняются со статусом `extraction_status = needs_extraction` и **пустыми**
`cashflows`; числа извлекает отдельный шаг `./scripts/dev.ps1 extract-pdfs`
(этап 2В, PyMuPDF, офлайн) — см. [ADR 0006](adr/0006-deterministic-pdf-extraction-and-legal-clauses.md).

`external_id` формируется из URL PDF: `99641/IssueDecision_AFKS_38` —
стабильно и уникально внутри площадки.

## 5. Полнота данных: `extraction_status`

| Статус | Когда | Что в БД |
| --- | --- | --- |
| `complete` | известны номинал, даты, ставка/спред и календарь выплат | заполнены `dfa_issues`, `cashflows`, считаются метрики |
| `needs_extraction` | не хватает параметров (ЦФА Хаб без PDF-разбора, амортизация, неизвестная ставка) | выпуск сохранён, `cashflows` пустые, метрик нет (доходность `NULL`, `NULLS LAST`), `validation_status = requires_review` |
| `needs_review` | PDF разобран, но валидатор нашёл противоречия (ИНН/ОГРН, `quantity × nominal`, даты, скан) | параметры и оговорки сохранены, `cashflows` нет, причины в `extraction_notes`; виден в скринере и карточке |
| `failed` | источник отдал противоречивые данные | зарезервировано |

Правила «не выдумывать» реализованы в `normalize_raw_issue`:

- нет номинала/дат/ставки → `needs_extraction` (поля остаются `NULL`);
- цена размещения ≠ цене погашения (амортизация/частичные выкупы) →
  `needs_extraction`, потому что распределить выплаты по датам без PDF нельзя;
- купонный календарь отсутствует → `needs_extraction`;
- ИНН не сообщён → `issuer_inn = NULL` (никогда не генерируется).

## 6. Сопоставление эмитентов ОИС с облигациями Мосбиржи

Публичные каталоги ОИС ИНН не отдают. ИНН берётся из **официального индекса
MOEX ISS** (`/iss/securities.json?q=<наименование>` → поле `emitent_inn`) и
принимается только при одновременном выполнении условий:

1. найденные ИНН проходят контрольную сумму (`domain.inn.validate_inn`);
2. наименование ОИС и `emitent_title` из ISS совпадают по правилам
   `domain.names.company_names_match` (значимые токены, раскрытие сокращений
   вида «АБ» → «Акционерный Банк», «ГТЛК» → «Государственная транспортная
   лизинговая компания»);
3. если кандидатов несколько — берётся единственное точное совпадение,
   иначе связь не создаётся (лучше «нет бенчмарка», чем чужой ИНН).

Дальше `sync_market` работает по ИНН:

- один раз на запуск выгружаются доски `TQCB` (+`TQOB`) — 3 000+ бумаг, индекс
  «бумага реально торгуется»;
- поиск ISS по названию эмитента фильтруется строго по `emitent_inn` **и** по
  наличию бумаги в выгрузке доски;
- карточка режима торгов даёт YTM/оборот/сделки, `liquidity_tier` и признак
  `is_traded`; погашенные и неторгуемые бумаги в бенчмарк не попадают.

## 7. Команды и идемпотентность

```powershell
./scripts/dev.ps1 sync-ois -Limit 15   # каталоги ОИС + PDF + ИНН + метрики
./scripts/dev.ps1 sync-ois -Limit 0    # без лимита (все живые выпуски)
./scripts/dev.ps1 sync-market          # ЦБ РФ + MOEX ISS (бенчмарки) + метрики
cd backend; uv run python -m scripts.sync_ois --limit 15   # эквивалент без dev.ps1
```

Каждый шаг (`ois_tokeon`, `ois_cfahub`, `moex_issuer_link`, `metrics`) —
отдельная транзакция и строка `sync_runs`: падение одной площадки не ломает
вторую и видно в `GET /api/v1/meta/market`.

Идемпотентность (проверено двумя прогонами `sync-ois -Limit 15` подряд):

- `dfa_issues` — upsert по (`ois_name`, `external_id`), дублей нет;
- `cashflows` — upsert по (`issue_id`, `payment_date`, `flow_type`);
- `raw_documents` — уникальность (`source`, `external_id`, `sha256`);
- PDF — файл адресуется SHA-256 и при повторном прогоне **не скачивается**
  (`PDF: скачано 0, переиспользовано 15`).

## 8. Ограничения и что дальше

| Ограничение | Причина | План |
| --- | --- | --- |
| 11 живых выпусков остаются `needs_extraction` | в PDF нет купонного календаря (ОЗОН Капитал) или таблицы периодов | LLM-экстрактор/OCR и правила под новые шаблоны |
| У выпусков ЦФА Хаб нет ИНН эмитента | в разделе 2 PDF публикуется только ОГРН | ЕГРЮЛ по ОГРН |
| Амортизируемые выпуски не нормализуются | суммы частичных погашений только в PDF | отдельные правила разбора графика амортизации |
| `is_qualified_only` у ЦФА Хаб = `false` | каталог не публикует круг инвесторов | частично уточняется из PDF (флаг `True` для «только квалы») |
| Ставка флоатера на момент нормализации — допущение | живая КС применяется при пересчёте метрик | сценарии ЦБ — этап 3 |
