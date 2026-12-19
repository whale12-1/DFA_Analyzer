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
import { useMemo, useState } from "react";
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
  formatBps,
  formatDate,
  formatMoneyCompact,
  formatPercent,
  metricsSkipReasonHint,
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

/** Сортировка строк с учётом русского алфавита для клиентского режима таблицы. */
const textSort: SortingFn<IssueListItem> = (rowA, rowB, columnId) => {
  const a = rowA.getValue<string | null>(columnId) ?? "";
  const b = rowB.getValue<string | null>(columnId) ?? "";
  return a.localeCompare(b, "ru");
};

const RIGHT_ALIGNED_COLUMNS = new Set([
  "placement_date",
  "yield_net_percent",
  "spread_to_benchmark_bps",
  "spread_to_ofz_bps",
  "maturity_date",
]);

const COLGROUP_WITH_ISSUER: Record<string, string> = {
  issuer_name: "w-[16.5%] xl:w-[15%]",
  title: "w-[17%] xl:w-[15.5%]",
  placement_date: "hidden xl:table-cell xl:w-[8%]",
  coupon: "w-[10%] xl:w-[9%]",
  yield_net_percent: "w-[10%] xl:w-[9%]",
  spread_to_benchmark_bps: "w-[13.5%] xl:w-[12.5%]",
  spread_to_ofz_bps: "w-[12.5%] xl:w-[12%]",
  maturity_date: "w-[12.5%] xl:w-[11.5%]",
  documents: "w-[8%] xl:w-[7.5%]",
};

const COLGROUP_WITHOUT_ISSUER: Record<string, string> = {
  title: "w-[30%] xl:w-[27%]",
  placement_date: "hidden xl:table-cell xl:w-[10%]",
  coupon: "w-[13%] xl:w-[12%]",
  yield_net_percent: "w-[12%] xl:w-[11%]",
  spread_to_benchmark_bps: "w-[14%] xl:w-[12%]",
  spread_to_ofz_bps: "w-[11%] xl:w-[10%]",
  maturity_date: "w-[11%] xl:w-[10%]",
  documents: "w-[9%] xl:w-[8%]",
};

function ofzNullTitle(issue: IssueListItem): string {
  if (issue.is_matured) {
    return "Выпуск погашен — спред к текущей кривой ОФЗ не рассчитывается";
  }
  if (issue.metrics_skip_reason === "missing_ofz_curve") {
    return "Кривая ОФЗ на дату расчёта отсутствует — G-spread не рассчитан";
  }
  if (issue.metrics_skip_reason) {
    return metricsSkipReasonHint(issue.metrics_skip_reason) ?? "G-spread к кривой ОФЗ не рассчитан";
  }
  return "G-spread к кривой ОФЗ не рассчитан";
}

const columnHelper = createColumnHelper<IssueListItem>();

