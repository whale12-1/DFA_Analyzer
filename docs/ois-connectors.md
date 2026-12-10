# Живые коннекторы ОИС (этап 2Б)

Документ фиксирует **разведку площадок** и контракт двух живых коннекторов:
что именно отдаёт источник, какие поля попадают в `dfa_issues`/`cashflows`,
почему часть выпусков остаётся в статусе `needs_extraction` и как эмитенты ОИС
сопоставляются с облигациями Мосбиржи. Карта всех площадок с категориями
сложности подключения (Tier 1–4) и планом на этап 3А-2 — в §9.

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
| Атомайз (`atomyze.ru`) | маркетинговый сайт, `atm2-front.atomyze.ru` (Angular-кабинет), `dynamical-config/config.js` | ⚠️ в первой разведке публичный каталог не найден; при повторной — найден **открытый JSON-эндпоинт** BFF `gw.atomyze.ru/bff-platform/v1/emissions/public`, площадка подключена в 3А-4 (§9.5) |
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
├── spbexchange.py  SpbExchangeConnector: ois.spbexchange.ru (HTML → `.zip` → PDF)
├── vtb.py          VtbConnector: vtb.ru/ir/disclosure/dfa (HTML → `.zip` → PDF)
├── atomyze.py      AtomyzeConnector: gw.atomyze.ru/bff-platform (JSON + zip)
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

## 9. Разведка рынка ОИС (этап 3А-1, декабрь 2026)

Повторная разведка 7 новых площадок (+ Токеон и ЦФА Хаб как эталон) выполнена
скриптом `backend/src/scripts/recon_ois.py`: **1–2 запроса на площадку**
(таймаут 15–20 с, без ретраев), разбор HTML переиспользуемым модулем
`ingestion.html`, проверка **одного** образца PDF через `extraction.reader`.
TLS не отключался — использован `MARKET_HTTP_CA_BUNDLE`; в БД и `storage/`
разведка ничего не пишет.

Повторный прогон (проверка доступности площадок):

```powershell
cd backend; uv run python -m scripts.recon_ois                 # все площадки
cd backend; uv run python -m scripts.recon_ois --only spbexchange,vtb --skip-pdf
```

### 9.1 Сводная карта площадок

| Площадка | URL раскрытия | Формат | Выпусков (наблюдение) | Документ решения | ИНН/ОГРН/ставка без PDF | Tier |
| --- | --- | --- | --- | --- | --- | --- |
| **Токеон** (подключён) | `partnerapi.tokeon.ru/dfa` | JSON API | 225 в каталоге | PDF по ссылке из карточки `/dfa/{id}` — текстовый | номинал/ставка/график есть, ИНН нет | **1** |
| **ЦФА Хаб** (подключён) | `cfahub.ru/api/Emission` | JSON API | 352 эмиссии | PDF + `p7s` — текстовый | нет (только эмитент и статус) | **1** |
| **СПБ Биржа** | `ois.spbexchange.ru/` | Static HTML (2.9 МБ) | 154 решения (`SPD…`, `SPH…`) | 153 `.zip` + 19 `.pdf` + 11 `.docx`; образец PDF — 8 стр., **текстовый** | ИНН/ОГРН/ставка/номинал — **в PDF**, не в HTML | **2** |
| **ВТБ** | `www.vtb.ru/ir/disclosure/dfa/` (+ `vtbtoken.ru/CFA/`) | Static HTML + ZIP | 16 решений (`…vtb18.zip`) + 3 `.rar` правил | `.zip` (PDF внутри архива, нужна распаковка) | нет (только название и номер в тексте ссылки) | **2** |
| **Еврофинанс Моснарбанк** | `efbank.ru/finassets/release_dfa/` (fallback) | Static HTML + Word | 12 решений | `.doc`/`.docx` + `.sig`; текстовые PDF — только правила/политики | только внутри документов | **2** |
| **Атомайз** (подключён) | `atomyze.ru/oper-docs/releases/` + JSON BFF `gw.atomyze.ru/bff-platform/v1/emissions/public` | JSON API (страница — JS-рендер) | 363 эмиссии (20 на странице) | по подписанной ссылке `/files/<uuid>/stream` приходит zip с PDF решения — текстовый | эмитент, тикер, дата выпуска; номинал/ставка/ИНН — только в PDF | **1** |
| **НРД** | `www.nsd.ru` | Next.js SSR + GraphQL | открытого реестра решений не найдено | — | нет | **3** |
| **Сбер (ЦФА)** | `dfa.sber.ru` | JS SPA-стаб (3 КБ) | каталог за авторизацией Сбер ID | — | нет | **4** |
| **А-Токен (Альфа-Банк)** | `alfabank.ru/corporate/a-token/` | WAF (`HTTP 403`) | — | — | нет | **4** |

