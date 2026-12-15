# Этап 7.1 — техническая разведка недостающих ОИС (реестр ЦБ РФ на 15.12.2026)

**Дата проверки:** 15.12.2026. **Метод:** живые сетевые запросы через
`ingestion.http.MarketHttpClient` (тот же TLS-стек и `MARKET_HTTP_CA_BUNDLE`, что у
коннекторов), плюс проверка обычным браузером (Playwright) для страниц с
JS-challenge; капчи/антиботы не обходились. Продовый код не изменялся, сырые
выгрузки лежат в `storage/recon/` (каталог в `.gitignore`).

## 1. Сверка с реестром ЦБ РФ

**Важно про URL реестра.** Ссылка из задания
`https://www.cbr.ru/vfs/registers/infr/list_OIS.xlsx` отдаёт устаревший файл
(шапка «по состоянию на 01.10.2025», 18 строк). Официальная страница
`https://www.cbr.ru/finm_infrastructure/registry/` ведёт на
`https://www.cbr.ru/vfs/finmarkets/files/supervision/list_ois.xlsx`; файл от
**15.12.2026 (00:00 МСК)** содержит **25 записей** (лист «Реестр ОИС»). Для сверки
использован именно он.

Из 25 записей **23 действующие** (12 уже реализованы + 11 недостающих) и
**2 исключены**:

| Исключённый ОИС | ИНН | Дата включения | Дата исключения |
| --- | --- | --- | --- |
| НКО АО НРД | 7702165310 | 03.08.2023 | **08.10.2026** (решение/запись/прекращение права) |
| АО «Петербургская биржа» (СПбМТСБ) | 7840389730 | 20.08.2026 | **30.11.2026** (решение/запись/прекращение права) |

Таким образом, **НРД и Петербургская биржа отсутствуют в действующем реестре**
(остались только архивные строки с датами исключения). Новых ОИС после
25.06.2026 (Банк ВТБ) в реестре нет.

### Недостающие действующие ОИС (11)

| ОИС | ИНН | ОГРН | Включён в реестр | Официальный сайт из реестра |
| --- | --- | --- | --- | --- |
| Мастерчейн (ООО «Системы распределенного реестра») | 9704063885 | 1217700216360 | 09.03.2023 | https://www.masterchain.ru |
| Еврофинанс Моснарбанк (АО АКБ «Моснарбанк») | 7703115760 | 1027700565970 | 15.06.2023 | www.mosnarbank.ru |
| Т-Банк (АО «ТБанк») | 7710140679 | 1027739642281 | 28.03.2024 | https://www.tinkoff.ru; https://www.tbank.ru/ |
| Токеник (ООО «Токеник») | 9709112399 | 1247700443847 | 26.11.2024 | https://tokenique.org/ |
| БКС (ООО «Компания Брокеркредитсервис») | 5406121446 | 1025402459334 | 06.03.2025 | https://bcs.ru/ |
| Банк Синара (АО Банк Синара) | 6608003052 | 1026600000460 | 14.08.2025 | www.sinara.ru |
| Газпромбанк («Газпромбанк» (АО), Банк ГПБ) | 7744001497 | 1027700167110 | 26.09.2025 | https://www.gazprombank.ru |
| СТАТУС (АО «Регистраторское общество «СТАТУС») | 7707179242 | 1027700003924 | 11.12.2025 | www.rostatus.ru; https://platform.rostatus.ru; https://www.dfa.rostatus.ru |
| Спутник ЦФА (ООО «Спутник ЦФА») | 9716000248 | 1247700609166 | 15.05.2026 | sputnik-cfa.ru |
| Озон Банк (ООО «ОЗОН Банк») | 9703077050 | 1227700133792 | 18.06.2026 | https://finance.ozon.ru |
| Волтари (АО «Волтари») | 9722114860 | 1267700137429 | 18.06.2026 | https://dfa.vaultary.ru; https://depo.vaultary.ru |

## 2. Сводная матрица недостающих ОИС

| ОИС | ИНН | URL раскрытия / источник | Формат | Выпусков сейчас | Открытые книги | Сложность | Wave |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Газпромбанк | 7744001497 | https://www.gazprombank.ru/personal/page/cfa/ | Next.js SSR: JSON внутри `__NEXT_DATA__` + `.7z` (PDF+подписи) | **1010** решений (20.07.2026 — 15.12.2026); на экране 5 + «Показать ещё» | нет (витрина предложений — в приложении) | **M** | **1** |
| СТАТУС | 7707179242 | https://www.dfa.rostatus.ru/api/v1/public-offers (SPA `/public-offers`) | **JSON API** (GET, без авторизации) | 6 офферов (`total: 7`); по базе ЦФА.РФ — 18 исторических записей | да: статусы 2/3 («Ожидание размещения»/«Сбор заявок»), даты сбора заявок в `issue` | **S** | **1** |
| Мастерчейн | 9704063885 | https://www.masterchain.ru/disclosure/resheniya-o-vypuske/ | HTML + PDF + `.sig`, пагинация `?PAGEN_1=2..5` | ≈29–30 (5 стр. × 6; по базе ЦФА.РФ — 29), 2023-06 — 2024-12 (архив) | нет | **S** | **2** |
| Еврофинанс Моснарбанк | 7703115760 | https://efbank.ru/finassets/release_dfa/ (домены реестра недоступны) | HTML + DOC/DOCX/PDF + `.sig` | 8 документов решений (САТ×4, UOMZ, ЕФМНБ, НОВИКОМ×2; ЦФА.РФ — 9), 2024 | нет | **M** | **2** |
| Спутник ЦФА | 9716000248 | https://ui.sputnik-cfa.ru/registry-dfa + `POST .../api/dfa-gw/api/FinancialAsset/list` | **JSON API** (POST, без авторизации) + Angular SPA | **0** (`{"data":[],"totalCount":0}`) | нет | **S** (API готов, данных нет) | **3** |
| Т-Банк | 7710140679 | https://www.tbank.ru/invest/promo/dfa/ (витрина); раскрытия решений не найдено | Закрыто: витрина в приложении, платформа — Атомайз | нет публичных | нет | **L** | **3** |
| Токеник | 9709112399 | https://tokenique.org/ (лендинг); ЛК `client.prod.tokenique.app` | Закрыто: Angular SPA + ЛК, публичных API нет | нет публичных | нет | **L** | **3** |
| БКС | 5406121446 | https://bcs.ru/dfa/legal (только правила) | SPA + Servicepipe JS-challenge (Playwright проходит); решений нет | 0 публичных решений | нет | **L** | **3** |
| Банк Синара | 6608003052 | https://sinara.ru/raskrytie-informacii (раздела ЦФА нет) | Выпусков нет / не опубликовано | 0 | нет | **L** | **3** |
| Озон Банк | 9703077050 | https://finance.ozon.ru/promo/dfa/landing → `cfahub.ru/information` | Выпусков нет: ЦФА ООО «ОЗОН Капитал» раскрываются на уже подключённой ЦФА ХАБ | 0 своего ОИС | нет | **L** | **3** |
| Волтари | 9722114860 | https://dfa.vaultary.ru/documents (только правила/тарифы) | HTML + PDF; каталога выпусков нет (`/api/issues` → 404) | 0 | нет | **L** | **3** |

