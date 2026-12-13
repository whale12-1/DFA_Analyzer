# Глоссарий предметной области ЦФА

Термины рынка цифровых финансовых активов (ЦФА) РФ и то, как они отражены в коде.
Слева — понятие и «человеческое» определение, справа — где искать в реализации.

---

## Участники и документы

### ОИС — оператор информационной системы
Платформа, в которой выпускаются и учитываются ЦФА (Атомайз, Мастерчейн, Сбер ЦФА,
Лайтхаус и др.). Один и тот же эмитент может выпускать ЦФА в разных ОИС, поэтому
идентификатор выпуска уникален только внутри ОИС.

- Поле: `dfa_issues.ois_name` (VARCHAR(128))
- Ключ: (`ois_name`, `external_id`) — уникальное ограничение `uq_dfa_issues_ois_name_external_id`
- В API: `IssueListItem.ois_name`
- Живые коннекторы: «Токеон» (`ingestion/ois/tokeon.py`), «ЦФА Хаб» (`ingestion/ois/cfahub.py`),
  см. `docs/ois-connectors.md`
- Код: `db/models/issue.py`, `api/schemas/issues.py`

### Решение о выпуске
Документ ОИС, определяющий параметры выпуска: эмитент, номинал, объём, ставку/формулу
купона, даты размещения и погашения, наличие call-опциона, круг инвесторов.

- Сырой снимок: `raw_documents` с `source = ois_*`, `raw_payload.decision{...}`
  (демо) или PDF-файл (`content_type = application/pdf`)
- Нормализация: `dfa_issues.document_raw_id` → `raw_documents.id`
- Выдача клиенту: `GET /api/v1/issues/{issue_id}/document` (`application/pdf`)
- Код: `ingestion/ois/`, `services/documents.py`, `db/models/raw.py`

### Эмитент
Юридическое лицо, выпускающее ЦФА. Ключ — ИНН (10 цифр для организаций, 12 — для
ИП/физлиц), проверяется контрольная сумма.

- Поля: `issuers.inn`, `name`, `short_name`, `ogrn`, `credit_rating`
- Валидатор: `domain/inn.py` (`validate_inn`, `is_valid_inn`, `format_inn`)
- Код: `db/models/issuer.py`

### Неквалифицированный инвестор
Физлицо без статуса квалифицированного инвестора. Ряд выпусков ЦФА доступен только
квалам — для неквалов это ограничение доступности.

- Поле: `dfa_issues.is_qualified_only` (BOOL)
- В API: `IssueListItem.is_qualified_only`, фильтр `available_to_non_qualified`
- Логика фильтра: `services/issues.py` (`IssueFilters.available_to_non_qualified`)
- UI: чекбокс «Доступно неквалам» (`components/screener.tsx`)

---

## Параметры выпуска

### Номинал
Сумма, возвращаемая при погашении одной единицы выпуска.

- Поле: `dfa_issues.nominal` (NUMERIC(20,2), ₽)
- Домен: `domain/schedule.py` (`nominal` параметр графиков)

### Объём выпуска
Совокупная сумма выпуска. Используется как прокси ликвидности в скоринге.

- Поле: `dfa_issues.issue_volume` (NUMERIC(20,2), ₽)
- Пороги риска: `domain/scoring.py` — `ISSUE_VOLUME_LOW` (300 млн), `ISSUE_VOLUME_MODERATE` (1 млрд)

### Softcap / Hardcap
**Softcap** — минимальный объём, при котором выпуск считается состоявшимся; при
недоборе средства возвращаются. **Hardcap** — максимальный объём размещения.
На этапе 1 в схеме не хранятся: ЦФА на российских ОИС размещаются по фиксированной
программе без публичной подписки, поэтому вводятся вместе с реальными скраперами.

- Планируемые поля: `dfa_issues.softcap_amount`, `dfa_issues.hardcap_amount`
- Статус: **этап 2** (см. `docs/project-status.md`)

