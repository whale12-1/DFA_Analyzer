"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useDeferredValue, useMemo, useState } from "react";
import { IssuesTable } from "@/components/issues-table";
import {
  fetchIssues,
  type CouponType,
  type IssueFiltersResponse,
  type IssueListResponse,
  type IssuesQuery,
  type RiskLevel,
} from "@/lib/api";
import { COUPON_TYPE_LABELS, RISK_LEVEL_LABELS } from "@/lib/format";

const selectClass =
  "h-9 rounded-md border border-line bg-surface px-2 text-sm text-foreground outline-none focus:border-accent";

/**
 * Скринер ЦФА: фильтры дергают API (TanStack Query), сортировка — на клиенте
 * по уже полученным данным. Финансовые величины не пересчитываются.
 */
export function Screener({
  initialData,
  filters,
}: {
  initialData: IssueListResponse;
  filters: IssueFiltersResponse;
}) {
  const [oisName, setOisName] = useState("");
  const [couponType, setCouponType] = useState<CouponType | "">("");
  const [riskLevel, setRiskLevel] = useState<RiskLevel | "">("");
  const [search, setSearch] = useState("");
  const [availableToNonQualified, setAvailableToNonQualified] = useState(false);

  const deferredSearch = useDeferredValue(search);

  const query = useMemo<IssuesQuery>(
    () => ({
      oisName: oisName || undefined,
      couponType: couponType || undefined,
      riskLevel: riskLevel || undefined,
      search: deferredSearch.trim() || undefined,
      availableToNonQualified: availableToNonQualified ? true : undefined,
      limit: 100,
    }),
    [oisName, couponType, riskLevel, deferredSearch, availableToNonQualified],
  );

  const isDefaultQuery =
    !query.oisName &&
    !query.couponType &&
    !query.riskLevel &&
    !query.search &&
    query.availableToNonQualified === undefined;

  const { data, isFetching, isError, error, refetch } = useQuery({
    queryKey: ["issues", query],
    queryFn: () => fetchIssues(query),
    initialData: isDefaultQuery ? initialData : undefined,
    placeholderData: keepPreviousData,
  });

  const issues = data?.items ?? [];
  const hasFilters =
    Boolean(oisName) ||
    Boolean(couponType) ||
    Boolean(riskLevel) ||
    Boolean(search) ||
    availableToNonQualified;

  const resetFilters = () => {
    setOisName("");
    setCouponType("");
    setRiskLevel("");
    setSearch("");
    setAvailableToNonQualified(false);
  };

  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h1 className="text-xl font-semibold tracking-tight">Скринер ЦФА</h1>
        <p className="max-w-3xl text-sm text-muted">
          Эффективная доходность (XIRR) считается на backend в Decimal до и после НДФЛ,
          премия — к облигации того же эмитента на Мосбирже с ближайшей датой погашения.
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-3 rounded-lg border border-line bg-surface p-3">
        <label className="flex flex-col gap-1 text-xs text-muted">
          Поиск
          <input
            type="search"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Эмитент, название или ИНН"
            className="h-9 w-64 rounded-md border border-line bg-surface px-2 text-sm text-foreground outline-none focus:border-accent"
          />
        </label>

        <label className="flex flex-col gap-1 text-xs text-muted">
          ОИС
          <select
            value={oisName}
            onChange={(event) => setOisName(event.target.value)}
            className={`${selectClass} w-40`}
          >
            <option value="">Все ОИС</option>
            {filters.ois_names.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </label>

        <label className="flex flex-col gap-1 text-xs text-muted">
          Тип купона
          <select
            value={couponType}
            onChange={(event) => setCouponType(event.target.value as CouponType | "")}
            className={`${selectClass} w-40`}
          >
            <option value="">Любой</option>
            {filters.coupon_types.map((type) => (
              <option key={type} value={type}>
                {COUPON_TYPE_LABELS[type]}
              </option>
            ))}
          </select>
        </label>

        <label className="flex flex-col gap-1 text-xs text-muted">
          Риск
          <select
            value={riskLevel}
            onChange={(event) => setRiskLevel(event.target.value as RiskLevel | "")}
            className={`${selectClass} w-36`}
          >
            <option value="">Любой</option>
            {filters.risk_levels.map((level) => (
              <option key={level} value={level}>
                {RISK_LEVEL_LABELS[level]}
              </option>
            ))}
          </select>
        </label>

        <label className="flex h-9 items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={availableToNonQualified}
            onChange={(event) => setAvailableToNonQualified(event.target.checked)}
            className="h-4 w-4 rounded border-line accent-[var(--accent)]"
          />
          Доступно неквалам
        </label>

        <div className="ml-auto flex items-center gap-3">
          {hasFilters ? (
            <button
              type="button"
              onClick={resetFilters}
              className="h-9 rounded-md border border-line px-3 text-sm text-muted transition-colors hover:border-accent hover:text-accent"
            >
              Сбросить
            </button>
          ) : null}
          <span className="text-xs text-muted">
            {isFetching ? "обновляю…" : `всего: ${data?.total ?? 0}`}
          </span>
        </div>
      </div>

      {isError ? (
        <div className="rounded-lg border border-risk-high/40 bg-risk-high-bg px-4 py-3 text-sm text-risk-high">
          Не удалось загрузить выпуски: {error instanceof Error ? error.message : "неизвестная ошибка"}
          <button
            type="button"
            onClick={() => void refetch()}
            className="ml-3 rounded border border-risk-high/40 px-2 py-0.5 text-xs"
          >
            Повторить
          </button>
        </div>
      ) : null}

      <IssuesTable items={issues} />

      <p className="text-xs text-muted">
        Сортировка по любому числовому столбцу — клиентская (по текущей выборке).
        Фильтры применяются на сервере: {data?.limit ?? 0} выпусков на страницу,
        смещение {data?.offset ?? 0}.
      </p>
    </section>
  );
}