## 3. Технические карточки ОИС

### 3.1. Газпромбанк (ИНН 7744001497)

**Проверено**
- `GET https://www.gazprombank.ru/personal/page/cfa/` → **200**, `text/html`, 1 284 490 b,
  `server: nginx`, Next.js (`__NEXT_DATA__`, `<div id="__next">`). TLS проходит с
  проектным `MARKET_HTTP_CA_BUNDLE`.
- `GET https://www.gazprombank.ru/about/disclosure/` → 200; в навигации есть вкладка
  «Цифровые финансовые активы», но в её `__NEXT_DATA__` решений нет (0 вхождений
  `GPBF`/`Reshenie-o-vypuske`) — **фактический список решений публикуется на
  `/personal/page/cfa/`** (раздел «Решения о выпуске цифровых финансовых активов»).
- `robots.txt` → 200 (20 899 b); `sitemap.xml` → 200 (sitemapindex:
  `upload/sitemap/generated_pages.xml` — 2 427 URL, `upload/sitemap/pages.xml` — 7).
- `GET /_next/data/<buildId>/personal/page/cfa.json` → 200, **0 байт** (JSON не
  отдаёт) → разбирать `__NEXT_DATA__` из HTML.

**Найденный JSON/структура**
- В `__NEXT_DATA__` все документы уже в HTML: путь
  `props.initialProps.pageProps.blocks[5].block.tabs[2].blocks[0].block.items` —
  **1010 объектов**. Пример одного элемента:
  `{"id":"8186245","fileId":"75507249","src":"/upload/files/iblock/bd1/3oqpatkw04ag07ed05cnq0ketfcy4b1c/Reshenie-o-vypuske-TSFA-GPBF_365_16122026_00002.7z","name":"Решение о выпуске ЦФА GPBF-365-16122026-00002","extension":"7z","size":{"value":4.2,"measurement":"Мб"},"createdAt":"2026.12.15 13:42:02"}`.
- Диапазон `createdAt`: **20.07.2026 09:06 — 15.12.2026 13:42**. На экране — 5
  последних + кнопка «Показать ещё» (пагинация клиентская, все 1010 уже в HTML).
- Формат: только `.7z` (~4.2–5 МБ). Контрольный архив
  `.../Reshenie-o-vypuske-TSFA-GPBF_365_16122026_00002.7z` скачан (4 423 992 b,
  сигнатура `7z\xbc\xaf'\x1c`), внутри по `tar -tf` (libarchive/bsdtar) 3 записи:
  `Решение о выпуске ЦФА GPBF-365-16122026-00002.pdf`, `...pdf..sig`, `...pdf.sig`
  (имена в CP866). `ingestion/archive.py` умеет только ZIP → для `.7z` нужен
  `py7zr`/`libarchive`.

**Ограничения/доступность**
- WAF/JS-challenge нет; маркер `captcha` — ложное срабатывание по текстам скриптов.
- Открытых книг на сайте нет: «Витрина предложений — в приложении»; перед покупкой
  предлагается ознакомиться с Решением о выпуске.
- Telegram: ссылка `https://t.me/gazprombank` (7 постов, 87.5K подписчиков,
  0 анонсов ЦФА по парсеру).

**Итог:** 1010 решений, JSON уже в SSR-HTML, решения — `.7z`. **Wave 1, сложность M**
(парсинг простой; работа — распаковка 7z, лимиты и инкремент по объёму).

### 3.2. СТАТУС (ИНН 7707179242)

**Проверено**
- `GET https://www.dfa.rostatus.ru/` → 200 (52 333 b, `server: QRATOR`), Vue SPA
  (`<div id="app">`), JS `themes/status-cfa/assets/js/app.29dd15e1.js` (1.55 MB);
  в нём 174 пути `/api/v1/...` (auth/profile/keys/offers/issues/orders/…).
- `robots.txt` и `sitemap.xml` отдают тот же SPA-HTML (200, 52 108 b) — реальных
  robots/sitemap нет.
- Публичные JSON без авторизации (через `MarketHttpClient`):
  - `GET https://www.dfa.rostatus.ru/api/v1/public-offers` → **200, application/json,
    173 029 b**. Ключи: `offers` (6), `total` (7), `issuers` (4), `types` (2),
    `ranges` (`minUnitCost`, `maxUnitCost`, `minPackageCost`, `maxPackageCost`,
    `minPublishDate: "2025-12-15 15:36:02"`, `maxPublishDate: "2026-11-12 12:40:02"`).
    `?page=2` и `?per_page=100` игнорируются (тот же ответ).
  - `GET https://www.dfa.rostatus.ru/api/v1/layout` → **200, 5 469 b**: подписи
    статусов (`"2":"Ожидание размещения"`, `"3":"Сбор заявок"`, `"5":"Размещен"`,
    `"6":"Выпуск состоялся"`, `"7":"Погашен"`, …), `cfa_types_labels`, PDF-ссылки
    (`comission_rates_link`, `cfa_descriptions` — шаблоны смарт-контрактов).
  - `GET /api/v1/offers/` → 403 JSON (нужна авторизация).

**Поля и пример**
- Оффер: `id, uuid, issue_id, quantity, price, published_at, deadline,
  min_investment_sum, max_investment_sum, holder_id, holder_type, status,
  created_at, updated_at, investors_count, issue`.
- `issue`: `id, uuid, issuer_id, status, ticker, type, quantity, price,
  start_of_collection, end_of_collection, start_of_secondary_market, deadline,
  issue_volume, ransom_min_percent, income_rate, coupon_income_rate,
  coupon_percent_periods[], start_repayment, description, scope_of_rights,
  release_restrictions, ensuring_rights, release_conditions, collected_sum,
  issuer{...}, decision{...}`.