### Фиксированный купон (фикс)
Ставка задана на весь срок: купон = номинал × ставка × дни периода / 365.

- `coupon_type = 'fixed'`, поле `dfa_issues.coupon_rate` (% годовых)
- График: `domain/schedule.py::build_coupon_schedule`
- UI: `format.couponDescription`, `CouponBadge`

### Флоатер (плавающий купон)
Ставка пересчитывается по формуле, обычно «ключевая ставка ЦБ + спред».

- `coupon_type = 'floater'`, поля `dfa_issues.floater_spread` (п.п.) и
  `dfa_issues.assumed_key_rate` (допущение по ключевой ставке, % годовых)
- Расчёт ставки: `domain/schedule.py::floater_rate_percent`
- Ограничение: форвардная доходность считается по текущему допущению о ставке;
  сценарии ЦБ появятся на следующем этапе

### Дисконтный выпуск (дисконт)
Купонов нет: бумага продаётся ниже номинала, доход = номинал − цена покупки.

- `coupon_type = 'discount'`, поле `dfa_issues.placement_price_percent` (< 100)
- График: `domain/schedule.py::build_discount_schedule` (одно погашение)
- Величина дисконта: `domain/schedule.py::discount_rate_percent`

### Цена размещения
Цена приобретения в % от номинала. Критична для корректного XIRR: от неё зависит
отток на покупку. 100 — по номиналу, < 100 — дисконт.

- Поле: `dfa_issues.placement_price_percent` (NUMERIC(10,6))
- Расчёт вложения: `domain/schedule.py::placement_investment`
- Использование: `services/metrics.py::build_position`

### Call-опцион (досрочный выкуп)
Право эмитента погасить выпуск досрочно. Ограничивает потенциальную доходность и
повышает риск для инвестора.

- Поле: `dfa_issues.has_call_option` (BOOL) + `legal_terms[code=call_option]`
- Модель расчёта: график обрезается предполагаемой датой исполнения
  (`IssueSeed.call_date` в `scripts/seed_data.py`)
- Риск: `domain/scoring.py` (+10 баллов)
- Источник: каталог ОИС (`early_redeem_allow`) и PDF («Эмитент вправе заявить о
  досрочном погашении» — `extraction/deterministic.py`)

### Put-опцион (досрочное погашение по требованию владельца)
Право владельца ЦФА потребовать досрочного выкупа/погашения. Может изменить
ожидаемый срок инвестиции.

- Поле: `dfa_issues.has_put_option` (BOOL, NULLABLE)
- Семантика: `true` — право есть; `false` — в документе **прямо** сказано
  «отсутствует/не предусмотрено»; `null` — в документе не упомянуто
- Оговорка: `legal_terms[code=put_option]` (цитата + страница PDF)

### Обеспечение выпуска (`has_collateral`)
Наличие залога, поручительства или независимой гарантии по выпуску. Для
инвестора — снижение кредитного риска; отсутствие обеспечения обычно
компенсируется премией к доходности.

- Поле: `dfa_issues.has_collateral` (BOOL, NULLABLE)
- Семантика: как у put-опциона (`null` — не указано)
- Оговорка: `legal_terms[code=collateral_or_guarantee]`; фиксируется и явное
  «выпускаются без обеспечения» (`detected = false`)

### Условия дефолта (`default_terms`)
Раздел документа об ответственности эмитента за неисполнение обязательств
(неустойка, проценты по ст. 395 ГК РФ, порядок уведомления потерпевших
владельцев).

- Оговорка: `legal_terms[code=default_terms]` (цитата + страница PDF)
- Отдельного булева поля нет: важен сам текст ответственности

### Юридическая оговорка (`legal_terms`)
Массив найденных в PDF «подводных камней» с короткой точной цитатой и номером
страницы первоисточника.

