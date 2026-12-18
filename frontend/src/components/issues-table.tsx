"use client";

import Link from "next/link";
import {
  createColumnHelper,
  flexRender,
  getCoreRowModel,
  getSortedRowModel,
  useReactTable,
  type OnChangeFn,
  type SortingFn,
  type SortingState,
} from "@tanstack/react-table";
import { useState } from "react";
import {
  CouponBadge,
  DemoBadge,
  DocumentUnavailableBadge,
  ExtractionBadge,
  InstrumentKindBadge,
  LegalFlags,
  MaturedBadge,
  MetricsSkipBadge,
  OfzClampedBadge,
  OisBadge,
  PremiumBadge,
  RatingBadge,
  RiskBadge,
} from "@/components/badges";
import { issueDocumentUrl, type IssueListItem } from "@/lib/api";
import {
  couponDescription,
  formatDate,
  formatMoneyCompact,
  formatPercent,
  toNumber,
} from "@/lib/format";

/**
 * Числовая сортировка по Decimal-строке: UI сравнивает значения как число,
 * но исходные данные не пересчитываются (математика — только на backend).
 */
const numericSort: SortingFn<IssueListItem> = (rowA, rowB, columnId) => {
  const a = toNumber(rowA.getValue<string | null>(columnId) ?? null) ?? Number.NEGATIVE_INFINITY;
  const b = toNumber(rowB.getValue<string | null>(columnId) ?? null) ?? Number.NEGATIVE_INFINITY;
  return a === b ? 0 : a > b ? 1 : -1;
};

const columnHelper = createColumnHelper<IssueListItem>();