- Пример (offer id 4): `issue.ticker = "OEH-2-MC-032027-0005"`,
  `price = "1000.00"`, `start_of_collection = "2026-03-16T09:00:00Z"`,
  `end_of_collection = "2026-03-30T13:00:00Z"`,
  `deadline = "2027-03-30T15:00:00Z"`, `coupon_income_rate = "25.00"`,
  `income_rate = "0.00"`, `coupon_percent_periods` — график купонов,
  `decision.file_name = "Решение_о_выпуске_ЦФА_Энерготех_фин_1.pdf"`,
  `decision.path = "https://dfa.rostatus.ru/storage/app/uploads/public_files/...pdf"`,
  `issuer.name = "ООО \"ЭНЕРГОТЕХ\""`.
- Статусы 6 офферов: 3, 3, 2, 2, 3, 2; даты сбора заявок 2026-03-16 … 2026-09-18.
  На 15.12.2026 даты уже прошли, но статусы остаются 2/3 — витрина, похоже, не
  переводит их автоматически (в API есть `status`, `start_of_collection`,
  `end_of_collection`, `deadline`).

**Ограничения/доступность**
- Заголовок `server: QRATOR`, но активного челленджа нет: 200 и для HTML, и для
  JSON; TLS OK с проектным bundle. Витрина — `https://www.dfa.rostatus.ru/public-offers` (SPA).
- Открытые книги: **да** (статусы 2/3, даты сбора заявок). Telegram-ссылок нет.
- Публичный API отдаёт только 6 текущих/публичных офферов; более широкий архив
  (18 записей по базе ЦФА.РФ) через публичный API не найден.

**Итог:** **Wave 1, сложность S** — один GET JSON без авторизации: тикер, ставка,
график купонов, PDF решения и сроки сбора заявок.

### 3.3. Мастерчейн (ИНН 9704063885)

**Проверено**
- `GET https://www.masterchain.ru/` → 200 (59 197 b, `Apache/2.4.71 (Debian)`,
  Bitrix, статический HTML, без SPA и WAF).
- `robots.txt` → 200 (26 b): `User-agent: * / Disallow: /`; `sitemap.xml` → 200
  (sitemapindex: `sitemap-files.xml` — 10 loc, `sitemap-iblock-3.xml` — 30 loc).
- `GET https://www.masterchain.ru/disclosure/` → 200; разделы: «Решения о выпуске»
  (`/disclosure/resheniya-o-vypuske/`), «Документация», «Правила», «Тарифы»;
  на странице раскрытия рядом лежат PDF решений и `.sig`-подписи.
- `GET https://www.masterchain.ru/disclosure/resheniya-o-vypuske/` → 200 (53 856 b):
  **6 PDF + 6 `.sig` на страницу**; ссылки вида
  `/upload/iblock/817/z1vu53pm84lwdp3rpfdjlgg5q1dey933.pdf`, подписи
  `/upload/iblock/6b0/5h11c91il83s3vufqm0b2lo2n1m83puq.sig`; текст строки:
  «pdf 81 КБ Решение о выпуске ЦФА от 24.12.2024 ПАО Банк ВТБ 25.12.2024 11:00:00».
  Эмитенты: ПАО Банк ВТБ, АО «Экспобанк», ООО «КНС ГРУПП», ООО «Банк Раунд»,
  ООО «БИТРИВЕР РУС», ООО «ЯФТ Система», ООО «Инко-Энерго», ОАО «РЖД» и др.
- Пагинация: ссылки `?PAGEN_1=2..5` (5 страниц × 6 PDF). Проверена стр. 5:
  27.12.2023 — 15.06.2023. Итого **≈29–30 решений**; свежайшее — 24.12.2024
  (дальше архив, новых нет). По базе ЦФА.РФ: `platform=Мастерчейн` → `найдено: 29`,
  `элементов: 27`.

**Ограничения/доступность**
- JSON API нет; HTML статический, PDF скачиваются напрямую (без WAF/капчи).
  TLS OK с проектным bundle. Открытых книг нет. Ссылок на Telegram на сайте нет.

**Итог:** **Wave 2, сложность S** — простая пагинация HTML + PDF + `.sig`; но данные
не обновляются с декабря 2024 (низкая актуальность).

### 3.4. Еврофинанс Моснарбанк (ИНН 7703115760)

**Проверено**
- Домены из реестра сейчас не работают: `https://www.mosnarbank.ru/` → **502**
  (редирект на `http://www.mosnarbank.ru/mosnarbank/`); `robots.txt` (200) указывает
  `Host: https://www.evrofinance.ru/`. `https://www.evrofinance.ru/` не проходит
  TLS-проверку проектным bundle (`unable to get local issuer certificate`), при
  `verify=False`: 302 → `http://www.evrofinance.ru/mosnarbank/` → **502**;
  `http://www.evrofinance.ru/` тоже 502.
- Фактически рабочий сайт: **`https://efbank.ru/`** (титул «Моснарбанк — … ЦФА …»,
  TLS OK с проектным bundle, статический HTML).
- `GET https://efbank.ru/finassets/release_dfa/` → **200** (36 077 b, статический
  HTML, без SPA/WAF), заголовок «Архив Решение о выпуске ЦФА», раздел «Решение о
  выпуске цифровых финансовых активов» + «Подпись Решения …».
- `http://efbank.ru/sitemap-files.xml` → 200 (434 loc), в нём
  `/finassets/release_dfa/` и англ. `/eng/finassets/release_dfa/`; других
  архивных страниц нет.

**Документы (на странице 8 решений + 3 `.sig`)**
- `Решение о выпуске ЦФА_НОВИКОМ_191224.doc` (+ `.doc.sig`) — НОВИКОМ, 19.12.2024
- `Решение о выпуске ЦФА_НОВИКОМ.doc` (+ `.doc.sig`)
- `Решение о выпуске ЦФА АО АКБ ЕВРОФИНАНС МОСНАРБАНК от 18.03.2024.docx` (+ `.docx.sig`) — ЕФМНБ-01-032024
- `release_dfa_САТ-04-03-2024.pdf`, `САТ-03-03-2024.pdf`, `САТ-02-03-2024.pdf`,
  `САТ-01-03-2024.pdf` — САТ-01..04-03-2024-ЕФМНБ