- Поле: `dfa_issues.legal_terms` (JSONB)
- Структура: `[{"code", "title", "detected", "quote", "page"}]`
- Коды: `call_option`, `put_option`, `collateral_or_guarantee`, `default_terms`
- API: `GET /api/v1/issues/{id}` → `legal_terms`
- Код: `domain/extraction.py::LegalClauseFlag`, `extraction/deterministic.py`

---

## Метрики доходности

### Эффективная доходность (XIRR)
Годовая эффективная ставка, при которой NPV всех денежных потоков равна нулю.
Учитывает цену покупки, срок, промежуточные купоны и реинвестирование.

- Реализация: `domain/xirr.py::xirr` — полностью в `Decimal` (бисекция + `ln/exp`)
- Конвенция: ACT/365, приведение к дате приобретения
- В API: `IssueListItem.yield_gross_percent`, `yield_net_percent` (НДФЛ 13%),
  `yield_net_15_percent` (НДФЛ 15%)
- Хранение: `issue_metrics.gross_xirr`, `net_xirr_13`, `net_xirr_15`
- Тесты: `tests/unit/test_xirr.py`

### YTM (доходность к погашению)
Доходность облигации из котировок Мосбиржи. Публикуется **до** НДФЛ, поэтому
сравнение с ЦФА корректно делать по доходности «до налога».

- Поле: `moex_bonds.ytm` (% годовых)
- В API: `IssueListItem.benchmark_ytm_percent`
- Использование: `services/metrics.py::compute_metrics`

### НДФЛ с дохода по ЦФА
13% с дохода до 5 млн ₽ в год, 15% — с превышения (прогрессия с 2025 года).
Купоны облагаются полностью; при погашении налоговой базой является только доход
(номинал минус вложенная сумма), а не весь номинал.

- Реализация: `domain/tax.py` (`ndfl_amount`, `ndfl_rate_for_income`, `net_position`)
- Порог: `NDFL_PROGRESSIVE_THRESHOLD` = 5 000 000 ₽
- В API: `IssueListItem.yield_net_percent`, `YieldSummary.tax_amount`
- Тесты: `tests/unit/test_tax.py`

### Премия за неликвидность к ОФЗ / облигациям Мосбиржи
Разница между доходностью ЦФА и доходностью облигации **того же эмитента** на
Мосбирже, в базисных пунктах (1 б.п. = 0.01 п.п.). Показывает, сколько рынок платит
за неликвидность ЦФА и кредитный риск платформы.

- Расчёт: `domain/returns.py::spread_to_benchmark_bps`
- Выбор бенчмарка: `domain/benchmark.py::select_benchmark` — только торгуемые
  бумаги с валидной YTM и непогашенным сроком; приоритет по ликвидности
  (`high > medium > low`), затем по близости срока погашения к сроку ЦФА
- Классификация: `domain/returns.py::classify_premium` →
  `negative_premium` (< −50 б.п.), `in_line` (< 150), `moderate_premium` (< 400),
  `high_premium` (< 800), `critical_premium` (≥ 800)
- Поля: `issue_metrics.spread_to_moex_bps`, `moex_benchmark_secid`, `moex_benchmark_ytm`
- В API: `IssueListItem.spread_to_benchmark_bps`, `benchmark_secid`, `premium_class`
- Тесты: `tests/unit/test_returns.py`, `tests/unit/test_benchmark.py`

### Кривая бескупонной доходности ОФЗ (G-curve)
Набор точек «срок в годах → доходность» по государственным облигациям, который
Мосбиржа публикует в ISS (`/iss/engines/stock/zcyc.json`, блок `yearyields`).
Используется как безрисковая база для оценки премии ЦФА.

- Таблица: `ofz_yield_curve` (`curve_date`, `tenor_years`, `ytm`, `fetched_at`)
- Загрузка: `ingestion/moex.py::sync_ofz_curve` (11 точек: 0.25 … 20 лет)
- Интерполяция: `domain/ofz.py::interpolate_ofz_yield` — линейная между точками,
  на краях кривой clamping к минимальному/максимальному сроку
