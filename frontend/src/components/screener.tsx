"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { type OnChangeFn, type SortingState } from "@tanstack/react-table";
import { useDeferredValue, useMemo, useState } from "react";
import { IssuesTable } from "@/components/issues-table";
import {
  fetchIssues,
  type CouponType,
  type DataScope,
  type IssueFiltersResponse,
  type IssueListResponse,
  type IssuesQuery,
  type RiskLevel,
  type SortField,
  type SortOrder,
} from "@/lib/api";
import { COUPON_TYPE_LABELS, RISK_LEVEL_LABELS } from "@/lib/format";

const selectClass =
  "h-9 rounded-md border border-line bg-surface px-2 text-sm text-foreground outline-none focus:border-accent";

/** Размер страницы: сортировка и пагинация выполняются на сервере. */
const PAGE_SIZE = 10;

/** Переключатель источника данных: всё / живые ОИС / демо-seed. */
const DATA_SCOPE_OPTIONS: { value: DataScope; label: string; hint: string }[] = [
  { value: "all", label: "Все", hint: "Живые выпуски ОИС и демонстрационные данные" },
  { value: "live", label: "Живые ОИС", hint: "Только выпуски из живых коннекторов ОИС" },
  { value: "demo", label: "Демо", hint: "Только демонстрационные данные seed" },
];

/** Соответствие колонок таблицы полям сортировки API. */
const SORT_FIELD_BY_COLUMN: Record<string, SortField> = {
  yield_net_percent: "net_xirr_13",
  spread_to_benchmark_bps: "spread_to_moex_bps",
  spread_to_ofz_bps: "spread_to_ofz_bps",
  maturity_date: "maturity_date",
};

const DEFAULT_SORTING: SortingState = [{ id: "yield_net_percent", desc: true }];

/**
 * Скринер ЦФА: фильтры, сортировка и пагинация — серверные (TanStack Query).
 * Финансовые величины приходят из API готовыми и не пересчитываются.
 */
