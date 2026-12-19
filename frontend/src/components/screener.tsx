"use client";

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { type OnChangeFn, type SortingState } from "@tanstack/react-table";
import Link from "next/link";
import { useDeferredValue, useEffect, useMemo, useRef, useState } from "react";
import { IssuesTable } from "@/components/issues-table";
import { SegmentedControl, type SegmentedOption } from "@/components/ui";
import {
  SCREENER_PAGE_SIZE,
  fetchIssues,
  type CouponType,
  type DataScope,
  type IssueFiltersResponse,
  type IssueListResponse,
  type IssuesQuery,
  type Lifecycle,
  type RiskLevel,
  type SortField,
  type SortOrder,
} from "@/lib/api";
import { COUPON_TYPE_LABELS, RISK_LEVEL_LABELS, oisShortLabel, pluralizeRu } from "@/lib/format";

const selectClass =
  "h-8 rounded-md border border-line bg-background px-2 text-xs text-foreground outline-none transition-colors focus:border-accent";

const dateInputClass =
  "h-8 w-full rounded-md border border-line bg-background px-2 text-xs text-foreground outline-none transition-colors focus:border-accent";

/** Размер страницы: сортировка и пагинация выполняются на сервере. */
const PAGE_SIZE = SCREENER_PAGE_SIZE;

const intFormatter = new Intl.NumberFormat("ru-RU");

function formatCount(value: number): string {
  return intFormatter.format(value);
}

/** Переключатель источника данных: всё / живые ОИС / демо-данные. */
const DATA_SCOPE_OPTIONS: readonly SegmentedOption<DataScope>[] = [
  { value: "all", label: "Все", title: "Живые выпуски ОИС и демонстрационные данные" },
  { value: "live", label: "Живые ОИС", title: "Только выпуски из живых коннекторов ОИС" },
  { value: "demo", label: "Демо", title: "Только демонстрационные данные" },
];

/** Соответствие колонок таблицы полям сортировки API. */
const SORT_FIELD_BY_COLUMN: Record<string, SortField> = {
  issuer_name: "issuer_name",
  title: "title",
  yield_net_percent: "net_xirr_13",
  spread_to_benchmark_bps: "spread_to_moex_bps",
  spread_to_ofz_bps: "spread_to_ofz_bps",
  placement_date: "placement_date",
  maturity_date: "maturity_date",
  risk_level: "risk_level",
};

const COLUMN_BY_SORT_FIELD: Record<SortField, string> = {
  issuer_name: "issuer_name",
  title: "title",
  gross_xirr: "yield_net_percent",
  net_xirr_13: "yield_net_percent",
  spread_to_moex_bps: "spread_to_benchmark_bps",
  spread_to_ofz_bps: "spread_to_ofz_bps",
  placement_date: "placement_date",
  maturity_date: "maturity_date",
  risk_level: "risk_level",
};

const LIFECYCLES: readonly Lifecycle[] = ["upcoming", "active", "matured", "all"];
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

const DEFAULT_SORTING: SortingState = [{ id: "yield_net_percent", desc: true }];

export interface ScreenerInitialState {
  lifecycle: Lifecycle;
  dataScope: DataScope;
  search: string;
  oisName: string;
  couponType: CouponType | "";
  riskLevel: RiskLevel | "";
  availableToNonQualified: boolean;
  placementFrom: string;
  placementTo: string;
  maturityFrom: string;
  maturityTo: string;
  sortBy: SortField;
  sortDir: SortOrder;
  offset: number;
}