- `release_dfa_UOMZ1-1223.pdf` — UOMZ1-12.23
- Форматы смешанные: `.doc`/`.docx`/`.pdf`; `extraction.reader` (PyMuPDF) покроет
  только PDF → для DOC/DOCX нужен отдельный путь извлечения.
- По базе ЦФА.РФ: `platform=Еврофинанс Моснарбанк` → `найдено: 9`, `элементов: 6`
  (серии свёрнуты).

**Ограничения/доступность**
- Открытых книг нет; архив 2024 года. Telegram-ссылок на странице нет.
  Сложность: **Wave 2, M** (статическая страница простая, но сломанный домен из
  реестра, TLS-цепочка `evrofinance.ru` не валидируется проектным bundle и
  смешанные DOC/DOCX/PDF).

### 3.5. Спутник ЦФА (ИНН 9716000248)

**Проверено**
- `GET https://sputnik-cfa.ru/` → 200 (119 450 b, `server: envoy`, Next.js
  статический экспорт, `__NEXT_DATA__`), 16 PDF-документов (Правила ИС ООО «Спутник
  ЦФА» от 10.04.26.pdf, Тарифы вер. 2.0 от 03.08.26.pdf, регламенты, руководство ЛК
  Инвестора), ссылка на ЛК `https://ui.sputnik-cfa.ru/`.
- `robots.txt`, `sitemap.xml` → 404 (Next 404). Решений о выпуске на лендинге нет.
- `https://ui.sputnik-cfa.ru/` — Angular SPA (envoy; `<app-root>`, `main.3a7c0f9c5e18592e.js`
  12.2 MB). `GET https://ui.sputnik-cfa.ru/assets/config/appsettings.json` (1 346 b):
  `stsServer: https://auth.sputnik-cfa.ru`, `registryServer: https://ui.sputnik-cfa.ru/api/registry-gw`,
  `dfaServer/dfaIssuerServer: https://ui.sputnik-cfa.ru/api/dfa-gw`,
  `notificationServer: .../api/notification-gw`, `integrationServer: .../api/integration`,
  `publicServer: https://ui.sputnik-cfa.ru`, `marketServer: https://market.sputnik-cfa.ru/`,
  `wsServer: https://ui.sputnik-cfa.ru/ws/signalr`, `reportsServer`, `finservice`.
- Публичная страница «РЕЕСТР ВЫПУСКОВ»: `https://ui.sputnik-cfa.ru/registry-dfa`
  (без логина; текст «Доступны только квалифицированным инвесторам»; колонки
  «Уникальный номер / Эмитент / Утвержден / Выпуск / Объем выпуска, шт / Цена
  приобретения / Статус», сейчас «Нет данных»).
- XHR из браузера:
  `POST https://ui.sputnik-cfa.ru/api/dfa-gw/api/FinancialAsset/list`,
  `Content-Type: application/json`,
  тело `{"page":1,"size":20,"sort":[{"direction":2,"fieldName":"issueRequestApproveDate"}],"searchString":"","qualifiedInvestorsOnly":false,"states":[]}`
  → 200 `application/json` `{"data":[],"totalCount":0}`. Проверено напрямую
  `MarketHttpClient.post_text` с тем же телом → 200, тот же ответ (без
  Authorization/куки).
- В скомпилированном `main.js` остались dev/demo-строки `*.ois-demo.spbexchange.ru`
  (white-label платформы СПБ Биржи, `dawn_ui`, «Заря»), но в браузере запросы идут
  через `ui.sputnik-cfa.ru/api/dfa-gw/...` согласно `appsettings.json`.
- TLS OK с проектным bundle; на UI подключён Yandex SmartCaptcha, но реестр отдаётся
  без капчи; вход — OIDC `auth.sputnik-cfa.ru` (clientId `dawn_ui`).
- Открытых книг/выпусков сейчас нет (`totalCount: 0`). Telegram-ссылок на лендинге нет.

**Итог:** **Wave 3 (пустые)**, сложность **S** — API-контракт уже известен;
подключать, когда появятся первые выпуски (проверить повторно в следующем спринте).

### 3.6. Токеник (ИНН 9709112399)

**Проверено**
- `GET https://tokenique.org/` → 200 (1 212 b, `server: openresty`, Angular SPA
  `<app-root>`, `main-LAP7PDKG.js` + 7 chunks). `robots.txt` и `sitemap.xml` отдают
  тот же SPA-стаб (200, 1 212 b) — реальных robots/sitemap нет.
- В `main-LAP7PDKG.js`: `basePath: "https://api.tokenique.org"`,
  `loginUrl: "https://client.prod.tokenique.app/"`; публичный лендинг — только
  маркетинг и формы (контакты, FAQ), каталога выпусков/решений нет.
- `https://api.tokenique.org/` → 404 JSON NestJS:
  `{"message":"Cannot GET /","error":"Not Found","statusCode":404}` (так же
  `/health`, `/healthcheck`, `/swagger`, `/swagger/v1/swagger.json`, `/openapi.json`,
  `/api/v1/` — 404). `https://gateway.prod.tokenique.app/` → 404 без тела.
- `https://client.prod.tokenique.app/` → 200 (18 897 b, Angular CFT UI `cfto-root`,
  `connection-config.js` → `backendUrl: 'https://gateway.prod.tokenique.app'`); маршруты
  `admin/*`: `tokens`, `documents`, `contractors`, `announcements`, `auth` — требуют
  входа (`fetchMe()` → редирект на логин).
- Документов решений на публичном сайте нет; ссылок на Telegram нет.

**Итог:** **Wave 3, сложность L** — публичных данных о выпусках нет; закрытый
личный кабинет (CFT) и API без публичных эндпоинтов.

### 3.7. БКС (ИНН 5406121446)

**Проверено**
- `GET https://bcs.ru/` через `MarketHttpClient` → 200, но это **Servicepipe
  JS-challenge**: 2 150 b, `<js-challenge-loader>`, скрипты
  `servicepipe.tech/loaders/ea4f1e8a….js` и `/static/checkjs/…`, `get_location()` →
  `https://bcs.ru/xpvnsulc/?back_location=…`, `is_captcha: false`. `robots.txt` и
  `sitemap.xml` без браузера → **403** (`Доступ ограничен — 403`, 15 293 b).
- В обычном браузере (Playwright) JS-challenge проходится без капчи: `https://bcs.ru/`
  → 200 (титул «Инвестиционная компания БКС Мир Инвестиций»), на главной упоминаний
  «ЦФА» нет; `robots.txt`/`sitemap.xml` доступны (sitemapindex из 5 файлов:
  `sitemap-markets.xml` 3 519 loc, `sitemap-foryou.xml` 206, `sitemap-faq.xml` 1 100,
  `sitemap-education.xml` 30, `sitemap-other.xml` 135).