export function Screener({
  initialData,
  filters,
  initialOnlyActive = true,
}: {
  initialData: IssueListResponse;
  filters: IssueFiltersResponse;
  /** Начальное состояние фильтра «Только действующие» (из URL `?only_active=false`). */
  initialOnlyActive?: boolean;
}) {
  const [oisName, setOisName] = useState("");
  const [couponType, setCouponType] = useState<CouponType | "">("");
  const [riskLevel, setRiskLevel] = useState<RiskLevel | "">("");
  const [search, setSearch] = useState("");
  const [dataScope, setDataScope] = useState<DataScope>("all");
  const [availableToNonQualified, setAvailableToNonQualified] = useState(false);
  const [onlyActive, setOnlyActive] = useState(initialOnlyActive);
  const [sorting, setSorting] = useState<SortingState>(DEFAULT_SORTING);
  const [offset, setOffset] = useState(0);

  const deferredSearch = useDeferredValue(search);

  // Любое изменение фильтра возвращает на первую страницу.
  const handleSearchChange = (value: string) => {
    setSearch(value);
    setOffset(0);
  };
  const handleDataScopeChange = (value: DataScope) => {
    setDataScope(value);
    setOffset(0);
  };
  const handleOisChange = (value: string) => {
    setOisName(value);
    setOffset(0);
  };
  const handleCouponTypeChange = (value: CouponType | "") => {
    setCouponType(value);
    setOffset(0);
  };
  const handleRiskLevelChange = (value: RiskLevel | "") => {
    setRiskLevel(value);
    setOffset(0);
  };
  const handleNonQualifiedChange = (value: boolean) => {
    setAvailableToNonQualified(value);
    setOffset(0);
  };
  /**
   * Показ погашенных выпусков синхронизирован с URL: `?only_active=false`
   * включает их, значение по умолчанию (только действующие) параметр убирает.
   * `history.replaceState` — «мягкое» обновление адреса без перезапроса SSR.
   */
  const handleOnlyActiveChange = (value: boolean) => {
    setOnlyActive(value);
    setOffset(0);
    const url = new URL(window.location.href);
    if (value) {
      url.searchParams.delete("only_active");
    } else {
      url.searchParams.set("only_active", "false");
    }
    window.history.replaceState(null, "", `${url.pathname}${url.search}`);
  };

  const sortBy = SORT_FIELD_BY_COLUMN[sorting.at(0)?.id ?? ""] ?? "net_xirr_13";
  const sortDir: SortOrder = sorting.at(0)?.desc === false ? "asc" : "desc";

  const query = useMemo<IssuesQuery>(
    () => ({
      oisName: oisName || undefined,
      couponType: couponType || undefined,
      riskLevel: riskLevel || undefined,
      search: deferredSearch.trim() || undefined,
      dataScope,
      availableToNonQualified: availableToNonQualified ? true : undefined,
      onlyActive,
      sortBy,
      sortDir,
      limit: PAGE_SIZE,
      offset,
    }),
    [
      oisName,
      couponType,
      riskLevel,
      deferredSearch,
      dataScope,
      availableToNonQualified,
      onlyActive,
      sortBy,
      sortDir,
      offset,
    ],
  );

  const isDefaultQuery =
    !query.oisName &&
    !query.couponType &&
    !query.riskLevel &&
    !query.search &&
    query.dataScope === "all" &&
    query.availableToNonQualified === undefined &&
    query.onlyActive === initialOnlyActive &&
    query.sortBy === "net_xirr_13" &&
    query.sortDir === "desc" &&
    offset === 0;

  const { data, isFetching, isError, error, refetch } = useQuery({
    queryKey: ["issues", query],
    queryFn: () => fetchIssues(query),
    initialData: isDefaultQuery ? initialData : undefined,
    placeholderData: keepPreviousData,
  });

  const issues = data?.items ?? [];
  const total = data?.total ?? 0;
  const pageEnd = Math.min(offset + PAGE_SIZE, total);
  const hasPrevious = offset > 0;
  const hasNext = offset + PAGE_SIZE < total;

  const hasFilters =
    Boolean(oisName) ||
    Boolean(couponType) ||
    Boolean(riskLevel) ||
    Boolean(search) ||
    dataScope !== "all" ||
    availableToNonQualified ||
    !onlyActive;

  const resetFilters = () => {
    setOisName("");
    setCouponType("");
    setRiskLevel("");
    setSearch("");
    setDataScope("all");
    setAvailableToNonQualified(false);
    handleOnlyActiveChange(true);
    setOffset(0);
  };

  const handleSortingChange: OnChangeFn<SortingState> = (updater) => {
    setSorting((previous) => {
      const next = typeof updater === "function" ? updater(previous) : updater;
      return next.length === 0 ? DEFAULT_SORTING : next;
    });
    setOffset(0);
  };


  return (
    <section className="flex flex-col gap-4">
      <div className="flex flex-col gap-1">
        <h1 className="text-xl font-semibold tracking-tight">Скринер ЦФА</h1>
        <p className="max-w-3xl text-sm text-muted">
          Эффективная доходность (XIRR) и спреды считаются на backend в Decimal: до и
          после НДФЛ, G-spread к кривой ОФЗ и премия к облигации того же эмитента на
          Мосбирже. Сортировка и пагинация выполняются в SQL по материализованным
          метрикам.
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-3 rounded-lg border border-line bg-surface p-3">
        <div className="flex flex-col gap-1 text-xs text-muted">
          Данные
          <div
            role="group"
            aria-label="Источник данных"
            className="flex h-9 items-center gap-0.5 rounded-md border border-line p-0.5"
          >
            {DATA_SCOPE_OPTIONS.map((option) => {
              const active = dataScope === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  onClick={() => handleDataScopeChange(option.value)}
                  aria-pressed={active}
                  title={option.hint}
                  className={`h-8 rounded px-2 text-xs transition-colors ${
                    active
                      ? "bg-surface-muted font-semibold text-foreground ring-1 ring-inset ring-accent"
                      : "text-muted hover:text-accent"
                  }`}
                >
                  {option.label}
                </button>
              );
            })}
          </div>
        </div>

        <label className="flex flex-col gap-1 text-xs text-muted">
          Поиск
          <input
            type="search"
            value={search}
            onChange={(event) => handleSearchChange(event.target.value)}
            placeholder="Эмитент, название или ИНН"
            className="h-9 w-64 rounded-md border border-line bg-surface px-2 text-sm text-foreground outline-none focus:border-accent"
          />
        </label>

        <label className="flex flex-col gap-1 text-xs text-muted">
          ОИС
          <select
            value={oisName}
            onChange={(event) => handleOisChange(event.target.value)}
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
            onChange={(event) => handleCouponTypeChange(event.target.value as CouponType | "")}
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
            onChange={(event) => handleRiskLevelChange(event.target.value as RiskLevel | "")}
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
            onChange={(event) => handleNonQualifiedChange(event.target.checked)}
            className="h-4 w-4 rounded border-line accent-[var(--accent)]"
          />
          Доступно неквалам
        </label>

        <label
          className="flex h-9 items-center gap-2 text-sm"
          title="Погашенные выпуски скрыты: дата погашения уже прошла"
        >
          <input
            type="checkbox"
            checked={onlyActive}
            onChange={(event) => handleOnlyActiveChange(event.target.checked)}
            className="h-4 w-4 rounded border-line accent-[var(--accent)]"
          />
          Только действующие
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

      <IssuesTable
        items={issues}
        sorting={sorting}
        onSortingChange={handleSortingChange}
        manualSorting
      />

      <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-muted">
        <span>
          Сортировка и пагинация — серверные (SQL, `NULLS LAST`): строки{" "}
          <span className="tabular">
            {total === 0 ? 0 : offset + 1}–{pageEnd}
          </span>{" "}
          из <span className="tabular">{total}</span>.
        </span>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            disabled={!hasPrevious || isFetching}
            className="h-8 rounded-md border border-line px-3 transition-colors enabled:hover:border-accent enabled:hover:text-accent disabled:opacity-40"
          >
            ← Назад
          </button>
          <button
            type="button"
            onClick={() => setOffset(offset + PAGE_SIZE)}
            disabled={!hasNext || isFetching}
            className="h-8 rounded-md border border-line px-3 transition-colors enabled:hover:border-accent enabled:hover:text-accent disabled:opacity-40"
          >
            Вперёд →
          </button>
        </div>
      </div>
    </section>
  );
}
