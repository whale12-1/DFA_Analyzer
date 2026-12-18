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
- консоль браузера полностью чистая (нет ошибок и предупреждений React о key/hydration);
- нет горизонтального скролла на ширинах `1024 px` и `1440 px`, числа выровнены через `tabular-nums`;
- скринер `/`: фильтры, серверная сортировка (`sort_by`/`sort_dir`, `NULLS LAST`), пагинация, рыночная шапка;
- карточки `/issues/[id]`, `/issuers/[inn]` и `/upcoming`: SEO-метаданные (`<title>`), корректные `—` вместо `null`, корректная обработка `404` и `422`.