- В sitemap найден единственный «ЦФА»-адрес: **`https://bcs.ru/dfa/legal`**
  («Раскрытие информации по ЦФА»): только 3 PDF —
  `https://shared.storage.bcs.ru/static/bcs/ois-rules.pdf` («Правила ОИС ООО Компания
  БКС»), `information-security-info-system-requirements.pdf`,
  `information-security-exchange-operator-requirements.pdf`, плюс ссылки на
  `/regulatory-table` и `broker.ru/disclosure`. **Списка решений о выпуске нет.**
- `https://bcs.ru/dfa` → редирект на главную; `https://bcs.ru/cfa` → 404 (после
  прохождения JS-challenge); `cfa.bcs.ru`, `dfa.bcs.ru`, `ois.bcs.ru`, `bcs-cfa.ru`
  — DNS не резолвятся; `assets.bcs.ru` резолвится, но отдаёт 403/просроченный
  сертификат (в проектный bundle не входит).
- Telegram: на сайте ссылок не проверено из-за challenge, но канал `bcs_express`
  проверен отдельно: 20 постов, 0 анонсов ЦФА.

**Итог:** **Wave 3, сложность L** — контент за Servicepipe JS-challenge (нужен
Playwright), а публично опубликованы только правила ОИС, решений о выпуске нет.

### 3.8. Банк Синара (ИНН 6608003052)

**Проверено**
- `GET https://www.sinara.ru/` → 200 (редирект на `/chastnym-licam`, 379 378 b,
  `server: nginx`, Bitrix-вёрстка); `robots.txt` 200 (4 001 b), `sitemap.xml` 200
  (153 021 b, 843 loc), TLS OK с проектным bundle.
- `GET https://sinara.ru/raskrytie-informacii` → 200 (319 091 b): разделы
  «Раскрытие информации» (регулятивные цели, ПУРЦБ, внутренние документы, отчётность,
  инсайдеры), **раздела ЦФА нет**; в sitemap совпадения только по `raskrytie-*`.
- Пресс-релиз 19.08.2025
  `https://sinara.ru/press-centr/news/2025/bank-sinara-vklyuchen-v-reestr-operatorov-platform-tsfa`:
  «14 августа Банк России включил Банк Синара в реестр информационных систем, в
  которых осуществляется выпуск цифровых финансовых активов, а также согласовал
  правила платформы Банка» (комментарий директора по развитию ЦФА Ильи Хабарова).
  Ссылки на платформу/раскрытие решений в релизе нет.
- `https://cfa.sinara.ru/`, `https://dfa.sinara.ru/` — DNS не резолвятся;
  `https://sinara.ru/cfa`, `/tsfa` → 404 (Bitrix-страница 404 с Yandex SmartCaptcha).
- Telegram-ссылок на сайте не найдено.

**Итог:** **Wave 3, сложность L** — публичных решений о выпуске и каталога ЦФА на
сайте нет (только релиз о включении в реестр).

### 3.9. Озон Банк (ИНН 9703077050)

**Проверено**
- `GET https://finance.ozon.ru/` → 200 (307 550 b, `server: nginx`), SPA-сборка
  (immutable-чанки `cdn2.ozone.ru/.../bozon-fe-*`), документов нет;
  `robots.txt` → 200 (1 305 b), `sitemap.xml` → 404 (570 185 b SPA-страница 404).
- `GET https://finance.ozon.ru/promo/dfa/landing` → 200 (286 362 b), титул
  «Цифровые финансовые активы (ЦФА) от Ozon Банк». Ключевой текст страницы:
  «Цифровые финансовые активы (ЦФА) выпускает ООО «ОЗОН Капитал». Решения о выпуске
  ЦФА см. на сайте платформы ЦФА ХАБ **cfahub.ru/information**». Ссылки:
  `/documents/dfa_tariff` (→ PDF `cdn1.ozone.ru/s3/ob-landing/static/docs/ecom/products/dfa/ЦФА_28102026.pdf`,
  1 749 091 b), `/docs/disclosure`, `/docs/purcb-disclosure`, `https://cfahub.ru/information`.
- `GET https://finance.ozon.ru/docs/disclosure` → 200 (85 397 b): обычное раскрытие
  банка (уведомления о реорганизации, существенные факты, перечень инсайдерской
  информации — 4 PDF), **решений о выпуске ЦФА нет**.
- Своего каталога выпусков/решений на finance.ozon.ru не найдено; эмитент ЦФА —
  ООО «ОЗОН Капитал», площадка — ЦФА ХАБ (коннектор `cfahub` уже реализован).
- Telegram-ссылок на лендинге не найдено.

**Итог:** **Wave 3 (пустые/закрытые), сложность L** — отдельный коннектор Озон
Банка не нужен: раскрытие ЦФА ООО «ОЗОН Капитал» идёт через уже подключённую ЦФА ХАБ.

### 3.10. Волтари (ИНН 9722114860)

**Проверено**
- `GET https://dfa.vaultary.ru/` → 200 (69 289 b, `server: istio-envoy`, Next.js
  App Router), `https://dfa.vaultary.ru/documents` → 200 (41 493 b): 4 PDF через
  `/api/documents/file/...` (`Vaultary_rules.pdf`, `Vaultary_plans.pdf`,
  `Vaultary_NAUFOR.pdf`, `Cookie_policy.pdf`); раздел `/news` (15+ записей, в т.ч.
  «Уведомление о техническом сбое» 14.10.2026 и «Волтари вступило в ассоциацию
  НАУФОР» 13.11.2026). Каталога выпусков/решений нет.
- `robots.txt` и `sitemap.xml` → 404 (Next 404, 5 206 b).
- Проверка API: `GET /api/issues`, `/api/offers`, `/api/v1/issues` → **404**
  `{"message":"Route not found \"/api/issues\""}` (istio-envoy). В JS-чанках
  найдены только `/api/contact-request`, `/api/documents/file`, `/api/media/file`.
- `https://depo.vaultary.ru/` → 200 (111 183 b, Next.js): «Vaultary — цифровой
  депозитарий первого уровня», документы `/api/depo-documents/file/...` (Условия,
  Тарифы, Свидетельство НАУФОР); на странице ссылка на реестр ЦБ «Сведения об
  АО «Волтари» внесены Банком России в реестр цифровых депозитариев».