function parseClientState(searchString: string): ScreenerInitialState {
  const params = new URLSearchParams(searchString);
  const rawLifecycle = params.get("lifecycle");
  const lifecycle: Lifecycle = LIFECYCLES.includes(rawLifecycle as Lifecycle)
    ? (rawLifecycle as Lifecycle)
    : params.get("only_active") === "false"
      ? "all"
      : "active";

  const rawScope = params.get("data_scope");
  const dataScope: DataScope = DATA_SCOPES.includes(rawScope as DataScope)
    ? (rawScope as DataScope)
    : "all";

  const rawCoupon = params.get("coupon_type");
  const couponType: CouponType | "" = COUPON_TYPES.includes(rawCoupon as CouponType)
    ? (rawCoupon as CouponType)
    : "";

  const rawRisk = params.get("risk_level");
  const riskLevel: RiskLevel | "" = RISK_LEVELS.includes(rawRisk as RiskLevel)
    ? (rawRisk as RiskLevel)
    : "";

  const nonQualParam = params.get("non_qual") ?? params.get("available_to_non_qualified");
  const availableToNonQualified = nonQualParam === "true" || nonQualParam === "1";

  const rawSortBy = params.get("sort_by");
  const sortBy: SortField = SORT_FIELDS.includes(rawSortBy as SortField)
    ? (rawSortBy as SortField)
    : "net_xirr_13";

  const sortDir: SortOrder = params.get("sort_dir") === "asc" ? "asc" : "desc";

  const rawOffset = Number(params.get("offset") ?? "0");
  const offset = Number.isFinite(rawOffset) && rawOffset >= 0 ? Math.floor(rawOffset) : 0;

  const pickDate = (key: string): string => {
    const val = params.get(key) ?? "";
    return ISO_DATE_RE.test(val) ? val : "";
  };

  return {
    lifecycle,
    dataScope,
    search: params.get("search") ?? "",
    oisName: params.get("ois_name") ?? "",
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

function buildUrlSearch(state: ScreenerInitialState): string {
  const params = new URLSearchParams();
  if (state.lifecycle !== "active") {
    params.set("lifecycle", state.lifecycle);
  }
  if (state.dataScope !== "all") {
    params.set("data_scope", state.dataScope);
  }
  const trimmedSearch = state.search.trim();
  if (trimmedSearch) {
    params.set("search", trimmedSearch);
  }
  if (state.oisName) {
    params.set("ois_name", state.oisName);
  }
  if (state.couponType) {
    params.set("coupon_type", state.couponType);
  }
  if (state.riskLevel) {
    params.set("risk_level", state.riskLevel);
  }
  if (state.availableToNonQualified) {
    params.set("non_qual", "true");
  }
  if (state.placementFrom) {
    params.set("placement_from", state.placementFrom);
  }
  if (state.placementTo) {
    params.set("placement_to", state.placementTo);
  }
  if (state.maturityFrom) {
    params.set("maturity_from", state.maturityFrom);
  }
  if (state.maturityTo) {
    params.set("maturity_to", state.maturityTo);
  }
  if (state.sortBy !== "net_xirr_13") {
    params.set("sort_by", state.sortBy);
  }
  if (state.sortDir !== "desc") {
    params.set("sort_dir", state.sortDir);
  }
  if (state.offset > 0) {
    params.set("offset", String(state.offset));
  }
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}

function sortingFromApi(sortBy: SortField, sortDir: SortOrder): SortingState {
  return [{ id: COLUMN_BY_SORT_FIELD[sortBy] ?? "yield_net_percent", desc: sortDir === "desc" }];
}

function isSameState(a: ScreenerInitialState, b: ScreenerInitialState): boolean {
  return (
    a.lifecycle === b.lifecycle &&
    a.dataScope === b.dataScope &&
    a.search.trim() === b.search.trim() &&
    a.oisName === b.oisName &&
    a.couponType === b.couponType &&
    a.riskLevel === b.riskLevel &&
    a.availableToNonQualified === b.availableToNonQualified &&
    a.placementFrom === b.placementFrom &&
    a.placementTo === b.placementTo &&
    a.maturityFrom === b.maturityFrom &&
    a.maturityTo === b.maturityTo &&
    a.sortBy === b.sortBy &&
    a.sortDir === b.sortDir &&
    a.offset === b.offset
  );
}

/**
 * Скринер ЦФА: единая плоская командная панель, полная синхронизация всех
 * фильтров с URL (возврат «Назад» из карточки выпуска/эмитента сохраняет
 * состояние) и серверные сортировка/пагинация.
 */
export function Screener({
  initialData,
  filters,
  initialLifecycle = "active",
  initialState,
}: {
  initialData: IssueListResponse;
  filters: IssueFiltersResponse;
  /** Начальный жизненный цикл из URL `?lifecycle=` (по умолчанию «Действующие»). */
  initialLifecycle?: Lifecycle;
  /** Полный снимок фильтров из SSR `searchParams` (для Reload и Browser Back). */
  initialState?: ScreenerInitialState;
}) {
  const ssrSnapshot = useMemo<ScreenerInitialState>(
    () =>
      initialState ?? {
        lifecycle: initialLifecycle,
        dataScope: "all",
        search: "",
        oisName: "",
        couponType: "",
        riskLevel: "",
        availableToNonQualified: false,
        placementFrom: "",
        placementTo: "",
        maturityFrom: "",
        maturityTo: "",
        sortBy: "net_xirr_13",
        sortDir: "desc",
        offset: 0,
      },
    [initialLifecycle, initialState],
  );

  const [oisName, setOisName] = useState(ssrSnapshot.oisName);
  const [couponType, setCouponType] = useState<CouponType | "">(ssrSnapshot.couponType);
  const [riskLevel, setRiskLevel] = useState<RiskLevel | "">(ssrSnapshot.riskLevel);
  const [search, setSearch] = useState(ssrSnapshot.search);
  const [dataScope, setDataScope] = useState<DataScope>(ssrSnapshot.dataScope);
  const [availableToNonQualified, setAvailableToNonQualified] = useState(
    ssrSnapshot.availableToNonQualified,
  );
  const [lifecycle, setLifecycle] = useState<Lifecycle>(ssrSnapshot.lifecycle);
  const [placementFrom, setPlacementFrom] = useState(ssrSnapshot.placementFrom);
  const [placementTo, setPlacementTo] = useState(ssrSnapshot.placementTo);
  const [maturityFrom, setMaturityFrom] = useState(ssrSnapshot.maturityFrom);
  const [maturityTo, setMaturityTo] = useState(ssrSnapshot.maturityTo);
  const [sorting, setSorting] = useState<SortingState>(() =>
    sortingFromApi(ssrSnapshot.sortBy, ssrSnapshot.sortDir),
  );
  const [offset, setOffset] = useState(ssrSnapshot.offset);

  const hasInitialSecondary =
    ssrSnapshot.dataScope !== "all" ||
    Boolean(ssrSnapshot.placementFrom) ||
    Boolean(ssrSnapshot.placementTo) ||
    Boolean(ssrSnapshot.maturityFrom) ||
    Boolean(ssrSnapshot.maturityTo);
  const [filtersOpen, setFiltersOpen] = useState(hasInitialSecondary);
  const [presetActive, setPresetActive] = useState(
    ssrSnapshot.lifecycle === "upcoming" &&
      ssrSnapshot.availableToNonQualified &&
      ssrSnapshot.sortBy === "placement_date" &&
      ssrSnapshot.sortDir === "desc",
  );

  const deferredSearch = useDeferredValue(search);
  const urlReadyRef = useRef(false);

  const sortBy = SORT_FIELD_BY_COLUMN[sorting.at(0)?.id ?? ""] ?? "net_xirr_13";
  const sortDir: SortOrder = sorting.at(0)?.desc === false ? "asc" : "desc";

  // При возврате «Назад» (goBack) восстанавливаем фильтры из фактического URL
  // в микрозадаче (без синхронного setState в теле эффекта), прежде чем
  // разрешить replaceState перезаписывать адресную строку.
  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) {
        return;
      }
      const parsed = parseClientState(window.location.search);
      if (!isSameState(parsed, ssrSnapshot)) {
        setLifecycle(parsed.lifecycle);
        setDataScope(parsed.dataScope);
        setSearch(parsed.search);
        setOisName(parsed.oisName);
        setCouponType(parsed.couponType);
        setRiskLevel(parsed.riskLevel);
        setAvailableToNonQualified(parsed.availableToNonQualified);
        setPlacementFrom(parsed.placementFrom);
        setPlacementTo(parsed.placementTo);
        setMaturityFrom(parsed.maturityFrom);
        setMaturityTo(parsed.maturityTo);
        setSorting(sortingFromApi(parsed.sortBy, parsed.sortDir));
        setOffset(parsed.offset);
        setPresetActive(
          parsed.lifecycle === "upcoming" &&
            parsed.availableToNonQualified &&
            parsed.sortBy === "placement_date" &&
            parsed.sortDir === "desc",
        );
        if (
          parsed.dataScope !== "all" ||
          parsed.placementFrom ||
          parsed.placementTo ||
          parsed.maturityFrom ||
          parsed.maturityTo
        ) {
          setFiltersOpen(true);
        }
      }
      urlReadyRef.current = true;
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Синхронизируем ВСЕ параметры скринера с URL, сохраняя служебный history.state Next.js.
  useEffect(() => {
    if (typeof window === "undefined" || !urlReadyRef.current) {
      return;
    }
    const nextSearch = buildUrlSearch({
      lifecycle,
      dataScope,
      search: deferredSearch,
      oisName,
      couponType,
      riskLevel,
      availableToNonQualified,
      placementFrom,
      placementTo,
      maturityFrom,
      maturityTo,
      sortBy,
      sortDir,
      offset,
    });
    const nextHref = `${window.location.pathname}${nextSearch}`;
    const currentHref = `${window.location.pathname}${window.location.search}`;
    if (nextHref !== currentHref) {
      window.history.replaceState(window.history.state, "", nextHref);
    }
  }, [
    lifecycle,
    dataScope,
    deferredSearch,
    oisName,
    couponType,
    riskLevel,
    availableToNonQualified,
    placementFrom,
    placementTo,
    maturityFrom,
    maturityTo,
    sortBy,
    sortDir,
    offset,
  ]);

  // Реагируем на навигацию браузера «Назад / Вперёд» (popstate).
  useEffect(() => {
    const onPopState = () => {
      const parsed = parseClientState(window.location.search);
      setLifecycle(parsed.lifecycle);
      setDataScope(parsed.dataScope);
      setSearch(parsed.search);
      setOisName(parsed.oisName);
      setCouponType(parsed.couponType);
      setRiskLevel(parsed.riskLevel);
      setAvailableToNonQualified(parsed.availableToNonQualified);
      setPlacementFrom(parsed.placementFrom);
      setPlacementTo(parsed.placementTo);
      setMaturityFrom(parsed.maturityFrom);
      setMaturityTo(parsed.maturityTo);
      setSorting(sortingFromApi(parsed.sortBy, parsed.sortDir));
      setOffset(parsed.offset);
      setPresetActive(
        parsed.lifecycle === "upcoming" &&
          parsed.availableToNonQualified &&
          parsed.sortBy === "placement_date" &&
          parsed.sortDir === "desc",
      );
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  const placementInverted = Boolean(placementFrom && placementTo && placementFrom > placementTo);
  const maturityInverted = Boolean(maturityFrom && maturityTo && maturityFrom > maturityTo);

  const query = useMemo<IssuesQuery>(
    () => ({
      oisName: oisName || undefined,
      couponType: couponType || undefined,
      riskLevel: riskLevel || undefined,
      search: deferredSearch.trim() || undefined,
      dataScope,
      availableToNonQualified: availableToNonQualified ? true : undefined,
      lifecycle,
      placementFrom: placementInverted ? undefined : placementFrom || undefined,
      placementTo: placementInverted ? undefined : placementTo || undefined,
      maturityFrom: maturityInverted ? undefined : maturityFrom || undefined,
      maturityTo: maturityInverted ? undefined : maturityTo || undefined,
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
      lifecycle,
      placementFrom,
      placementTo,
      placementInverted,
      maturityFrom,
      maturityTo,
      maturityInverted,
      sortBy,
      sortDir,
      offset,
    ],
  );

  const currentSnapshot: ScreenerInitialState = {
    lifecycle,
    dataScope,
    search: deferredSearch,
    oisName,
    couponType,
    riskLevel,
    availableToNonQualified,
    placementFrom: placementInverted ? "" : placementFrom,
    placementTo: placementInverted ? "" : placementTo,
    maturityFrom: maturityInverted ? "" : maturityFrom,
    maturityTo: maturityInverted ? "" : maturityTo,
    sortBy,
    sortDir,
    offset,
  };
  const matchesSsr = isSameState(currentSnapshot, ssrSnapshot);

  const { data, isFetching, isError, error, refetch } = useQuery({
    queryKey: ["issues", query],
    queryFn: () => fetchIssues(query),
    initialData: matchesSsr ? initialData : undefined,
    placeholderData: keepPreviousData,
  });

  // Счётчик для сегмента «Размещаются»: один лёгкий запрос (limit=1).
  const { data: upcomingData } = useQuery({
    queryKey: ["issues-upcoming-count", dataScope],
    queryFn: () => fetchIssues({ lifecycle: "upcoming", dataScope, limit: 1 }),
    staleTime: 60_000,
  });
  const upcomingTotal = upcomingData?.total ?? null;

  const lifecycleOptions = useMemo<SegmentedOption<Lifecycle>[]>(
    () => [
      {
        value: "upcoming",
        label: "Размещаются",
        count: upcomingTotal ?? undefined,
        title: "Выпуски, которые ещё размещаются или откроются к размещению",
      },
      { value: "active", label: "Действующие", title: "Размещены и ещё не погашены" },
      { value: "matured", label: "Погашенные", title: "Срок погашения уже прошёл" },
      { value: "all", label: "Все", title: "Без отсечения по жизненному циклу" },
    ],
    [upcomingTotal],
  );

  const issues = data?.items ?? [];
  const total = data?.total ?? 0;
  const pageEnd = Math.min(offset + PAGE_SIZE, total);
  const currentPage = total === 0 ? 0 : Math.floor(offset / PAGE_SIZE) + 1;
  const totalPages = total === 0 ? 0 : Math.ceil(total / PAGE_SIZE);
  const hasPrevious = offset > 0;
  const hasNext = offset + PAGE_SIZE < total;

  const hasSecondaryFilters =
    dataScope !== "all" ||
    Boolean(placementFrom) ||
    Boolean(placementTo) ||
    Boolean(maturityFrom) ||
    Boolean(maturityTo) ||
    presetActive;

  const hasFilters =
    Boolean(oisName) ||
    Boolean(couponType) ||
    Boolean(riskLevel) ||
    Boolean(search) ||
    availableToNonQualified ||
    lifecycle !== "active" ||
    hasSecondaryFilters;

  const handleLifecycleChange = (value: Lifecycle) => {
    setLifecycle(value);
    setPresetActive(false);
    setOffset(0);
  };

  /**
   * Быстрый пресет «Новые для неквалов»: будущие и открытые размещения,
   * доступные неквалифицированным инвесторам, свежие сверху.
   */
  const applyPreset = () => {
    if (presetActive) {
      setPresetActive(false);
      setLifecycle("active");
      setAvailableToNonQualified(false);
      setSorting(DEFAULT_SORTING);
      setOffset(0);
      return;
    }
    setPresetActive(true);
    setLifecycle("upcoming");
    setAvailableToNonQualified(true);
    setSorting([{ id: "placement_date", desc: true }]);
    setOffset(0);
  };

  const resetFilters = () => {
    setOisName("");
    setCouponType("");
    setRiskLevel("");
    setSearch("");
    setDataScope("all");
    setAvailableToNonQualified(false);
    setLifecycle("active");
    setPresetActive(false);
    setPlacementFrom("");
    setPlacementTo("");
    setMaturityFrom("");
    setMaturityTo("");
    setSorting(DEFAULT_SORTING);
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
    <section className="flex min-w-0 flex-col gap-2.5">
      {/* Компактная строка заголовка */}
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div className="flex flex-wrap items-baseline gap-2.5">
          <h1 className="text-lg font-semibold leading-tight tracking-tight text-foreground">
            Скринер ЦФА
          </h1>
          <span className="tabular text-xs text-muted">
            {isFetching
              ? "обновляю…"
              : `${formatCount(total)} ${pluralizeRu(total, "выпуск", "выпуска", "выпусков")}`}
          </span>
        </div>
        <Link
          href="/upcoming"
          className="text-xs font-medium text-accent transition-colors hover:text-foreground"
        >
          Радар анонсов →
        </Link>
      </div>

      {/* Единая плоская командная панель фильтров */}
      <div className="panel">
        <div className="flex flex-wrap items-center gap-2 px-3 py-2">
          <SegmentedControl
            options={lifecycleOptions}
            value={lifecycle}
            onChange={handleLifecycleChange}
            ariaLabel="Жизненный цикл выпусков"
            size="sm"
          />

          <input
            type="search"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
              setOffset(0);
            }}
            aria-label="Поиск выпусков"
            placeholder="Эмитент, тикер или ИНН"
            className="h-8 min-w-[160px] flex-1 rounded-md border border-line bg-background px-2.5 text-xs text-foreground outline-none transition-colors focus:border-accent xl:max-w-[240px]"
          />

          <select
            value={oisName}
            onChange={(event) => {
              setOisName(event.target.value);
              setOffset(0);
            }}
            aria-label="Площадка ОИС"
            className={`${selectClass} w-[132px]`}
          >
            <option value="">Все ОИС</option>
            {filters.ois_names.map((name) => (
              <option key={name} value={name} title={name}>
                {oisShortLabel(name)}
              </option>
            ))}
          </select>

          <select
            value={couponType}
            onChange={(event) => {
              setCouponType(event.target.value as CouponType | "");
              setOffset(0);
            }}
            aria-label="Тип купона"
            className={`${selectClass} w-[126px]`}
          >
            <option value="">Любой купон</option>
            {filters.coupon_types.map((type) => (
              <option key={type} value={type}>
                {COUPON_TYPE_LABELS[type]}
              </option>
            ))}
          </select>

          <select
            value={riskLevel}
            onChange={(event) => {
              setRiskLevel(event.target.value as RiskLevel | "");
              setOffset(0);
            }}
            aria-label="Уровень риска"
            className={`${selectClass} w-[114px]`}
          >
            <option value="">Любой риск</option>
            {filters.risk_levels.map((level) => (
              <option key={level} value={level}>
                {RISK_LEVEL_LABELS[level]}
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={() => {
              setAvailableToNonQualified((prev) => !prev);
              setPresetActive(false);
              setOffset(0);
            }}
            aria-pressed={availableToNonQualified}
            title="Только выпуски, доступные неквалифицированным инвесторам"
            className={`h-8 shrink-0 whitespace-nowrap rounded-md border px-2.5 text-xs font-medium transition-colors ${
              availableToNonQualified
                ? "border-accent bg-accent/10 text-accent"
                : "border-line bg-background text-muted hover:border-line-strong hover:text-foreground"
            }`}
          >
            Неквалы
          </button>

          <button
            type="button"
            onClick={() => setFiltersOpen((value) => !value)}
            aria-expanded={filtersOpen}
            className="inline-flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md border border-line bg-background px-2.5 text-xs font-medium text-muted transition-colors hover:border-line-strong hover:text-foreground"
          >
            <span>Фильтры</span>
            {hasSecondaryFilters ? (
              <span className="h-1.5 w-1.5 rounded-full bg-accent" aria-hidden="true" />
            ) : null}
            <span aria-hidden="true" className="text-[10px]">
              {filtersOpen ? "▲" : "▾"}
            </span>
          </button>

          {hasFilters ? (
            <button
              type="button"
              onClick={resetFilters}
              className="h-8 shrink-0 whitespace-nowrap rounded-md px-2 text-xs text-muted transition-colors hover:bg-surface-muted hover:text-foreground"
            >
              Сбросить
            </button>
          ) : null}
        </div>

        {/* Раскрывающаяся панель дополнительных фильтров */}
        {filtersOpen ? (
          <div className="flex flex-col gap-2.5 border-t border-line bg-background/60 px-3 py-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] font-medium text-muted">Данные</span>
                <SegmentedControl
                  options={DATA_SCOPE_OPTIONS}
                  value={dataScope}
                  onChange={(value) => {
                    setDataScope(value);
                    setOffset(0);
                  }}
                  ariaLabel="Источник данных"
                  size="xs"
                />
              </div>

              <button
                type="button"
                onClick={applyPreset}
                aria-pressed={presetActive}
                title="Будущие и открытые размещения, доступные неквалифицированным инвесторам, свежие сверху"
                className={`h-7 shrink-0 whitespace-nowrap rounded-md border px-2.5 text-xs font-medium transition-colors ${
                  presetActive
                    ? "border-accent bg-accent/10 text-accent"
                    : "border-line bg-surface text-muted hover:border-line-strong hover:text-foreground"
                }`}
              >
                Новые для неквалов
              </button>
            </div>

            <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
              <label className="flex flex-col gap-1 text-[11px] text-muted">
                Размещение с
                <input
                  type="date"
                  value={placementFrom}
                  onChange={(event) => {
                    setPlacementFrom(event.target.value);
                    setOffset(0);
                  }}
                  className={dateInputClass}
                />
              </label>
              <label className="flex flex-col gap-1 text-[11px] text-muted">
                Размещение по
                <input
                  type="date"
                  value={placementTo}
                  onChange={(event) => {
                    setPlacementTo(event.target.value);
                    setOffset(0);
                  }}
                  className={dateInputClass}
                />
              </label>
              <label className="flex flex-col gap-1 text-[11px] text-muted">
                Погашение с
                <input
                  type="date"
                  value={maturityFrom}
                  onChange={(event) => {
                    setMaturityFrom(event.target.value);
                    setOffset(0);
                  }}
                  className={dateInputClass}
                />
              </label>
              <label className="flex flex-col gap-1 text-[11px] text-muted">
                Погашение по
                <input
                  type="date"
                  value={maturityTo}
                  onChange={(event) => {
                    setMaturityTo(event.target.value);
                    setOffset(0);
                  }}
                  className={dateInputClass}
                />
              </label>
            </div>

            {placementInverted || maturityInverted ? (
              <div
                role="alert"
                className="flex flex-col gap-0.5 rounded-md border border-risk-medium/40 bg-risk-medium-bg px-3 py-2 text-xs text-risk-medium"
              >
                {placementInverted ? (
                  <p>
                    Некорректный интервал размещения: дата «с» позже даты «по». Фильтр по
                    размещению временно не применён.
                  </p>
                ) : null}
                {maturityInverted ? (
                  <p>
                    Некорректный интервал погашения: дата «с» позже даты «по». Фильтр по погашению
                    временно не применён.
                  </p>
                ) : null}
              </div>
            ) : (
              <p className="text-[11px] text-muted">
                Даты включительно. Сортировка по колонкам работает по всей выборке.
              </p>
            )}
          </div>
        ) : null}
      </div>

      {isError ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-risk-high/40 bg-risk-high-bg px-3.5 py-2.5 text-xs text-risk-high">
          <span>
            Не удалось загрузить выпуски: {error instanceof Error ? error.message : "неизвестная ошибка"}
          </span>
          <button
            type="button"
            onClick={() => void refetch()}
            className="rounded border border-risk-high/40 px-2.5 py-1 font-medium transition-colors hover:bg-risk-high/10"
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
        isFetching={isFetching}
      />

      <div className="flex flex-wrap items-center justify-between gap-3 pt-0.5 text-xs text-muted">
        <span className="tabular">
          Показаны {total === 0 ? 0 : formatCount(offset + 1)}–{formatCount(pageEnd)} из{" "}
          {formatCount(total)}
        </span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            disabled={!hasPrevious || isFetching}
            aria-label="Предыдущая страница"
            className="h-7 rounded border border-line bg-surface px-2.5 text-xs text-foreground transition-colors enabled:hover:border-accent enabled:hover:text-accent disabled:opacity-35"
          >
            ←
          </button>
          <span className="tabular min-w-[4rem] text-center text-xs text-foreground">
            {currentPage} / {totalPages}
          </span>
          <button
            type="button"
            onClick={() => setOffset(offset + PAGE_SIZE)}
            disabled={!hasNext || isFetching}
            aria-label="Следующая страница"
            className="h-7 rounded border border-line bg-surface px-2.5 text-xs text-foreground transition-colors enabled:hover:border-accent enabled:hover:text-accent disabled:opacity-35"
          >
            →
          </button>
        </div>
      </div>
    </section>
  );
}
