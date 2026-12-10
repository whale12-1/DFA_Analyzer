# 03 — MCP-протокол: когда и как использовать инструменты

В проекте доступны три MCP-сервера. Каждый — для своей задачи. Не используйте
их «на всякий случай»: каждый вызов стоит времени и контекста.

## 1. `context7` — актуальная документация библиотек

**Когда:** пишете код на Next.js App Router, TanStack Query/Table, FastAPI,
Pydantic v2, SQLAlchemy 2.0, Alembic, Tailwind — то есть там, где API меняется
между минорными версиями и знание «по памяти» устаревает.

**Когда НЕ надо:** правите наш собственный код, где API уже используется
(`services/`, `domain/`), или вопрос общий (что такое XIRR).

**Как:**

1. `resolve-library-id` (например, `"Next.js"` → `/vercel/next.js`);
2. `query-docs` с **одним** конкретным вопросом на вызов
   (например: «App Router: params как Promise в page и generateMetadata»);
3. фиксируйте в коде/комментарии версию, под которую написан код.

Ограничения: не более 3 вызовов на вопрос. Если документация противоречит
установленной версии — верьте `node_modules`/`site-packages` и версии из
`package.json` / `pyproject.toml`.

**Пример из этого этапа:** Next.js 16 отдаёт `params` как `Promise`, поэтому
`page.tsx` и `generateMetadata` объявлены `async` и делают `await params`.

## 2. `dbhub` — инспекция БД после миграций и seed

**Когда:** сразу после `migrate`/`seed`, после изменения моделей, при разборе
«почему в UI пусто» или «почему доходность null». Это быстрее, чем писать
ad-hoc скрипты.

**Типовые проверки:**

```sql
-- Схема применилась, дрейфа нет
select version_num from alembic_version;                 -- ожидается 0002
-- Сидирование идемпотентно
select count(*) from issuers;            -- 4
select count(*) from dfa_issues;         -- 5
select count(*) from cashflows;          -- 21
select count(*) from moex_bonds;         -- 4 (демо + живые), is_traded=1 → 1
select count(*) from raw_documents;      -- seed 3 + живые снимки ЦБ/MOEX
select count(*) from cbr_key_rates;      -- ~11 изменений ставки за 2 года
select count(*) from ofz_yield_curve;    -- 11 точек на дату кривой
select count(*) from issue_metrics;      -- = числу выпусков (5)
select source, status, records_processed from sync_runs order by started_at desc limit 6;
-- График выплат выпуска
select i.external_id, c.payment_date, c.flow_type, c.amount
from dfa_issues i join cashflows c on c.issue_id = i.id
where i.external_id = 'ATZ-NN-01-2026' order by c.payment_date;
-- Материализованные метрики и спреды
select i.external_id, m.cbr_key_rate_used, m.gross_xirr, m.net_xirr_13,
       m.moex_benchmark_secid, m.spread_to_moex_bps, m.spread_to_ofz_bps
from issue_metrics m join dfa_issues i on i.id = m.issue_id
order by m.spread_to_ofz_bps desc nulls last;
-- Кириллический поиск работает (locale C.UTF-8)
select lower('СЕВЕРСТАЛЬ');               -- северсталь
```

**Правила:**

- только `SELECT` в `dbhub`; изменения данных — через `seed.py`/миграции;
- после seed всегда проверяйте **повторный** прогон: счётчики не должны расти;
- если данные «не те» — сначала `./scripts/dev.ps1 seed`, потом смотрите API.

## 3. `playwright` — проверка UI и консоли браузера

**Когда:** после изменений во фронтенде или контракте API. Обязательный шаг
перед отчётом о готовности страницы.

**Чек-лист для скринера `/`:**

1. `browser_navigate` → `http://localhost:3000/`;
2. `browser_snapshot` — рыночная шапка (ключевая ставка ЦБ и время синхронизаций),
   таблица отрисована, строки совпадают с API (`curl http://127.0.0.1:8000/api/v1/issues`);
3. фильтры: сменить ОИС/тип купона/риск → число строк меняется;
4. серверная сортировка: клик по «Доходность»/«Спред к ОФЗ» → порядок меняется
   (в запросе меняются `sort_by`/`sort_dir`; `NULLS LAST` — строки без бенчмарка
   в конце);
5. пагинация: счётчик «строки 1–N из M», кнопки «Назад»/«Вперёд» работают;
6. переход на карточку эмитента → `/issuers/<inn>` открывается;
7. `browser_console_messages(level="error")` — **пусто** (ни ошибок, ни
   предупреждений React о key/hydration).

**Чек-лист для карточки `/issuers/[inn]`:**

1. заголовок содержит имя эмитента и ИНН;
2. блок финансов показывает год и показатели;
3. причины риска перечислены;
4. таблица выпусков содержит и ЦФА, и спред к ОФЗ;
5. блок облигаций MOEX: тикер, YTM, погашение, ликвидность (оборот/сделки),
   время обновления, подсветка выбранного бенчмарка и отметка «не торгуется»;
6. `generateMetadata` работает: в `<title>` — имя эмитента (проверяется через
   `browser_snapshot` или `curl` HTML);
7. блоки ГИР БО: структурированные `risk_factors` с серьёзностью, `debt_spiral`
   с объёмом активных ЦФА, коэффициенты (`financial_ratios`), таблица БФО по
   годам, `—` вместо любого `null`.

**Правила:**

- серверы должны быть запущены (`dev.ps1 backend` и `dev.ps1 frontend`);
- после проверки закройте браузер (`browser_close`), чтобы не держать процесс;
- ошибки консоли — это баг: чините, а не игнорируйте (кроме шума от devtools).

**Если MCP `playwright` недоступен** («Not connected»), используйте эквивалентную
проверку из репозитория:

```powershell
cd frontend; npm run ui:check      # headless Chrome через Playwright, 99 проверок
```

Скрипт `frontend/scripts/ui-check.mjs` проверяет рендер данных из БД, сортировку,
фильтры, поиск по кириллице, переход на карточку эмитента, SEO-заголовок, 404
и **пустую консоль браузера**. Он же — основа для E2E в CI (этап 2).

## Порядок работы в сессии

1. `context7` — если нужен незнакомый/меняющийся API;
2. правки кода;
3. `dev.ps1 check` (ruff, mypy, pytest, tsc, eslint) и `next build`;
4. `dbhub` — данные корректны?
5. `playwright` — UI корректен и консоль чистая?
6. обновить `docs/project-status.md`.