- Telegram: ссылка `https://t.me/web3technews` (Web3 Tech: новости, 17 постов,
  781 подписчик, 0 анонсов ЦФА по парсеру).
- По базе ЦФА.РФ платформы «Волтари» в списке 15 площадок нет.

**Итог:** **Wave 3, сложность L** — публичных выпусков/решений нет; только правила
и документы на Next.js-сайте, API каталога отсутствует (404).

### 3.11. Т-Банк (ИНН 7710140679)

**Проверено**
- TLS: сайт `tbank.ru` не проходит проверку с `certifi`/голым httpx
  (`self-signed certificate in certificate chain`), но с проектным
  `MARKET_HTTP_CA_BUNDLE` работает (как и остальные ОИС).
- `GET https://www.tbank.ru/` → 200 (2 337 419 b, шуточный `server: MSX Turbo R
  (R900) Web Server 1.13`), `robots.txt` 200 (31 824 b), `sitemap.xml` 200 (3 715 b,
  26 дочерних sitemap).
- `GET https://www.tbank.ru/invest/promo/dfa/` → 200 (1 338 457 b), титул
  «Инвестируйте в ЦФА в Т-Банк Инвестициях»: маркетинг, таблица эмитентов/выпусков
  (ГК Эталон / FINN FLARE / Ресторан Self Edge Japanese и др.), декларация о рисках
  и политика ПД (2 PDF); **списка решений о выпуске нет**.
- `GET https://www.tbank.ru/invest/promo/dfa/for-issuer/` → 200 (1 238 676 b):
  документы платформы — «Правила информационной системы» (`atomyze-site-static.t-static.ru/documents/Pravila-informacionnoy-sistemy.pdf`),
  «Регламент взаимодействия с пользователями платформы Атомайз», «Тарифы на
  пользование Платформой» — то есть **техплатформа Т-Банка — Атомайз**; текст: «Атомайз —
  платформа для выпуска ЦФА». PDF «Памятка по раскрытию информации эмитентами ЦФА»
  (`cdn.tbank.ru/static/pages/files/c4d2daba-3f94-4461-bae8-dfc14d69980e.pdf`, 5 стр.)
  — общая памятка без адреса раскрытия решений Т-Банка.
- Проверенные URL раскрытия решений → 404: `/invest/dfa/`, `/about/disclosure/`,
  `/invest/disclosure/`, `/invest/promo/dfa/disclosure/`, `/cfa/`, `/docs/`.
- В `sitemap.xml` (26 дочерних, >2 500 URL) и `invest/help/sitemap.xml` (208 loc)
  страниц с «dfa/cfa/раскрытие/решения» нет (только маркетинг и рынки).
- Telegram: `tbank` (11 постов, 331K, 0 анонсов), `tb_invest_official` (17 постов,
  515K, 2 срабатывания парсера — это дайджесты «Начинаем день инвестора», шум).

**Итог:** **Wave 3, сложность L** — публичной витрины решений нет (витрина/решения — в
приложении Т-Банк Инвестиций); платформа выпуска — Атомайз.

## 4. Telegram-каналы и радар анонсов

**Как проверялось.** Веб-превью `https://t.me/s/<username>` через `MarketHttpClient`
(HTTP 200 даже для несуществующих каналов — поэтому дополнительно проверялись
`<title>` и наличие `.tgme_widget_message`), разбор через
`ingestion.announcements.telegram.parse_channel_page`, классификация через
`domain.upcoming.parse_announcement` и контрольный
`scripts.sync_upcoming --dry-run` (с временно переданным `UPCOMING_TG_CHANNELS`;
БД не менялась: в `placement_announcements` остались только 2 записи `tg:cfa_rf` от
14.12.2026). Официальные Telegram-ссылки на сайтах найдены только у четырёх ОИС:
`gazprombank`, `tbank`, `tb_invest_official` (страница ЦФА Т-Банка), `web3technews`
(Волтари/Vaultary). У Мастерчейна, Еврофинанса, Токеника, БКС, Синары, СТАТУСа,
Спутника и Озона ссылок на Telegram в публичных разделах нет.

### Проверенные каналы (все t.me/s отдают HTTP 200)

| Канал | Название | Подписчиков | Постов | Анонсов (парсер) | Оценка |
| --- | --- | --- | --- | --- | --- |
| **cfa_rf** | ЦФА в РФ | 5.81K | 20 | **2** | **Полезный профильный**: «Токеон и Гознак готовятся выпустить УЦП на право получения золота» (08.12.2026), «Termoland снова выходит на рынок ЦФА. 12-й выпуск» (22,5%, сбор заявок 27.11–02.12.2026) |
| tb_invest_official | Т-Банк Инвестиции | 515K | 17 | 2 | Шум: оба срабатывания — дайджест «Начинаем день инвестора» (курсы/отчёты), не ЦФА |
| t_analytics_official | Аналитика Т-Банк Инвестиций | 71.4K | 16 | 2 | Шум: «Как защитить портфель…» и «Какие ОФЗ купить в декабре» |
| cbonds | Cbonds | 34.9K | 20 | 1 | Шум: «Дефолты и реструктуризации на облигационном рынке РФ» |
| IPO_SPO_Cbonds | Cbonds: IPO/SPO | 2.85K | 20 | 3 | Шум: IPO/pre-IPO «Цифровые привычки», допэмиссия акций ВТБ |
| investfundsru | InvestFunds \| ПИФы | 7.27K | 20 | 1 | Шум: паи БПИФ на вечерних торгах |
| gazprombank | Газпромбанк | 87.5K | 7 | 0 | Корпоративные новости, ЦФА-анонсов нет |
| tbank | Т-Банк | 331K | 11 | 0 | Корпоративные новости |
| web3technews | Web3 Tech: новости | 781 | 17 | 0 | Новости вендора, анонсов размещений нет |
| bcs_express | БКС Экспресс | 55.7K | 20 | 0 | Рыночные новости |
| sberbank | Сбер | 719K | 12 | 0 | — |
| alfabank | Альфа-Банк | 983K | 4 | 0 | — |
| vdo_news | ВДО Новости | 125 | 20 | 0 | Мало подписчиков, анонсов не распознано |
| frank_media | Frank Media | 32.4K | 14 | 0 | Общие новости |
| minfin | Минфин России | 49.3K | 16 | 0 | — |
| dolg_rf | Долг.РФ | 2 | 20 | 0 | — |
| cifradep | Департамент цифровалют | 400 | 19 | 0 | Профильный, но анонсов не распознано |
| amlcifcom | ЦИФКОМ | 629 | 13 | 0 | — |
| hodlim_tech | Ходлим | 33 | 5 | 0 | — |

