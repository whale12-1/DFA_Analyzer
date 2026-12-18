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
          className="font-medium text-foreground underline-offset-2 hover:text-accent hover:underline"
        >
          {issue.issuer_name}
        </Link>
      ) : (
        <span
          className="font-medium text-foreground"
          title="ИНН не сопоставлен: параметры и реквизиты — в PDF «Решение о выпуске»"
        >
          {issue.issuer_name}
        </span>
      );
      return (
        <div className="flex flex-col gap-1">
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
            {issue.is_qualified_only ? (
              <span className="rounded bg-surface-muted px-1.5 py-0.5 text-[11px] text-muted ring-1 ring-inset ring-line">
                только квалы
              </span>
            ) : null}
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
        <div className="flex flex-col gap-0.5">
          <Link
            href={`/issues/${issue.id}`}
            className="font-mono text-xs text-foreground underline-offset-2 hover:text-accent hover:underline"
            title={`Карточка выпуска: ${issue.title}`}
          >
            {issue.external_id}
          </Link>
          <span className="text-xs text-muted" title={issue.title}>
            <span className="flex flex-wrap items-center gap-1">
              <OisBadge name={issue.ois_name} />
              {issue.instrument_kind && issue.instrument_kind !== "debt" ? (
                <InstrumentKindBadge kind={issue.instrument_kind} />
              ) : null}
              <span className="min-w-0">{issue.title}</span>
            </span>
          </span>
          <LegalFlags
            hasCallOption={issue.has_call_option}
            hasPutOption={issue.has_put_option}
            hasCollateral={issue.has_collateral}
          />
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
        (!hasYield ||
          (issue.metrics_skip_reason !== "missing_benchmark" &&
            issue.metrics_skip_reason !== "missing_ofz_curve"));
      return (
        <div className="flex flex-col items-end gap-0.5">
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
        <div className="flex flex-col items-start gap-1">
          <span className="tabular text-sm font-semibold text-foreground">
            {spread === null ? "нет кривой" : `${spread > 0 ? "+" : ""}${new Intl.NumberFormat("ru-RU").format(spread)} б.п.`}
          </span>
          <div className="flex flex-wrap items-center gap-1">
            <span className="text-xs text-muted">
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
        <div className="flex flex-col gap-0.5">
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
        <div className="flex flex-col items-start gap-1 text-xs">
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
              className="text-muted underline-offset-2 transition-colors hover:text-accent hover:underline"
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
}: {
  items: IssueListItem[];
  emptyMessage?: string;
  defaultSorting?: SortingState;
  /** Управляемое состояние сортировки (для серверной сортировки). */
  sorting?: SortingState;
  onSortingChange?: OnChangeFn<SortingState>;
  /** `true` — порядок строк задаёт API, клиентская сортировка не применяется. */
  manualSorting?: boolean;
}) {
  const [localSorting, setLocalSorting] = useState<SortingState>(defaultSorting);
  const isControlled = sorting !== undefined && onSortingChange !== undefined;

  const table = useReactTable({
    data: items,
    columns,
    state: { sorting: isControlled ? sorting : localSorting },
    onSortingChange: isControlled ? onSortingChange : setLocalSorting,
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

  return (
    <div className="overflow-x-auto rounded-xl border border-line bg-surface shadow-panel">
      <table className="w-full min-w-[900px] border-collapse text-sm">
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
                    aria-sort={sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : "none"}
                    className="border-b border-line px-3 py-2 text-left text-xs font-semibold tracking-wide text-muted uppercase"
                  >
                    {canSort ? (
                      <button
                        type="button"
                        onClick={header.column.getToggleSortingHandler()}
                        className="flex items-center gap-1 uppercase transition-colors hover:text-accent"
                        title="Сортировать"
                      >
                        {flexRender(header.column.columnDef.header, header.getContext())}
                        <span aria-hidden="true">{sorted === "asc" ? "▲" : sorted === "desc" ? "▼" : "↕"}</span>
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
          {table.getRowModel().rows.map((row) => (
            <tr
              key={row.id}
              className={`border-b border-line last:border-b-0 hover:bg-surface-muted/60 ${
                row.original.is_matured ? "opacity-70" : ""
              }`}
            >
              {row.getVisibleCells().map((cell) => (
                <td key={cell.id} className="px-3 py-3 align-top">
                  {flexRender(cell.column.columnDef.cell, cell.getContext())}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