function buildColumns(hideIssuerColumn: boolean) {
  const issuerColumn = columnHelper.accessor("issuer_name", {
    header: "Эмитент",
    sortingFn: textSort,
    sortDescFirst: false,
    cell: (info) => {
      const issue = info.row.original;
      return (
        <div className="min-w-0">
          {issue.issuer_inn ? (
            <Link
              href={`/issuers/${issue.issuer_inn}`}
              title={issue.issuer_name}
              className="block truncate text-[13px] font-medium leading-[18px] text-foreground underline-offset-2 transition-colors hover:text-accent hover:underline"
            >
              {issue.issuer_name}
            </Link>
          ) : (
            <span
              className="block truncate text-[13px] font-medium leading-[18px] text-foreground"
              title={`${issue.issuer_name} — ИНН не сопоставлен: реквизиты в PDF «Решение о выпуске»`}
            >
              {issue.issuer_name}
            </span>
          )}
          <div className="mt-0.5 flex items-center gap-1 overflow-hidden">
            {issue.risk_level ? <RiskBadge level={issue.risk_level} /> : null}
            {issue.issuer_rating ? (
              <RatingBadge
                rating={issue.issuer_rating}
                title={`Действующий кредитный рейтинг: ${issue.issuer_rating}`}
              />
            ) : (
              <span
                className="text-[11px] leading-4 text-muted"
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
  });

  const restColumns = [
    columnHelper.accessor("title", {
      header: "Выпуск",
      sortingFn: textSort,
      sortDescFirst: false,
      cell: (info) => {
        const issue = info.row.original;
        return (
          <div className="min-w-0">
            <Link
              href={`/issues/${issue.id}`}
              className="block truncate font-mono text-xs font-medium leading-[18px] text-foreground underline-offset-2 transition-colors hover:text-accent hover:underline"
              title={issue.title}
            >
              {issue.external_id}
            </Link>
            <div className="mt-0.5 flex items-center gap-1.5 overflow-hidden">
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
          <div className="min-w-0 text-right">
            <div
              className="tabular truncate text-xs leading-[18px] text-foreground"
              title={issue.placement_date ? undefined : "Дата размещения не указана"}
            >
              {formatDate(issue.placement_date)}
            </div>
            <div className="mt-0.5 truncate text-[11px] leading-4 text-muted">
              {issue.is_qualified_only ? "квалы" : "неквалы"}
            </div>
          </div>
        );
      },
    }),
    columnHelper.display({
      id: "coupon",
      header: "Купон",
      cell: (info) => {
        const issue = info.row.original;
        const description = couponDescription(issue);
        return (
          <div className="min-w-0">
            <div
              className="tabular truncate text-xs leading-[18px] text-foreground"
              title={
                description === "—"
                  ? "Ставка купона не указана в документе или ещё не разобрана"
                  : description
              }
            >
              {description}
            </div>
            <div className="mt-0.5 overflow-hidden leading-4">
              {issue.coupon_type ? (
                <CouponBadge type={issue.coupon_type} />
              ) : (
                <span className="text-[11px] text-muted" title="Тип купона не указан">
                  —
                </span>
              )}
            </div>
          </div>
        );
      },
    }),
    columnHelper.accessor("yield_net_percent", {
      header: "XIRR нетто",
      sortingFn: numericSort,
      sortDescFirst: true,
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
          <div className="min-w-0 text-right">
            {issue.yield_net_percent != null ? (
              <div className="tabular text-xs font-semibold leading-[18px] text-foreground">
                {formatPercent(issue.yield_net_percent)}
              </div>
            ) : (
              <div
                className="tabular text-xs leading-[18px] text-muted"
                title={
                  metricsSkipReasonHint(issue.metrics_skip_reason) ??
                  "Доходность к погашению (XIRR после НДФЛ) не рассчитана"
                }
              >
                —
              </div>
            )}
            <div className="mt-0.5 flex items-center justify-end gap-1 overflow-hidden">
              {hasYield ? (
                <span
                  className="tabular truncate text-[11px] leading-4 text-muted"
                  title="Эффективная доходность до удержания НДФЛ"
                >
                  до {formatPercent(issue.yield_gross_percent)}
                </span>
              ) : null}
              {showSkipBadge ? <MetricsSkipBadge reason={issue.metrics_skip_reason} /> : null}
            </div>
          </div>
        );
      },
    }),
    columnHelper.accessor("spread_to_benchmark_bps", {
      header: "Премия MOEX",
      sortingFn: numericSort,
      sortDescFirst: true,
      cell: (info) => {
        const issue = info.row.original;
        return (
          <div className="min-w-0 text-right">
            <div className="leading-[18px]">
              <PremiumBadge
                spreadBps={issue.spread_to_benchmark_bps}
                premiumClass={issue.premium_class}
              />
            </div>
            {issue.benchmark_secid ? (
              <div
                className="tabular mt-0.5 truncate text-[11px] leading-4 text-muted"
                title={`Ориентир MOEX: ${issue.benchmark_secid} · ${formatPercent(issue.benchmark_ytm_percent)}`}
              >
                {issue.benchmark_secid} · {formatPercent(issue.benchmark_ytm_percent)}
              </div>
            ) : null}
          </div>
        );
      },
    }),
    columnHelper.accessor("spread_to_ofz_bps", {
      header: "G-spread",
      sortingFn: numericSort,
      sortDescFirst: true,
      cell: (info) => {
        const issue = info.row.original;
        const spread = toNumber(issue.spread_to_ofz_bps);
        return (
          <div className="min-w-0 text-right">
            <div
              className={`tabular text-xs leading-[18px] ${
                spread === null ? "text-muted" : "font-semibold text-foreground"
              }`}
              title={spread === null ? ofzNullTitle(issue) : undefined}
            >
              {formatBps(issue.spread_to_ofz_bps)}
            </div>
            {issue.ofz_benchmark_ytm != null || issue.ofz_curve_clamped ? (
              <div className="mt-0.5 flex flex-wrap items-center justify-end gap-x-1 gap-y-0">
                {issue.ofz_benchmark_ytm != null ? (
                  <span
                    className="tabular whitespace-nowrap text-[11px] leading-4 text-muted"
                    title={
                      issue.ofz_curve_clamped
                        ? "Приблизительно: срок вне диапазона теноров кривой ОФЗ (доходность по краю кривой)"
                        : "Доходность на кривой ОФЗ для сопоставимого срока"
                    }
                  >
                    {issue.ofz_curve_clamped ? "≈ " : ""}ОФЗ {formatPercent(issue.ofz_benchmark_ytm)}
                  </span>
                ) : (
                  <OfzClampedBadge clamped={issue.ofz_curve_clamped} compact />
                )}
              </div>
            ) : null}
          </div>
        );
      },
    }),
    columnHelper.accessor("maturity_date", {
      header: "Погашение",
      sortDescFirst: false,
      cell: (info) => {
        const issue = info.row.original;
        const volume = formatMoneyCompact(issue.issue_volume);
        const hasVolume = volume !== "—";
        return (
          <div className="min-w-0 text-right">
            <div
              className="tabular truncate text-xs leading-[18px] text-foreground"
              title={issue.maturity_date ? undefined : "Дата погашения не указана"}
            >
              {formatDate(issue.maturity_date)}
            </div>
            <div className="mt-0.5 flex items-center justify-end gap-1 overflow-hidden">
              {issue.is_matured ? (
                <span title={hasVolume ? `Объём выпуска: ${volume}` : undefined}>
                  <MaturedBadge />
                </span>
              ) : issue.days_to_maturity !== null && issue.days_to_maturity !== undefined ? (
                <span
                  className="tabular whitespace-nowrap text-[11px] leading-4 text-muted"
                  title={
                    hasVolume
                      ? `${new Intl.NumberFormat("ru-RU").format(issue.days_to_maturity)} дн. до погашения · Объём: ${volume}`
                      : `${new Intl.NumberFormat("ru-RU").format(issue.days_to_maturity)} дн. до погашения`
                  }
                >
                  {new Intl.NumberFormat("ru-RU").format(issue.days_to_maturity)} дн.
                  {hasVolume ? ` · ${volume}` : ""}
                </span>
              ) : hasVolume ? (
                <span className="tabular truncate text-[11px] leading-4 text-muted">{volume}</span>
              ) : null}
            </div>
          </div>
        );
      },
    }),
    columnHelper.display({
      id: "documents",
      header: "Док.",
      cell: (info) => {
        const issue = info.row.original;
        return (
          <div className="flex min-w-0 flex-col items-start gap-0.5 overflow-hidden text-xs">
            {issue.has_document ? (
              <a
                href={issueDocumentUrl(issue.id)}
                target="_blank"
                rel="noopener noreferrer"
                className="shrink-0 font-medium leading-[18px] text-accent transition-colors hover:text-foreground hover:underline"
                title="Открыть PDF «Решение о выпуске»"
              >
                PDF
              </a>
            ) : !issue.document_unavailable_reason ? (
              <span
                className="truncate text-[11px] leading-[18px] text-muted"
                title="PDF «Решение о выпуске» не загружен"
              >
                нет PDF
              </span>
            ) : null}
            {issue.document_unavailable_reason ? (
              <div className="max-w-full overflow-hidden leading-4">
                <DocumentUnavailableBadge reason={issue.document_unavailable_reason} />
              </div>
            ) : null}
            {issue.source_url ? (
              <a
                href={issue.source_url}
                target="_blank"
                rel="noopener noreferrer"
                className="truncate whitespace-nowrap text-[11px] leading-4 text-muted underline-offset-2 transition-colors hover:text-accent hover:underline"
                title="Страница выпуска на сайте ОИС"
              >
                ОИС ↗
              </a>
            ) : null}
          </div>
        );
      },
    }),
  ];

  return hideIssuerColumn ? restColumns : [issuerColumn, ...restColumns];
}

export function IssuesTable({
  items,
  emptyMessage = "Под выбранные фильтры выпусков нет.",
  defaultSorting = [{ id: "yield_net_percent", desc: true }],
  sorting,
  onSortingChange,
  manualSorting = false,
  pageSize,
  isFetching = false,
  hideIssuerColumn = false,
  density = "default",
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
  /** Скрыть колонку «Эмитент» (например, внутри карточки конкретного эмитента). */
  hideIssuerColumn?: boolean;
  /** Плотность строк: стандартная (~48px) или компактная (~42px). */
  density?: "default" | "compact";
}) {
  const [localSorting, setLocalSorting] = useState<SortingState>(defaultSorting);
  const [clientPage, setClientPage] = useState(0);
  const isControlled = sorting !== undefined && onSortingChange !== undefined;

  const columns = useMemo(() => buildColumns(hideIssuerColumn), [hideIssuerColumn]);
  const colgroupMap = hideIssuerColumn ? COLGROUP_WITHOUT_ISSUER : COLGROUP_WITH_ISSUER;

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
      <div className="rounded-lg border border-dashed border-line bg-surface px-4 py-10 text-center text-xs text-muted">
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

  const cellPad = density === "compact" ? "px-2 py-1.5" : "px-2 py-1.5 xl:px-2.5 xl:py-2";
  const headerPad = density === "compact" ? "px-2 py-1.5" : "px-2 py-2 xl:px-2.5";

  return (
    <div className="flex flex-col gap-2">
      <div className="panel overflow-x-auto lg:overflow-x-visible">
        <div className="loading-bar-track" aria-hidden="true">
          {isFetching ? <div className="loading-bar-indicator" /> : null}
        </div>
        <table
          className={`w-full table-fixed border-collapse text-sm transition-opacity duration-150 ${
            isFetching ? "opacity-65" : "opacity-100"
          }`}
        >
          <colgroup>
            {table.getAllLeafColumns().map((column) => (
              <col key={column.id} className={colgroupMap[column.id]} />
            ))}
          </colgroup>
          <thead className="sticky-thead">
            {table.getHeaderGroups().map((headerGroup) => (
              <tr key={headerGroup.id}>
                {headerGroup.headers.map((header) => {
                  const colId = header.column.id;
                  const isRight = RIGHT_ALIGNED_COLUMNS.has(colId);
                  const hiddenBelowXl = colId === "placement_date";
                  const canSort = header.column.getCanSort();
                  const sorted = header.column.getIsSorted();
                  return (
                    <th
                      key={header.id}
                      scope="col"
                      aria-sort={
                        sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : "none"
                      }
                      className={`sticky-thead border-b border-line whitespace-nowrap text-[10px] font-semibold tracking-wider text-muted uppercase first:rounded-tl-[7px] last:rounded-tr-[7px] ${headerPad} ${
                        isRight ? "text-right" : "text-left"
                      } ${hiddenBelowXl ? "hidden xl:table-cell" : ""}`}
                    >
                      {canSort ? (
                        <button
                          type="button"
                          onClick={header.column.getToggleSortingHandler()}
                          className={`inline-flex items-center gap-0.5 whitespace-nowrap uppercase transition-colors hover:text-foreground ${
                            sorted ? "text-foreground" : "text-muted"
                          } ${isRight ? "ml-auto justify-end" : ""}`}
                          title="Сортировать по колонке"
                        >
                          <span>{flexRender(header.column.columnDef.header, header.getContext())}</span>
                          {sorted ? (
                            <span aria-hidden="true" className="text-[9px] text-accent">
                              {sorted === "asc" ? "▲" : "▼"}
                            </span>
                          ) : null}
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
                className={`border-b border-line/70 transition-colors duration-100 last:border-b-0 hover:bg-surface-hover ${
                  row.original.is_matured ? "opacity-70" : ""
                }`}
              >
                {row.getVisibleCells().map((cell) => {
                  const colId = cell.column.id;
                  const isRight = RIGHT_ALIGNED_COLUMNS.has(colId);
                  const hiddenBelowXl = colId === "placement_date";
                  return (
                    <td
                      key={cell.id}
                      className={`overflow-hidden align-middle ${cellPad} ${
                        isRight ? "text-right" : "text-left"
                      } ${hiddenBelowXl ? "hidden xl:table-cell" : ""}`}
                    >
                      {flexRender(cell.column.columnDef.cell, cell.getContext())}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {effectivePageSize && allRows.length > effectivePageSize ? (
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
          <span className="tabular">
            Показаны {safePage * effectivePageSize + 1}–
            {Math.min((safePage + 1) * effectivePageSize, allRows.length)} из {allRows.length}
          </span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={() => setClientPage(Math.max(0, safePage - 1))}
              disabled={safePage === 0}
              aria-label="Предыдущая страница"
              className="h-7 rounded border border-line bg-surface px-2 text-xs text-foreground transition-colors enabled:hover:border-accent enabled:hover:text-accent disabled:opacity-35"
            >
              ←
            </button>
            <span className="tabular min-w-[3.5rem] text-center text-xs text-foreground">
              {safePage + 1} / {totalPages}
            </span>
            <button
              type="button"
              onClick={() => setClientPage(Math.min(totalPages - 1, safePage + 1))}
              disabled={safePage >= totalPages - 1}
              aria-label="Следующая страница"
              className="h-7 rounded border border-line bg-surface px-2 text-xs text-foreground transition-colors enabled:hover:border-accent enabled:hover:text-accent disabled:opacity-35"
            >
              →
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