Категории: **Tier 1** — чистый JSON API или простой HTML с прямыми текстовыми PDF;
**Tier 2** — HTML с архивами `.zip`/`.rar` или не- PDF форматами (Word) и
неоднородной вёрсткой; **Tier 3** — нужен Playwright (JS SPA/SSR-каталог);
**Tier 4** — закрыто авторизацией/WAF либо нет публичных выпусков.

### 9.2 Детали, которые влияют на коннектор

- **СПБ Биржа.** Каталог отдаётся одним HTML (200 ссылок: 153 `.zip`, 19 `.pdf`,
  11 `.docx`, 1 `.sign`), строки таблиц в разметке отсутствуют — решения идут
  плоским списком с осмысленными именами файлов
  (`Решение о выпуске № SPH100000002 от 19.08.2024.pdf`). Внутри PDF есть ИНН,
  ОГРН, ставка и номинал — то есть после скачивания достаточно существующего
  `extract-pdfs`, каталог даёт номер решения и дату. Страница содержит слово
  `captcha` (скрипт формы), но контент отдаётся полностью — блокировки нет.
- **ВТБ.** `vtb.ru/ir/disclosure/dfa/` — 16 ссылок `.zip` с текстом
  «Решение о выпуске ЦФА Банка ВТБ (ПАО) VT…», `external_id` выводится из имени
  файла (`reshenie_o_vypuske_cfa_banka_vtb_pao_vtb18.zip` → `VTB18`).
  `vtbtoken.ru/CFA/` содержит только `.rar` правила платформы. Нужна распаковка
  архива и выбор PDF внутри (плюс отбрасывание `.sig`).
- **Еврофинанс Моснарбанк.** Основной домен `www.evrofinance.ru` не проходит
  проверку TLS (нет корневого сертификата ни в `certifi`, ни в Russian Trusted —
  проверку TLS не отключаем), поэтому источник — `efbank.ru`. Решения
  публикуются в Word (`.doc`/`.docx`) с отсоединённой подписью `.sig`: для
  извлечения нужен `docx`→текст (PDF-путь `extraction/reader.py` их не читает).
- **Атомайз.** Публичный реестр существует (заголовок «Выпуски ЦФА — Реестр
  цифровых финансовых активов»), но таблица
  «№ | Эмитент | Тикер ЦФА | Решение о выпуске | Иные документы | Дата выпуска»
  собирается JS: в сыром HTML только правила платформы. XHR страницы удалось
  вскрыть (§9.5) — данные приходят из **открытого JSON-эндпоинта**
  `gw.atomyze.ru/bff-platform/v1/emissions/public`, поэтому Playwright не нужен;
  ссылки на решения подписаны одноразовым токеном.
- **НРД.** Next.js с `__NEXT_DATA__` и публичным GraphQL-шлюзом
  `web.nsd.ru/nsd-web-cms-gateway/public/api/v1/graphql`, но открытого реестра
  решений о выпуске ЦФА на сайте не найдено — только сервисы и новости.
- **Токеон.** При частых запросах подряд отдаёт `HTTP 403` (rate-limit):
  штатная пауза `OIS_REQUEST_PAUSE_SECONDS` и ретраи в `MarketHttpClient`
  обязательны.
- **Сбер / А-Токен.** `dfa.sber.ru` — 3 КБ пустого SPA-стаба (нет ни строк
  каталога, ни `__NEXT_DATA__`), каталог за Сбер ID; `alfabank.ru` отвечает 403
  на неавторизованный запрос. Оба — Tier 4, подключать нечего.

### 9.3 Какие площадки берём в 3А-2

Порядок — по соотношению «сколько данных / стоимость коннектора»:

1. **СПБ Биржа** (`ois.spbexchange.ru`) — 154 решения с номерами (`SPD…`,
   `SPH…`) и прямыми текстовыми PDF, которые уже разбирает `extract-pdfs`.
   Коннектор = `get_text` → `extract_document_links` → PDF в Raw. Нюансы:
   кириллица в URL закодирована (`unquote` перед `external_id`), рядом с PDF
   лежат `.zip`/`.docx` того же решения — берём PDF, архивы только как метаданные.
2. **ВТБ** (`www.vtb.ru/ir/disclosure/dfa/`) — 16 выпусков, HTML + `.zip`.
   Нюансы: распаковка `zipfile`, выбор PDF внутри архива, `external_id` из имени
   файла (`VTB18`), проверка сигнатуры `%PDF-` после распаковки, лимит размера
   как у обычного PDF (≤ 25 МБ), `.sig` не скачивать.