- Срок ЦФА: `years_to_maturity` = дни / 365 (ACT/365, как в XIRR)

### G-spread (спред к ОФЗ)
Разница между эффективной доходностью ЦФА и интерполированной доходностью ОФЗ
сопоставимого срока, в базисных пунктах.

- Расчёт: `domain/ofz.py::spread_to_ofz_bps` (на базе `spread_to_benchmark_bps`)
- Поля: `issue_metrics.ofz_benchmark_ytm`, `issue_metrics.spread_to_ofz_bps`
- В API: `IssueListItem.ofz_benchmark_ytm`, `spread_to_ofz_bps`
- UI: колонка «Спред к ОФЗ» в скринере
- Сортировка: `GET /api/v1/issues?sort_by=spread_to_ofz_bps&sort_dir=desc`
  (SQL, `NULLS LAST` — выпуски без кривой уходят в конец)

### Ликвидность облигации (`liquidity_tier`)
Оценка того, насколько бумага пригодна как рыночный ориентир.

- Поля: `moex_bonds.turnover_rub` (`VALTODAY`), `moex_bonds.num_trades`, `is_traded`
- Правило (`ingestion/moex.py::liquidity_tier`): `high` — оборот ≥ 10 млн ₽ или
  ≥ 100 сделок; `medium` — ≥ 1 млн ₽ или ≥ 10 сделок; иначе `low`
- `is_traded = false` — бумага не торгуется/погашена: в бенчмарк не попадает

### Ключевая ставка ЦБ (живая)
Ставка Банка России, от которой считается купон флоатера (`КС + спред`).

- Таблица: `cbr_key_rates` (`effective_date` PK, `rate`, `fetched_at`)
- Загрузка: `ingestion/cbr.py::sync_key_rates` — SOAP `KeyRateXML` сервиса
  `cbr.ru/DailyInfoWebServ`, хранятся только изменения ставки
- Использование: `services/metrics.py::build_position` → `rescale_coupon_flows`
  (даты графика сохраняются, пересчитываются суммы купонов)
- Поле результата: `issue_metrics.cbr_key_rate_used`
- Fallback без сети: `scripts/seed_data.py::FALLBACK_KEY_RATES` (снимок реальных
  значений), затем `sync-market` заменяет их живыми

### Материализованные метрики (`issue_metrics`)
Таблица с готовыми метриками выпуска (XIRR, спреды, срок), пересчитываемая
сервисом `services.metrics.recompute_metrics` после синхронизации источников.

- Поля: `gross_xirr`, `net_xirr_13`, `net_xirr_15`, `days_to_maturity`,
  `moex_benchmark_*`, `spread_to_moex_bps`, `ofz_benchmark_ytm`,
  `spread_to_ofz_bps`, `computed_at`
- Зачем: сортировка и пагинация в SQL, а не в памяти (ADR
  [0004](adr/0004-materialized-issue-metrics.md))
- Команды: `./scripts/dev.ps1 sync-market`, `./scripts/dev.ps1 recompute`

### Запуск синхронизации (`sync_runs`)
Запись о том, что источник синхронизировался: когда, с каким статусом и сколько
записей обработано.

- Таблица: `sync_runs` (`source`, `started_at`, `finished_at`, `status`, `records_processed`, `error_message`)
- Источники: `cbr`, `moex`, `metrics`, `ois_tokeon`, `ois_cfahub`, `moex_issuer_link`
- В API: `GET /api/v1/meta/market` → `latest_syncs` (последний запуск по каждому источнику)
- UI: шапка «Обновление данных»

---

## Риск и данные эмитента

### Кредитный рейтинг
Оценка кредитоспособности от АКРА / Эксперт РА (`ruAAA`, `ruAA+`, `ruBBB-`...).
В скоринге переводится в базовый балл.

- Поле: `issuers.credit_rating`
- Маппинг: `domain/scoring.py::RATING_SCORES`, `rating_base_score`, `normalize_rating`