**Пустые / несуществующие (0 постов в `t.me/s/`)**: `tokeon` (титул «Токеон», 0
постов), `atomyze`, `cfahub` (титул «CFAHUB.ru», 0 постов), `vtb`, `spbexchange`,
`nsd`, `cbrf_official`, `cfa_ru`, `cfa_russia`, `digital_assets`, `tokenization`,
`tokenization_ru`, `vdo_club`, `bonds_news`, `cbonds_news`, `bcs_invest`,
`investfutures`, `frankrg`, `cbrpress`, `ashmanov_digital`, `cbonds_ru`, `cbonds_ipo`,
`bonds_ipo`, `pre_ipo`, `vdo_ipo`, `ExpertyBP`. Отдельно отмечены мелкие
нерелевантные «сквоттеры» с 1 подписчиком/1 постом: `cfa_news`, `cfa_analytics`,
`cfa_market`, `dfa_news` (титул «Cfa3») — не использовать.

### Контрольный dry-run

Команда (с временным env, файлы не менялись):

```powershell
$env:UPCOMING_TG_CHANNELS='["cfa_rf","tb_invest_official","t_analytics_official","cbonds","IPO_SPO_Cbonds","investfundsru"]'
uv run --directory backend python -m scripts.sync_upcoming --dry-run `
  --source tg:cfa_rf,tg:tb_invest_official,tg:t_analytics_official,tg:cbonds,tg:IPO_SPO_Cbonds,tg:investfundsru
```

Итог dry-run: постов 113, анонсов 11, «новых» 9, сматчено с эмитентами 2 (оба —
ложные: дефолты/IPO), с выпусками ОИС 0. Реально профильные анонсы ЦФА даёт только
**`cfa_rf`** (2 из 2 извлечённых). Остальные 9 «анонсов» — общерыночные новости
(дайджесты, ОФЗ, IPO, ПИФы).

**Рекомендация:** `UPCOMING_TG_CHANNELS` **оставить `["cfa_rf"]`**. Расширять список
на `tb_invest_official`, `t_analytics_official`, `cbonds`, `IPO_SPO_Cbonds`,
`investfundsru` без доработки правил `domain.upcoming` (фильтр по явному контексту
ЦФА/ОИС) нецелесообразно — это даёт 9 ложных срабатываний на 11.

## 5. Открытые агрегаторы рынка ЦФА

### 5.1. ЦФА.РФ (`https://xn--80a3bf.xn--p1ai/`)

- Главная: 200 (85 420 b, nginx 1.30.9, SPA `<div id="root">`, `tg: CFA_RF`).
  Страница **«База выпусков ЦФА»**: `https://xn--80a3bf.xn--p1ai/baza/cfa-releases.html`
  (открыта, «Без регистрации и СМС», предупреждение «Данные показаны из резервной
  копии… задержка до суток»).
- Публичный JSON (XHR из страницы):
  `GET https://xn--80a3bf.xn--p1ai/api/baza.php?q=&platform=&year=&sort=date&dir=desc&page=1&per=5&filters=1`
  → 200 `application/json`. Ключи: `всего`, `скрыто`, `найдено`, `площадок`,
  `страница`, `страниц`, `на_странице`, `элементов`, `items`, `площадки`, `годы`.
  Снимок на 15.12.2026: `всего/найдено 2411`, `скрыто 879`, `площадок 15`,
  `элементов 1532` (серии схлопнуты), `годы [2026, 2025, 2024, 2023, 2022, 2021]`.
- `items`: `{"row": {...}}` или `{"group": true, "id": "...", "rows": [...]}`; поля
  строки: `порядковый номер, платформа ЦФА, Дата, Эмитент, Softcap, Hardcap, %,
  дата начала размещения, дата завершения размещения, дата погашения, тип ЦФА,
  доп условия, ссылка на решение, собрано, доля, состояние`.
- Параметры: `q` (поиск по эмитенту), `platform`, `year`, `sort`, `dir`, `page`,
  `per` (50/100/200/500); `filters=1` добавляет списки `площадки` и `годы`.
- В списке 15 площадок: А-Токен, Атомайз, ВТБ Капитал Трейдинг, **Еврофинанс
  Моснарбанк**, Лайтхаус, Мадригал, **Мастерчейн**, Мосбиржа, МРЦ, Сбербанк,
  СПБ Биржа, **Статус**, Токеон, Уралсиб, ЦФА ХАБ. Газпромбанка, Т-Банка, БКС,
  Синары, Спутника, Озона, Волтари, Токеника в списке нет. Кросс-проверка:
  `platform=Мастерчейн` → найдено 29 / элементов 27; `platform=Еврофинанс
  Моснарбанк` → 9 / 6; `platform=Статус` → 18 / 15.
- Особенность: запрос с дефолтным User-Agent (httpx) на кириллический `platform`
  получил **403** («Доступ ограничен — ЦФА.РФ»); с проектным User-Agent
  `MarketHttpClient` — 200. Нужны проектный UA и паузы (WAF/rate-limit).

**Вывод:** открытый источник-агрегатор решений по всем платформам без подписки.
Годится как валидация/fallback для Мастерчейна, Еврофинанса и Статуса и для
обнаружения новых площадок; первичные коннекторы к самим ОИС дают более полные
данные (графики купонов/PDF/архивы).

### 5.2. Cbonds (`https://cbonds.ru/dfa/`)

- `GET https://cbonds.ru/dfa/` → 200 (956 599 b, nginx, SPA `<div id="app">`,
  `tg: cbonds`); `www.cbonds.ru` не проходит TLS (самоподписанный сертификат) —
  использовать `cbonds.ru` без `www`. WAF на cbonds.ru нет.
- Публичный JSON без авторизации:
  - `GET https://cbonds.ru/api/get-cfa-assets/` → 200, 15 786 b: `heading` — 5
    площадок (Атомайз, Банк Уралсиб, Сбербанк России, Токеон, ЦФА Хаб), `tabs`
    (`Размещается`, status_id 256; `Последние размещения`, status_id 192), `body` —
    17 элементов с полями `document` («ВБ Инвест, 16% 22mar2027, RUB (ЦФА, 48)»),
    `date_of_end_placing`, `maturity_date`, `remaining_outstand_amount`,
    `status_name`, `information_system_operator_name` (+ `*.numeric`-дубли).
  - `GET https://cbonds.ru/api/get-cfa-ranking-lists/` → 200, 39 693 b: рэнкинги
    операторов ИС ЦФА по объёму/количеству размещений (за 2024: Альфа-Банк
    193 296 410 / 50%, «Остальные» 190 318 060 / 50%, итого 383 614 470).
