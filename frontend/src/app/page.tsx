import type { Metadata } from "next";
import { MarketHeader } from "@/components/market-header";
import { Screener, type ScreenerInitialState } from "@/components/screener";
import {
  SCREENER_PAGE_SIZE,
  fetchFilters,
  fetchIssues,
  type CouponType,
  type DataScope,
  type IssueFiltersResponse,
  type IssueListResponse,
  type Lifecycle,
  type RiskLevel,
  type SortField,
  type SortOrder,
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
    <div className="rounded-lg border border-risk-high/40 bg-risk-high-bg p-4 text-sm text-risk-high">
      <p className="font-semibold">API недоступен</p>
      <p className="mt-1">{message}</p>
      <p className="mt-2 text-xs">
        Проверьте, что сервер API запущен (ожидается http://127.0.0.1:8000), и обновите страницу.
      </p>
    </div>
  );
}

const LIFECYCLES: readonly Lifecycle[] = ["all", "active", "upcoming", "matured"];
const DATA_SCOPES: readonly DataScope[] = ["all", "live", "demo"];
const COUPON_TYPES: readonly CouponType[] = ["fixed", "floater", "discount"];
const RISK_LEVELS: readonly RiskLevel[] = ["low", "medium", "high"];
const SORT_FIELDS: readonly SortField[] = [
  "gross_xirr",
  "net_xirr_13",
  "spread_to_ofz_bps",
  "spread_to_moex_bps",
  "placement_date",
  "maturity_date",
  "risk_level",
  "issuer_name",
  "title",
];
const ISO_DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

function firstParam(raw: string | string[] | undefined): string {
  return (Array.isArray(raw) ? raw[0] : raw) ?? "";
}

function parseScreenerParams(
  params: Record<string, string | string[] | undefined>,
): ScreenerInitialState {
  const rawLifecycle = firstParam(params.lifecycle);
  const lifecycle: Lifecycle = LIFECYCLES.includes(rawLifecycle as Lifecycle)
    ? (rawLifecycle as Lifecycle)
    : firstParam(params.only_active) === "false"
      ? "all"
      : "active";

  const rawScope = firstParam(params.data_scope);
  const dataScope: DataScope = DATA_SCOPES.includes(rawScope as DataScope)
    ? (rawScope as DataScope)
    : "all";

  const rawCoupon = firstParam(params.coupon_type);
  const couponType: CouponType | "" = COUPON_TYPES.includes(rawCoupon as CouponType)
    ? (rawCoupon as CouponType)
    : "";

  const rawRisk = firstParam(params.risk_level);
  const riskLevel: RiskLevel | "" = RISK_LEVELS.includes(rawRisk as RiskLevel)
    ? (rawRisk as RiskLevel)
    : "";

  const nonQualRaw =
    firstParam(params.non_qual) || firstParam(params.available_to_non_qualified);
  const availableToNonQualified = nonQualRaw === "true" || nonQualRaw === "1";

  const rawSortBy = firstParam(params.sort_by);
  const sortBy: SortField = SORT_FIELDS.includes(rawSortBy as SortField)
    ? (rawSortBy as SortField)
    : "net_xirr_13";

  const sortDir: SortOrder = firstParam(params.sort_dir) === "asc" ? "asc" : "desc";

  const parsedOffset = Number(firstParam(params.offset) || "0");
  const offset =
    Number.isFinite(parsedOffset) && parsedOffset >= 0 ? Math.floor(parsedOffset) : 0;

  const pickDate = (key: string): string => {
    const val = firstParam(params[key]);
    return ISO_DATE_RE.test(val) ? val : "";
  };

  return {
    lifecycle,
    dataScope,
    search: firstParam(params.search),
    oisName: firstParam(params.ois_name),
    couponType,
    riskLevel,
    availableToNonQualified,
    placementFrom: pickDate("placement_from"),
    placementTo: pickDate("placement_to"),
    maturityFrom: pickDate("maturity_from"),
    maturityTo: pickDate("maturity_to"),
    sortBy,
    sortDir,
    offset,
  };
}

export default async function HomePage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const initialState = parseScreenerParams(params);
  const placementInverted = Boolean(
    initialState.placementFrom &&
      initialState.placementTo &&
      initialState.placementFrom > initialState.placementTo,
  );
  const maturityInverted = Boolean(
    initialState.maturityFrom &&
      initialState.maturityTo &&
      initialState.maturityFrom > initialState.maturityTo,
  );

  let issues: IssueListResponse;
  let filters: IssueFiltersResponse;
  try {
    [issues, filters] = await Promise.all([
      fetchIssues({
        limit: SCREENER_PAGE_SIZE,
        lifecycle: initialState.lifecycle,
        dataScope: initialState.dataScope,
        search: initialState.search.trim() || undefined,
        oisName: initialState.oisName || undefined,
        couponType: initialState.couponType || undefined,
        riskLevel: initialState.riskLevel || undefined,
        availableToNonQualified: initialState.availableToNonQualified ? true : undefined,
        placementFrom: placementInverted ? undefined : initialState.placementFrom || undefined,
        placementTo: placementInverted ? undefined : initialState.placementTo || undefined,
        maturityFrom: maturityInverted ? undefined : initialState.maturityFrom || undefined,
        maturityTo: maturityInverted ? undefined : initialState.maturityTo || undefined,
        sortBy: initialState.sortBy,
        sortDir: initialState.sortDir,
        offset: initialState.offset,
      }),
      fetchFilters(),
    ]);
  } catch (error) {
    return (
      <ApiUnavailable
        message={error instanceof Error ? error.message : "неизвестная ошибка"}
      />
    );
  }

  return (
    <div className="space-y-3">
      <MarketHeader />
      <Screener
        initialData={issues}
        filters={filters}
        initialLifecycle={initialState.lifecycle}
        initialState={initialState}
      />
    </div>
  );
}