### Действующий рейтинг агентства (`issuer_ratings`)
Рейтинг из официального реестра агентства: АКРА пишет `AAA(RU)`, Эксперт РА —
`ruAAA`. Одна строка на пару `(issuer_inn, agency)`; отозванный рейтинг остаётся
в истории с `is_withdrawn=true` и **не** считается действующим.

- Поля: `issuer_ratings.agency`, `.rating`, `.outlook`, `.rating_date`,
  `.is_withdrawn`, `.source_url`, `.fetched_at`
- Грейд и группа качества: `domain/ratings.py::rating_grade` (0 = `AAA` … 21 = `D`),
  `rating_quality` → `RatingQuality` (`investment_prime` `AAA`..`AA-`,
  `investment_mid` `A+`..`BBB-`, `speculative` `BB+`..`B-`, `distressed` `CCC`..`D`)
- Лучший/консервативный: `best_active_rating` (для бейджа) и
  `worst_active_rating` (для оценки риска, агентства могут расходиться на ступень)
- В API: `GET /api/v1/issuers/{inn}` → `ratings[]` (+ `quality`) и `best_rating`;
  `GET /api/v1/issues` → `issuer_rating` (актуальный рейтинг в строке скринера)
- Калибровка скоринга: рейтинг `AA-` и выше делает `serial_borrowing` и
  `dfa_volume_high` примечанием `info`, а сочетание сигналов — фактором
  `debt_spiral_routine_funding` (`info`) вместо `debt_spiral_combination` (`high`)

### Уровень риска («светофор»)
Итог объяснимого скоринга: `low` / `medium` / `high`. С шага 2Г уровень считается
**правилами на данных ГИР БО** (`domain/scoring.py::score_issuer`), а балльная
модель выпуска (`assess_risk`, пороги 25/55) сохранена для seed и скоринга
условий выпуска.

- Поля: `issuers.risk_level`, `issuers.risk_reasons` (JSONB)
- Правила: `high` — отрицательный капитал, долг/выручка > 3,0, долг/капитал > 4,0,
  крупный убыток при высоком долге, 2+ сигнала долговой спирали; `medium` —
  долг/выручка 1,5–3,0, долг/капитал 2,0–4,0, убыток, падение выручки > 20% YoY,
  > 70% краткосрочного долга при покрытии деньгами < 0,5, один сигнал спирали,
  отсутствие БФО в ГИР БО у непубличного МСБ
- Исключение: у банка/НКО и публичного эмитента (кредитный рейтинг или облигации
  MOEX) отсутствие БФО в ГИР БО — примечание `info`, а не `high`
- Пороги: `domain/scoring.py::LEVERAGE_ELEVATED/CRITICAL`,
  `DEBT_REVENUE_ELEVATED/CRITICAL`, `SHORT_TERM_DEBT_SHARE_HIGH`, `CASH_COVERAGE_LOW`,
  `REVENUE_DROP_PERCENT`, `SPIRAL_COMBO_SIGNALS`
- Пересчёт: `services/risks.py::recompute_risks` (`dev.ps1 recompute`, `sync-issuers`)
- В API: `risk_level`, `risk_reasons: list[str]`, `risk_factors`, `debt_spiral`,
  `risk_assessment{level,score,reasons}`
- UI: `components/badges.tsx::RiskBadge`

### Факторы риска (причины)
Перечень объяснимых факторов: машинный код, серьёзность, заголовок и расшифровка
(«долг/капитал = 13,69 (порог 4) за 2025 год»). Модель rule-based и полностью
объяснима; ML/LLM-скоринг будет сравниваться с ней.

- Формат в БД: `issuers.risk_reasons` → `[{"code","severity","title","detail","text","points"}]`
  (`text`/`points` сохранены для текущего UI до шага 2Г-3)