const columns = [
  columnHelper.accessor("issuer_name", {
    header: "Эмитент",
    cell: (info) => {
      const issue = info.row.original;
      const name = issue.issuer_inn ? (
        <Link
          href={`/issuers/${issue.issuer_inn}`}
          title={issue.issuer_name}
          className="line-clamp-2 font-medium leading-snug text-foreground underline-offset-2 transition-colors hover:text-accent hover:underline"
        >
          {issue.issuer_name}
        </Link>
      ) : (
        <span
          className="line-clamp-2 font-medium leading-snug text-foreground"
          title={`${issue.issuer_name} — ИНН не сопоставлен: реквизиты в PDF «Решение о выпуске»`}
        >
          {issue.issuer_name}
        </span>
      );
      return (
        <div className="flex max-w-[210px] flex-col gap-1">
          {name}
          <div className="flex flex-wrap items-center gap-1">
            {issue.risk_level ? <RiskBadge level={issue.risk_level} /> : null}
            {issue.issuer_rating ? (
              <RatingBadge rating={issue.issuer_rating} />
            ) : (
              <span
                className="text-[11px] text-muted"
                title="Действующего рейтинга АКРА и Эксперт РА у эмитента нет"
              >
                —
              </span>
            )}
            {issue.is_demo ? <DemoBadge /> : null}
            <ExtractionBadge status={issue.extraction_status} />
          </div>
        </div>
      );
    },
  }),
  columnHelper.accessor("external_id", {
    header: "Выпуск",
    cell: (info) => {
      const issue = info.row.original;
      return (
        <div className="flex max-w-[240px] flex-col gap-1">
          <Link
            href={`/issues/${issue.id}`}
            className="block max-w-[180px] truncate font-mono text-xs text-foreground underline-offset-2 transition-colors hover:text-accent hover:underline"
            title={`${issue.external_id} — ${issue.title}`}
          >
            {issue.external_id}
          </Link>
          <div className="flex flex-wrap items-center gap-1">
            <OisBadge name={issue.ois_name} />
            {issue.instrument_kind && issue.instrument_kind !== "debt" ? (
              <InstrumentKindBadge kind={issue.instrument_kind} />
            ) : null}
            <LegalFlags
              hasCallOption={issue.has_call_option}
              hasPutOption={issue.has_put_option}
              hasCollateral={issue.has_collateral}
            />
          </div>
          <span className="line-clamp-2 text-xs leading-snug text-muted" title={issue.title}>
            {issue.title}
          </span>
        </div>
      );
    },
  }),
  columnHelper.accessor("placement_date", {
    header: "Размещение",
    // Первый клик по «Размещению» — свежие сверху (сортировка уходит на backend).
    sortDescFirst: true,
    cell: (info) => {
      const issue = info.row.original;
      return (
        <div className="flex flex-col gap-0.5">
          <span className="tabular text-sm text-foreground">{formatDate(issue.placement_date)}</span>
          <span className="text-xs text-muted">
            {issue.is_qualified_only ? "только квалы" : "неквалы допущены"}
          </span>
        </div>
      );
    },
  }),
  columnHelper.display({
    id: "coupon",
    header: "Купон",
    cell: (info) => {
      const issue = info.row.original;
      return (
        <div className="flex flex-col items-start gap-1">
          {issue.coupon_type ? <CouponBadge type={issue.coupon_type} /> : null}
          <span className="text-xs text-muted">{couponDescription(issue)}</span>
        </div>
      );
    },
  }),
  columnHelper.accessor("yield_net_percent", {
    header: "Доходность, % (после НДФЛ)",
    sortingFn: numericSort,
    cell: (info) => {
      const issue = info.row.original;
      const hasYield = issue.yield_net_percent != null || issue.yield_gross_percent != null;
      const showSkipBadge =
        Boolean(issue.metrics_skip_reason) &&
        issue.metrics_skip_reason !== "matured" &&
        (!hasYield ||
          (issue.metrics_skip_reason !== "missing_benchmark" &&
            issue.metrics_skip_reason !== "missing_ofz_curve"));
      return (
        <div className="flex flex-col items-end gap-0.5 whitespace-nowrap">
          <span className="tabular font-semibold text-foreground">
            {formatPercent(issue.yield_net_percent)}
          </span>
          {hasYield ? (
            <span className="tabular text-xs text-muted">
              до налога {formatPercent(issue.yield_gross_percent)}
            </span>
          ) : null}
          {showSkipBadge ? <MetricsSkipBadge reason={issue.metrics_skip_reason} /> : null}
          {!hasYield && !showSkipBadge ? (
            <span className="tabular text-xs text-muted">
              до налога {formatPercent(issue.yield_gross_percent)}
            </span>
          ) : null}
        </div>
      );
    },
  }),
  columnHelper.accessor("spread_to_benchmark_bps", {
    header: "Премия к облигации MOEX",
    sortingFn: numericSort,
    cell: (info) => {
      const issue = info.row.original;
      return (
        <div className="flex flex-col items-start gap-1">
          <PremiumBadge spreadBps={issue.spread_to_benchmark_bps} premiumClass={issue.premium_class} />
          {issue.benchmark_secid ? (
            <span className="text-xs text-muted">
              {issue.benchmark_secid} · {formatPercent(issue.benchmark_ytm_percent)}
            </span>
          ) : null}
        </div>
      );
    },
  }),
  columnHelper.accessor("spread_to_ofz_bps", {
    header: "Спред к ОФЗ",
    sortingFn: numericSort,
    cell: (info) => {
      const issue = info.row.original;
      const spread = toNumber(issue.spread_to_ofz_bps);
      return (
        <div className="flex flex-col items-start gap-1 whitespace-nowrap">
          <span className="tabular text-sm font-semibold text-foreground">
            {spread === null ? "нет кривой" : `${spread > 0 ? "+" : ""}${new Intl.NumberFormat("ru-RU").format(spread)} б.п.`}
          </span>
          <div className="flex flex-wrap items-center gap-1">
            <span className="tabular text-xs text-muted">
              ОФЗ {formatPercent(issue.ofz_benchmark_ytm)}
            </span>
            <OfzClampedBadge clamped={issue.ofz_curve_clamped} compact />
          </div>
        </div>
      );
    },
  }),
  columnHelper.accessor("maturity_date", {
    header: "Погашение",
    cell: (info) => {
      const issue = info.row.original;
      const volume = formatMoneyCompact(issue.issue_volume);
      return (
        <div className="flex flex-col gap-0.5 whitespace-nowrap">
          <span className="tabular text-sm text-foreground">{formatDate(issue.maturity_date)}</span>
          {issue.is_matured ? (
            // Погашенный выпуск: вместо «0 дн.» — спокойный бейдж из API (`is_matured`).
            <div className="flex items-center gap-1">
              <MaturedBadge />
              <span className="tabular text-xs text-muted">{volume}</span>
            </div>
          ) : (
            <span className="tabular text-xs text-muted">
              {issue.days_to_maturity === null || issue.days_to_maturity === undefined
                ? volume
                : `${issue.days_to_maturity} дн. · ${volume}`}
            </span>
          )}
        </div>
      );
    },
  }),
  columnHelper.display({
    id: "documents",
    header: "Документы",
    cell: (info) => {
      const issue = info.row.original;
      return (
        <div className="flex flex-col items-start gap-1 text-xs whitespace-nowrap">
          <div className="flex flex-wrap items-center gap-1">
            {issue.has_document ? (
              <a
                href={issueDocumentUrl(issue.id)}
                target="_blank"
                rel="noopener noreferrer"
                className="rounded border border-line px-1.5 py-0.5 font-semibold text-accent transition-colors hover:border-accent hover:bg-surface-muted"
                title="Открыть PDF «Решение о выпуске»"
              >
                PDF
              </a>
            ) : !issue.document_unavailable_reason ? (
              <span className="text-muted">нет PDF</span>
            ) : null}
            <DocumentUnavailableBadge reason={issue.document_unavailable_reason} />
          </div>
          {issue.source_url ? (
            <a
              href={issue.source_url}
              target="_blank"
              rel="noopener noreferrer"
              className="whitespace-nowrap text-muted underline-offset-2 transition-colors hover:text-accent hover:underline"
              title="Страница выпуска на сайте ОИС"
            >
              страница ОИС ↗
            </a>
          ) : null}
        </div>
      );
    },
  }),
];


