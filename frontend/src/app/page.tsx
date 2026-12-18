import type { Metadata } from "next";
import { MarketHeader } from "@/components/market-header";
import { Screener } from "@/components/screener";
import {
  SCREENER_PAGE_SIZE,
  fetchFilters,
  fetchIssues,
  type IssueFiltersResponse,
  type IssueListResponse,
  type Lifecycle,
} from "@/lib/api";

// Скринер всегда показывает актуальные данные: страница рендерится на каждый запрос.
export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Скринер ЦФА: доходность и премия к облигациям",
  description:
    "Таблица выпусков цифровых финансовых активов: эффективная доходность до и после НДФЛ, премия за неликвидность к облигациям Мосбиржи, уровень риска эмитента.",
};

function ApiUnavailable({ message }: { message: string }) {
  return (
    <div className="rounded-xl border border-risk-high/40 bg-risk-high-bg p-4 text-sm text-risk-high">
      <p className="font-semibold">API недоступен</p>
      <p className="mt-1">{message}</p>
      <p className="mt-2 text-xs">
        Запустите backend: <code className="font-mono">./scripts/dev.ps1 backend</code>{" "}
        (ожидается http://127.0.0.1:8000) и обновите страницу.
      </p>
    </div>
  );
}

const LIFECYCLES: readonly Lifecycle[] = ["all", "active", "upcoming", "matured"];

function parseLifecycle(
  raw: string | string[] | undefined,
  onlyActiveRaw: string | string[] | undefined,
): Lifecycle {
  const value = Array.isArray(raw) ? raw[0] : raw;
  if (LIFECYCLES.includes(value as Lifecycle)) {
    return value as Lifecycle;
  }
  // Обратная совместимость: старые ссылки `?only_active=false` показывали всё.
  const onlyActive = Array.isArray(onlyActiveRaw) ? onlyActiveRaw[0] : onlyActiveRaw;
  return onlyActive === "false" ? "all" : "active";
}

export default async function HomePage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  // Жизненный цикл из URL (`?lifecycle=upcoming`); по умолчанию — действующие.
  const params = await searchParams;
  const lifecycle = parseLifecycle(params.lifecycle, params.only_active);
  let issues: IssueListResponse;
  let filters: IssueFiltersResponse;
  try {
    [issues, filters] = await Promise.all([
      fetchIssues({ limit: SCREENER_PAGE_SIZE, lifecycle }),
      fetchFilters(),
    ]);
  } catch (error) {
    return <ApiUnavailable message={error instanceof Error ? error.message : "неизвестная ошибка"} />;
  }

  return (
    <div className="flex flex-col gap-4">
      <MarketHeader />
      <Screener initialData={issues} filters={filters} initialLifecycle={lifecycle} />
    </div>
  );
}
