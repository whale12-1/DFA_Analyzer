import type { Metadata } from "next";
import { MarketHeader } from "@/components/market-header";
import { Screener } from "@/components/screener";
import { fetchFilters, fetchIssues, type IssueFiltersResponse, type IssueListResponse } from "@/lib/api";

// Скринер всегда показывает актуальные данные: страница рендерится на каждый запрос.
export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Скринер ЦФА: доходность и премия к облигациям",
  description:
    "Таблица выпусков цифровых финансовых активов: эффективная доходность до и после НДФЛ, премия за неликвидность к облигациям Мосбиржи, уровень риска эмитента.",
};

function ApiUnavailable({ message }: { message: string }) {
  return (
    <div className="rounded-lg border border-risk-high/40 bg-risk-high-bg p-4 text-sm text-risk-high">
      <p className="font-semibold">API недоступен</p>
      <p className="mt-1">{message}</p>
      <p className="mt-2 text-xs">
        Запустите backend: <code className="font-mono">./scripts/dev.ps1 backend</code>{" "}
        (ожидается http://127.0.0.1:8000) и обновите страницу.
      </p>
    </div>
  );
}

export default async function HomePage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  // «Только действующие» включено по умолчанию; `?only_active=false` показывает погашенные.
  const onlyActive = (await searchParams).only_active !== "false";
  let issues: IssueListResponse;
  let filters: IssueFiltersResponse;
  try {
    [issues, filters] = await Promise.all([
      fetchIssues({ limit: 100, onlyActive }),
      fetchFilters(),
    ]);
  } catch (error) {
    return <ApiUnavailable message={error instanceof Error ? error.message : "неизвестная ошибка"} />;
  }

  return (
    <div className="flex flex-col gap-4">
      <MarketHeader />
      <Screener initialData={issues} filters={filters} initialOnlyActive={onlyActive} />
    </div>
  );
}