export function IssuesTable({
  items,
  emptyMessage = "Под выбранные фильтры выпусков нет.",
  defaultSorting = [{ id: "yield_net_percent", desc: true }],
  sorting,
  onSortingChange,
  manualSorting = false,
  pageSize,
  isFetching = false,
}: {
  items: IssueListItem[];
  emptyMessage?: string;
  defaultSorting?: SortingState;
  /** Управляемое состояние сортировки (для серверной сортировки). */
  sorting?: SortingState;
  onSortingChange?: OnChangeFn<SortingState>;
  /** `true` — порядок строк задаёт API, клиентская сортировка не применяется. */
  manualSorting?: boolean;
  /** Клиентская пагинация (например, для карточек эмитентов с десятками/сотнями выпусков). */
  pageSize?: number;
  /** Мягкая индикация фонового обновления без схлопывания высоты таблицы. */
  isFetching?: boolean;
}) {
  const [localSorting, setLocalSorting] = useState<SortingState>(defaultSorting);
  const [clientPage, setClientPage] = useState(0);
  const isControlled = sorting !== undefined && onSortingChange !== undefined;

  // eslint-disable-next-line react-hooks/incompatible-library -- TanStack Table v8 useReactTable returns non-memoizable helpers
  const table = useReactTable({
    data: items,
    columns,
    state: { sorting: isControlled ? sorting : localSorting },
    onSortingChange: isControlled
      ? onSortingChange
      : (updater) => {
          setLocalSorting(updater);
          setClientPage(0);
        },
    manualSorting,
    getCoreRowModel: getCoreRowModel(),
    ...(manualSorting ? {} : { getSortedRowModel: getSortedRowModel() }),
  });

  if (items.length === 0) {
    return (
      <div className="rounded-xl border border-dashed border-line bg-surface px-4 py-10 text-center text-sm text-muted">
        {emptyMessage}
      </div>
    );
  }

  const allRows = table.getRowModel().rows;
  const effectivePageSize = pageSize && pageSize > 0 ? pageSize : null;
  const totalPages = effectivePageSize ? Math.max(1, Math.ceil(allRows.length / effectivePageSize)) : 1;
  const safePage = Math.min(clientPage, totalPages - 1);
  const visibleRows = effectivePageSize
    ? allRows.slice(safePage * effectivePageSize, (safePage + 1) * effectivePageSize)
    : allRows;

  return (
    <div className="flex flex-col gap-2.5">
      <div className="overflow-x-auto rounded-xl border border-line bg-surface shadow-panel">
        <div className="loading-bar-track" aria-hidden="true">
          {isFetching ? <div className="loading-bar-indicator" /> : null}
        </div>
        <table
          className={`w-full min-w-[860px] border-collapse text-sm transition-opacity duration-150 ${
            isFetching ? "opacity-65" : "opacity-100"
          }`}
        >
          <thead className="bg-surface-muted/80">
            {table.getHeaderGroups().map((headerGroup) => (
              <tr key={headerGroup.id}>
                {headerGroup.headers.map((header) => {
                  const canSort = header.column.getCanSort();
                  const sorted = header.column.getIsSorted();
                  return (
                    <th
                      key={header.id}
                      scope="col"
                      aria-sort={
                        sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : "none"
                      }
                      className="border-b border-line px-2.5 py-2 text-left text-[11px] font-semibold tracking-wider text-muted uppercase"
                    >
                      {canSort ? (
                        <button
                          type="button"
                          onClick={header.column.getToggleSortingHandler()}
                          className="flex items-center gap-1 uppercase transition-colors hover:text-accent"
                          title="Сортировать"
                        >
                          {flexRender(header.column.columnDef.header, header.getContext())}
                          <span aria-hidden="true">
                            {sorted === "asc" ? "▲" : sorted === "desc" ? "▼" : "↕"}
                          </span>
                        </button>
                      ) : (
                        flexRender(header.column.columnDef.header, header.getContext())
                      )}
                    </th>
                  );
                })}
              </tr>
            ))}
          </thead>
          <tbody>
            {visibleRows.map((row) => (
              <tr
                key={row.id}
                className={`border-b border-line last:border-b-0 transition-colors duration-150 hover:bg-surface-muted/50 ${
                  row.original.is_matured ? "opacity-70" : ""
                }`}
              >
                {row.getVisibleCells().map((cell) => (
                  <td key={cell.id} className="px-2.5 py-2.5 align-top">
                    {flexRender(cell.column.columnDef.cell, cell.getContext())}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {effectivePageSize && allRows.length > effectivePageSize ? (
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
          <span className="tabular">
            Показаны {safePage * effectivePageSize + 1}–
            {Math.min((safePage + 1) * effectivePageSize, allRows.length)} из {allRows.length}{" "}
            выпусков
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setClientPage(Math.max(0, safePage - 1))}
              disabled={safePage === 0}
              className="h-8 rounded-md border border-line px-3 transition-colors enabled:hover:border-accent enabled:hover:text-accent disabled:opacity-40"
            >
              ← Назад
            </button>
            <span className="tabular text-[11px]">
              {safePage + 1} / {totalPages}
            </span>
            <button
              type="button"
              onClick={() => setClientPage(Math.min(totalPages - 1, safePage + 1))}
              disabled={safePage >= totalPages - 1}
              className="h-8 rounded-md border border-line px-3 transition-colors enabled:hover:border-accent enabled:hover:text-accent disabled:opacity-40"
            >
              Вперёд →
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