3. **Еврофинанс Моснарбанк** (`efbank.ru`) — 12 решений, простой HTML-список.
   Нюансы: fallback-хост из-за TLS основного домена, формат Word (`.doc`/`.docx`)
   — нужен docx→текст перед существующими правилами извлечения, `.sig` не качать.

Отложено: **НРД** (публичного реестра решений нет), **Сбер** и **А-Токен**
(SPA за авторизацией, WAF 403) — в этом этапе не подключаются.

### 9.4 Что уже подключено в 3А-2 и 3А-4

| Площадка | Коннектор | Документ | Результат живого прогона |
| --- | --- | --- | --- |
| СПБ Биржа | `ingestion/ois/spbexchange.py` (слаг `spbexchange`) | `.zip` → PDF (`ingestion/archive.py`), 1 прямое `.pdf` из 154 решений; `.7z`/`.docx`/`.sign` пропускаются | 15 выпусков = 15 PDF |
| ВТБ | `ingestion/ois/vtb.py` (слаг `vtb`) | `.zip` → PDF, `external_id` из имени архива (`VTB18`, `VTBFI9`) | 15 выпусков = 15 PDF |
| Атомайз | `ingestion/ois/atomyze.py` (слаг `atomyze`) | открытый JSON-каталог постранично; по подписанной ссылке приходит `zip` → PDF, `external_id` = тикер ЦФА | 15 выпусков = 15 PDF |

Снимок HTML-страницы сохраняется в `raw_documents` файлом (`text/html`, SHA-256),
один на площадку в сутки; JSON-каталог Атомайза — в `raw_payload` (детерминирован,
без токенов подписи). Выпуски попадают в `dfa_issues` со статусом
`needs_extraction` и привязанным `document_raw_id`, числа извлекает `extract-pdfs`.

### 9.5 Атомайз: открытый JSON-каталог и zip-решения (этап 3А-4)

Сценарий **А**: Playwright не понадобился — страница реестра рендерится из
публичного BFF-эндпоинта, который отвечает обычному `httpx` (`MarketHttpClient`).

```
GET https://gw.atomyze.ru/bff-platform/v1/emissions/public
    ?status=…(20 значений)&dfaType=DFA1&pageIndex=0&pageSize=15
    &sortBy=issuedAt&sortOrder=DESC
→ {"list": [{company.name.{full,short}, ticker, documents[], issuedAt}],
   "total": 363, "page": {"index": 0, "size": 15, "total": 25}}
```

| Источник | Поле ОИС | Поле DFA Analyzer |
| --- | --- | --- |
| `list[].ticker` | тикер ЦФА (`NDM_TBNK-PP-FIXPRCNT-12.26-55`) | `dfa_issues.external_id` |
| `list[].company.name.short` (fallback `full`) | эмитент | `dfa_issues.issuer_name` |
| `list[].documents[].document.fileName` | имя файла решения | `dfa_issues.title` (+ тикер) |
| `list[].issuedAt` (`2026-12-14T21:00Z`) | дата выпуска в UTC | `dfa_issues.placement_date` (МСК = 15.12.2026) |
| `documents[].document.link` | подписанная ссылка `/files/<uuid>/stream?h=…` | скачивание (в Raw — без токена) |

Нюансы, которые уже учтены в коннекторе:

- параметр `status` **обязателен и повторяется 20 раз** — без него API отдаёт
  `HTTP 400`; `pageSize` принимает до 100, `page.total` — число страниц;
- `UNITED_EMISSION_DOCUMENT` выбирается приоритетно (в `documents[]` бывают
  и другие типы, например `ISSUE_PROGRAM`);
- по `/stream` приходит **zip** (`application/zip`, сигнатура `PK\x03\x04`) с PDF
  решения и `.sig`; архив определяется **по содержимому**, а не по расширению
  (адрес заканчивается на `/stream`), PDF распаковывается `ingestion/archive.py`;
- ссылка подписана одноразовым токеном: без query-строки `/stream` отвечает
  `HTTP 422`, поэтому идемпотентность опирается на `(ois_name, external_id)`
  (тикер), а в Raw пишется стабильный адрес `…/files/<uuid>/stream`;
- просроченная ссылка нового выпуска не роняет шаг: документ логируется,
  выпуск остаётся `needs_extraction` без `document_raw_id`.

Живой прогон `dev.ps1 sync-ois -Source atomyze -Limit 15` (2026-12-10): **15
выпусков и 15 PDF**, все PDF текстовые (21 стр., ~34 тыс. знаков, «РЕШЕНИЕ О
ВЫПУСКЕ ДОЛГОВЫХ ЦИФРОВЫХ ФИНАНСОВЫХ АКТИВОВ»), повторный прогон — `скачано 0,
переиспользовано 15`, дублей в `dfa_issues`/`raw_documents` нет.