- Серьёзность: `domain/types.py::RiskSeverity` (`info` / `low` / `medium` / `high`)
- Домен: `domain/scoring.py::RiskFactor`, `IssuerRiskScoring.reason_texts`
- Факторы рейтинга (этап 3Б-2): `rating_investment_grade` (`info`, действующий
  рейтинг `A-` и выше без негативного прогноза), `rating_outlook_negative`
  (`medium`, прогноз «Негативный» / «Развивающийся» / «На пересмотре»),
  `rating_speculative` (`medium`, `BB+`..`B-`), `rating_distressed` (`high`,
  `CCC`..`D`), `debt_spiral_routine_funding` (`info`, серийное фондирование
  эмитента с рейтингом `AA-` и выше)

### Финансовые коэффициенты эмитента
Расчёт по последнему раскрытому году БФО: `debt_to_equity`, `debt_to_revenue`,
`short_term_debt_share`, `cash_to_short_term_debt`, `net_margin` и динамика
`revenue_yoy_percent` / `net_profit_yoy_percent` (только между соседними годами).

- Домен: `domain/ratios.py::FinancialYear`, `FinancialRatios`, `compute_financial_ratios`
- Правило: отсутствующая строка формы — `None` (не ноль), знаменатель `<= 0` —
  коэффициент `None`, для капитала — флаг `negative_equity`
- В API: `GET /api/v1/issuers/{inn}` → `financial_ratios`, а также строка
  `financials[]` с полным набором строк баланса (1510/1410/1250/1200/1600)

### Долговая спираль
Набор сигналов по выпускам ЦФА одного эмитента, объясняющих, что долг
перекладывается на новых инвесторов: рефинансирование встык (±30 дней от
погашения предыдущего выпуска), серийные займы (3+ выпуска за скользящие
12 месяцев), рост стоимости фондирования (≥ 200 б.п. к предыдущему аналогичному
выпуску), высокая доля активных ЦФА к бизнесу (> 50% капитала или > 30% выручки).

- Домен: `domain/debt_spiral.py::DfaIssueSnapshot`, `DebtSpiralSignal`,
  `detect_debt_spiral`
- Пороги: `REFINANCING_WINDOW_DAYS`, `SERIAL_ISSUES_THRESHOLD`,
  `FUNDING_COST_GROWTH_BPS`, `DFA_TO_EQUITY_THRESHOLD`, `DFA_TO_REVENUE_THRESHOLD`
- В API: `debt_spiral{has_signals, signals[], active_dfa_volume}`


### ГИР БО — государственный информационный ресурс бухгалтерской отчётности
Источник официальной отчётности (ФНС). Из него берутся выручка, чистая прибыль,
долг, капитал, сумма активных исков.

- Поля: `issuer_financials.revenue`, `net_profit`, `total_debt`, `equity`,
  `active_lawsuits_sum` (все NUMERIC(20,2), ₽)
- Ключ: (`issuer_inn`, `year`)
- Пример сырого документа: `scripts/seed_data.py` → `source="gir_bo"`
- Производные коэффициенты: `services/presenters.py::financial_item`
  (`debt_to_equity`, `net_margin_percent`)

### Debt / Equity (долг к капиталу)
Показатель долговой нагрузки. Порог 1.5 — повышенная, 3.0 — высокая.

- Расчёт: `services/presenters.py` через `domain/money.py::safe_divide`
- Пороги скоринга: `domain/scoring.py::DEBT_TO_EQUITY_ELEVATED`, `..._CRITICAL`

### Судебные иски
Сумма активных исков против эмитента; сопоставляется с выручкой (3% и 10% — пороги).

- Поле: `issuer_financials.active_lawsuits_sum`
- Пороги: `domain/scoring.py::LAWSUITS_ELEVATED`, `..._CRITICAL`

---

## Инфраструктурные термины проекта

### Raw / нормализованные данные
`raw_documents` — неизменяемые снимки источников (JSONB + sha256 + путь в
`FileStorage`). Нормализованные таблицы — результат извлечения, по ним считаются
метрики. Смешивать контуры запрещено (`.clinerules/01-architecture.md`).

