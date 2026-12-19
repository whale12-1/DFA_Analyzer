# Frontend — правила и гейты качества (`frontend/`)

Общие правила проекта, дорожная карта и git-дисциплина описаны в корневом [GEMINI.md](../GEMINI.md).

---

## 1. Архитектура тонкого SSR/presentation-слоя

- **Никакого доступа к БД и никакой финансовой математики в браузере:** XIRR, НДФЛ, спреды к ОФЗ/MOEX, риск-скоринг, рейтинги, `is_matured` и статусы полноты данных приходят готовыми из FastAPI.
- **Строковые `Decimal`:** доходности, суммы и коэффициенты приходят из API строками; `Number(...)` допустим только для presentation-форматирования и сортировки (см. `src/lib/format.ts`).
- **Правило `null` → `—`:** любое отсутствующее значение (`null` / `undefined`) отображается как `—`; `0` остаётся `0`. Не выдумывать и не подменять пропуски нулями.
- **Сетевые адреса:** Server Components обращаются к `API_BASE_URL`, клиентский код в браузере — к `NEXT_PUBLIC_API_BASE_URL`.
- **Next.js 16 App Router:** `params` в `page.tsx` и `generateMetadata` является `Promise` — объявлять `async` и делать `await params`.
- **ИИ-блоки (Ollama `qwen2.5:14b`):** при открытии карточки выполняются только кэшированные `GET` (`/report`, `/audit`). Запуск `POST .../generate` — строго по явному клику пользователя, без короткого клиентского таймаута (локальная модель отвечает до 2–4 минут).

---

## 2. Контракт API и сгенерированные типы

- **Запрещено вручную редактировать `src/api/generated/`** (файл `src/api/generated/openapi.d.ts` полностью перезаписывается).
- Обновление типов из `backend/openapi.json`:
  ```powershell
  npm run gen:api
  ```
  (или `./scripts/dev.ps1 gen-api` из корня репозитория для полного цикла `export_openapi` → `gen:api`).
- Избегать `any`: использовать сгенерированные типы из `src/api/generated/openapi.d.ts` и реэкспорты в `src/lib/api.ts`.

---

## 3. Гейты качества (обязательны перед завершением задачи)

Выполнять из директории `frontend/`:

```powershell
npm run typecheck    # tsc --noEmit
npm run lint         # eslint . (eslint закреплён на ^9 под eslint-config-next@16.5.1)
npm test             # vitest run
npm run build        # next build
npm run ui:check     # node scripts/ui-check.mjs (нужны запущенные API и web)
```

---

## 4. Чек-лист проверки UI

При изменениях UI или контракта API проверять через `npm run ui:check` и/или встроенный браузер Antigravity (при запущенных `./scripts/dev.ps1 backend` и `./scripts/dev.ps1 frontend`):
- консоль браузера полностью чистая (`0 console.error`, `0 pageerror`, нет предупреждений React о key/hydration и нет неожиданных HTTP-ответов `>= 400`);
- нет горизонтального скролла и внутреннего переполнения таблиц на ширинах `1024 px`, `1280 px` и `1440 px` (включая скринер и БФО эмитентов); числа выровнены через `tabular-nums`;
- `MarketHeader` остаётся компактным (`<= 140 px`; отображается только на `/`);
- скринер `/`: фильтры, серверная сортировка (`sort_by`/`sort_dir`, `NULLS LAST`), пагинация (единый `SCREENER_PAGE_SIZE = 20` для SSR и клиента), рыночная шапка;
- карточки `/issues/[id]`, `/issuers/[inn]` и `/upcoming`: SEO-метаданные (`<title>`), клиентская пагинация у крупных эмитентов, корректные `—` вместо `null`, корректная обработка `404` и недоступных метрик/симуляции без лишних `422`.

---

## 5. Автономный запуск и E2E-проверка UI агентом

Не пропускай проверку UI ссылкой на «недоступные серверы» — поднимай их локально сам:
1. Проверить порты `8000` и `3000`:
   ```powershell
   Get-NetTCPConnection -LocalPort 8000,3000 -State Listen -ErrorAction SilentlyContinue
   ```
2. Если не слушают (при запущенных контейнерах `dfa_postgres` и `dfa_redis`) — поднять оба процесса в фоне (`IsDaemon: true`):
   - `./scripts/dev.ps1 backend` (`http://127.0.0.1:8000/docs`)
   - `./scripts/dev.ps1 frontend` (`http://127.0.0.1:3000/`)
3. Дождаться `200 OK` на обоих адресах, затем выполнить из `frontend/`:
   ```powershell
   npm run ui:check
   ```
4. После проверки корректно остановить запущенные фоновые серверы и убедиться, что временные скриншоты/артефакты не попали в `git status`.