- Ограничение: только 5 уже подключённых площадок; недостающие ОИС не представлены.
  Полезен как источник «открытых книг/последних размещений» для подключённых.

### 5.3. Прочие проверенные

| Ресурс | Что отдаёт | Вердикт |
| --- | --- | --- |
| `https://tevconsulting.finance/navigator/ois` | 200, Tilda (145 773 b, `server: ddos-guard` без блокировки): статическая страница «ОИС ЦФА — реестр Банка России», гайды, бот `@TEVconsulting_DFA_bot` | Не лента выпусков; данных о решениях/анонсах нет |
| `https://cbr.ru/admissionfinmarket/navigator/ois/` | 200, официальный навигатор реестра ОИС ЦБ (85 304 b, ddos-guard) | Официальный реестр, не лента выпусков |
| `https://rusbonds.ru/` | 200, 2 159 b — Servicepipe JS-challenge (как у БКС) | Без браузера недоступен |

## 6. Итоговые рекомендации по волнам

### Wave 1 — делать первыми

1. **СТАТУС (S).** `GET https://www.dfa.rostatus.ru/api/v1/public-offers` — без
   авторизации, JSON с `offers[]` + вложенным `issue` (тикер, ставки, даты сбора,
   `coupon_percent_periods`, `decision.path` PDF, `issuer`, статусы из
   `/api/v1/layout`). Плюс `GET /api/v1/layout` для подписей статусов. Публичный
   API отдаёт только текущие/публичные офферы (6, `total: 7`).
2. **Газпромбанк (M).** Парсить `__NEXT_DATA__` страницы
   `https://www.gazprombank.ru/personal/page/cfa/` (путь
   `...blocks[5].block.tabs[2].blocks[0].block.items`) — **1010** решений;
   скачивать `.7z` (4–5 МБ, внутри PDF + подписи) — понадобится поддержка `.7z`
   (`py7zr` или `libarchive`/`bsdtar`) и лимит/инкремент по объёму (полный бэкфилл
   ≈ 4–5 ГБ).

### Wave 2 — средние

3. **Мастерчейн (S).** `https://www.masterchain.ru/disclosure/resheniya-o-vypuske/`
   — статический HTML, 5 страниц × 6 PDF + `.sig` (≈29–30 решений, 2023–2024,
   новых нет).
4. **Еврофинанс Моснарбанк (M).** `https://efbank.ru/finassets/release_dfa/` —
   8 документов (`doc`/`docx`/`pdf`) + `.sig`, 2024 год; реестровые домены
   `mosnarbank.ru`/`evrofinance.ru` сейчас 502, TLS `evrofinance.ru` не проходит
   проектный bundle; для DOC/DOCX нужен отдельный извлекатель.

### Wave 3 — пустые/закрытые (не тратить силы сейчас)

5. **Спутник ЦФА (S, но 0 выпусков).** API-контракт известен:
   `POST https://ui.sputnik-cfa.ru/api/dfa-gw/api/FinancialAsset/list` (без
   авторизации; сейчас `{"data":[],"totalCount":0}`) — подключить при появлении
   первых выпусков (перепроверить через 1–2 месяца).
6. **Т-Банк (L):** публичного раскрытия решений нет, витрина — в приложении,
   техплатформа — Атомайз.
7. **Токеник (L):** закрытый ЛК `client.prod.tokenique.app` (CFT UI), публичных API
   и документов решений нет.
8. **БКС (L):** Servicepipe JS-challenge; публично только `bcs.ru/dfa/legal` с 3 PDF
   правил, решений нет.
9. **Банк Синара (L):** на сайте только раскрытие банка и пресс-релиз о включении в
   реестр; раздела ЦФА/решений нет.
10. **Озон Банк (L):** своего раскрытия решений нет; ЦФА ООО «ОЗОН Капитал»
    раскрываются на уже подключённой платформе ЦФА ХАБ.
11. **Волтари (L):** только правила/документы на Next.js-сайте; API каталога
    выпусков нет (`/api/issues` → 404).

### Прочее

- `UPCOMING_TG_CHANNELS` оставить `["cfa_rf"]` (только он даёт релевантные анонсы;
  остальные проверенные каналы — шум или пустые).
- Агрегатор `цфа.рф` (`/api/baza.php`) — как валидация/fallback по Мастерчейну,
  Еврофинансу и Статусу и как индикатор новых платформ; `cbonds.ru/api/get-cfa-assets/`
  — как источник открытых книг по уже подключённым площадкам.
- Ограничения метода: капчи/антиботы не обходились (DuckDuckGo отдал капчу —
  поисковики не использовались; для БКС и Спутника применялся обычный браузер
  Playwright как проверка доступности страницы, без обхода защит); `www.cbonds.ru` и
  `www.evrofinance.ru` имеют проблемы TLS-цепочки; часть сайтов (БКС, rusbonds)
  закрыта Servicepipe JS-challenge.
- Артефакты разведки (сырые JSON/HTML/скрипты и утилиты) — в `storage/recon/`
  (не коммитятся).

### Живой прогон 7.2 (15.12.2026)

- **Газпромбанк:** SSR-каталог отдал 1010 записей, из них 1007 уникальных кодов
  выпусков (3 пары дублей `name`/файла — оставлена запись с более поздним
  `createdAt`); скачаны и распарсены 10 самых свежих `.7z` (10 `complete`), сырые
  архивы на диск не сохранялись.
- **СТАТУС:** на момент прогона (15.12.2026 ~17:50 МСК) `public-offers` и
  `layout` отвечали **503** `{"message":"Платформа временно недоступна. Ведутся
  технические работы."}`; коннектор реализован по снимку разведки и проверен
  фикстурами, шаг `ois_rostatus` в `sync_runs` — `failed` до восстановления API.
- **Cbonds:** `web:cbonds` — 17 записей, 15 сматчено с эмитентами, 16
  подтверждено существующими выпусками ОИС (в ленте `/upcoming` не дублируются),
  1 открытая книга без совпадения («Степь»).