### FileStorage
Абстракция хранения файлов (`save/read/exists/delete`). В dev — локальная папка
`./storage` (в `.gitignore`), прод — S3/MinIO.

- Код: `core/storage.py`
- Ключ: `raw/<source>/<sha256[:2]>/<sha256>.json`

### Производственный календарь
Список нерабочих дней РФ и правило переноса выплат: если дата выплаты попадает на
выходной/праздник, платёж переносится на предыдущий рабочий день (МСК).

- Код: `domain/calendar.py` (`is_business_day`, `previous_business_day`, `add_months`)
- Покрытие списка праздников: 2025–2027 (вручную поддерживаемый набор)

### Валидация данных выпуска
Статус нормализации: `draft` (черновик), `validated` (проверено),
`requires_review` (нужна ручная проверка), `rejected` (некорректно).

- Поле: `dfa_issues.validation_status`
- Влияние на риск: `domain/scoring.py` (+8 / +12 / +25 баллов)

### Полнота данных выпуска (`extraction_status`)
Насколько параметры выпуска известны **из источника**. Каталоги ОИС публикуют
разный набор полей: у кого-то есть номинал, ставка и график, у кого-то — только
PDF «Решение о выпуске».

- Значения: `complete` (можно считать доходность), `needs_extraction` (параметры
  только в PDF, `cashflows` пустые, метрик нет), `needs_review` (PDF разобран, но
  валидатор нашёл противоречия: невалидный ИНН/ОГРН, `quantity × nominal` не
  совпадает с объёмом, даты в неверном порядке, скан без текстового слоя),
  `failed` (источник противоречив)
- Поле: `dfa_issues.extraction_status`
- В API: `IssueListItem.extraction_status`, фильтр `GET /api/v1/issues?extraction_status=needs_extraction|needs_review`
- Счётчики: `GET /api/v1/meta/market` → `needs_extraction_count`, `needs_review_count`
- Код: `ingestion/ois/normalizer.py::normalize_raw_issue` (каталог),
  `domain/extraction.py::validate_extracted_terms` (PDF),
  `extraction/service.py::extract_pending_documents` (обогащение БД)

### Извлечённые условия выпуска (`ExtractedIssueTerms`)
DTO кандидатных параметров, извлечённых из PDF: номинал, количество, объём, тип
и ставка купона, спред флоатера, даты размещения/погашения, календарь выплат,
ИНН/ОГРН/наименования эмитента, круг инвесторов и юридические оговорки.

- Код: `domain/extraction.py::ExtractedIssueTerms`
- Схема для LLM: `extraction/schemas.py::ExtractedPdfResult`
- Правила: `extraction/deterministic.py::DeterministicPdfExtractor`
- Принцип: `None` = «в документе не найдено», значения не выдумываются

### Замечания валидатора (`extraction_notes`)
Причины вердикта `needs_review` / `needs_extraction` в машинно-читаемом виде:
`[{"code": "volume_mismatch", "message": "..."}]`.

- Поле: `dfa_issues.extraction_notes` (JSONB)
- API: `GET /api/v1/issues/{id}` → `extraction_notes`
- Примеры кодов: `invalid_inn`, `invalid_ogrn`, `volume_mismatch`,
  `coupon_rate_out_of_range`, `dates_order`, `coupon_dates_out_of_range`,
  `scanned_document`, `missing_nominal`, `missing_schedule`

### Демо-данные (`is_demo`)
Строки, загруженные `scripts/seed.py` для локальной демонстрации: они не относятся
к живому рынку и отделяются от выпусков ОИС переключателем в UI.

- Поля: `issuers.is_demo`, `dfa_issues.is_demo`
- В API: `IssueListItem.is_demo`, фильтр `GET /api/v1/issues?data_scope=live|demo|all`
- Счётчики: `live_issues_count`, `demo_issues_count` в `GET /api/v1/meta/market`

### Сопоставление эмитента с ИНН
Публичные каталоги ОИС не содержат ИНН, поэтому ИНН берётся из официального
индекса MOEX ISS (`emitent_inn`) и принимается только при совпадении наименований
(значимые токены + раскрытие сокращений: «АБ» → «Акционерный Банк», «ГТЛК» →
«Государственная транспортная лизинговая компания»). Фейковые ИНН не генерируются.

- Поля: `dfa_issues.issuer_inn` (может быть `NULL`), `dfa_issues.issuer_name`
- Домен: `domain/names.py::normalize_company_name`, `company_names_match`
- Коннектор: `ingestion/moex.py::resolve_issuer_inn` / `resolve_issuer_inns`
- Шаг синхронизации: `sync_runs.source = moex_issuer_link`

### Рыночный G-spread эмитента (`moex_bond_gspread_bps`)
Медианный спред доходности **ликвидных биржевых облигаций эмитента** к кривой
бескупонной доходности ОФЗ на сопоставимом сроке, в базисных пунктах. Показывает,
как рынок оценивает кредитный риск эмитента **раньше** годовой БФО; в скоринге
`>= 600 б.п.` — заметный рыночный риск (`medium`), `>= 1000 б.п.` — сильный
стресс (`high`), в Монте-Карло — дополнительный драйвер PD (×1.25/×1.5, с
демпфированием 40% для рейтингов `AA-`/`AAA`).

- Поля: `issuers.moex_bond_gspread_bps`, `issuers.moex_bond_count`,
  `issuers.moex_bond_updated_at`
- Домен: `domain/market_risk.py::compute_issuer_gspread`
- Сервис: `services/market_risk.py::recompute_issuer_gspreads` (в `recompute` и
  шаге METRICS `sync-market`)
- Факторы скоринга: `market_gspread_low` / `market_gspread_monitored` /
  `market_gspread_elevated` / `market_gspread_stress`

### Покрытие процентов (`interest_coverage`)
Кратность покрытия процентов по долгу: `EBIT / проценты к уплате`, где
`EBIT = прибыль до налогообложения (строка 2300) + проценты к уплате (2330)`.
`< 1.5x` — повышенный риск (`interest_coverage_low`, `medium`), `< 1.0x` —
критический (`interest_coverage_critical`, `high`); `>= 4x` — сильное покрытие
(снимает штраф за частые выпуски ЦФА).

- Поля: `issuer_financials.profit_before_tax`, `issuer_financials.interest_expense`
- Домен: `domain/ratios.py::FinancialRatios.interest_coverage`

### Нагрузка дебиторской задолженностью (`receivables_*`)
Доля дебиторской задолженности (строка 1230) к выручке и опережение её роста над
ростом выручки: `> 50%` выручки — `receivables_high` (`medium`), рост быстрее
выручки более чем на 30 п.п. — `receivables_growth_outpacing_revenue` (`medium`).

- Поля: `issuer_financials.receivables`
- Домен: `domain/ratios.py::receivables_to_revenue`,
  `receivables_yoy_percent`, `receivables_growth_gap`

### Риск рефинансирования серийных выпусков
Сам факт частых выпусков ЦФА **не является штрафом**, если у эмитента есть
инвестиционный рейтинг (`BBB-`/`ruBBB-` и выше) или сильное покрытие долга.
Штраф включается только в связке «частые выпуски + нет инвестиционного рейтинга +
(высокая доля краткосрочного долга / покрытие деньгами < 0.5 / рост стоимости
новых выпусков / нет ликвидного рыночного бенчмарка)».

- Домен: `domain/scoring.py::_spiral_factors`, `_refinancing_pressure`
- Фактор: `serial_borrowing` (`medium` только при давлении рефинансирования),
  `debt_spiral_routine_funding` (`info` — регулярное фондирование без штрафа)

