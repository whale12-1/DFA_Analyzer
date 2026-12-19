"use client";

/**
 * Радар скорых размещений ЦФА (`GET /api/v1/upcoming`).
 *
 * Плотная табличная лента с группировкой по стадиям и сплошными закреплёнными
 * заголовками групп (без `backdrop-blur`). Счётчики стадий объединены в
 * единственный интерактивный `SegmentedControl`.
 */

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useDeferredValue, useMemo, useState } from "react";
import { OisBadge, RatingBadge, RiskBadge } from "@/components/badges";
import { SegmentedControl, type SegmentedOption } from "@/components/ui";
import {
  ApiError,
  fetchUpcoming,
  syncUpcoming,
  UPCOMING_FEED_LIMIT,
  type AnnouncementStage,
  type UpcomingCounts,
  type UpcomingItem,
  type UpcomingQuery,
  type UpcomingResponse,
  type UpcomingSourceKindFilter,
  type UpcomingSourceStatus,
  type UpcomingStageFilter,
  type UpcomingSyncResponse,
} from "@/lib/api";
import {
  ANNOUNCEMENT_COUPON_KIND_LABELS,
  ANNOUNCEMENT_STAGE_LABELS,
  UPCOMING_SOURCE_KIND_LABELS,
  UPCOMING_SOURCE_STATUS_LABELS,
  formatBpsValue,
  formatDate,
  formatDateTime,
  formatMoneyCompact,
  formatPercent,
  isUpcomingSourceAvailable,
  oisShortLabel,
  oisSlugLabel,
  syncSourceLabel,
  upcomingCountdown,
  type UpcomingCountdown,
} from "@/lib/format";

const INITIAL_GROUP_LIMIT = 25;
const GROUP_LOAD_STEP = 20;

const STAGE_GROUPS: { stage: AnnouncementStage; title: string }[] = [
  { stage: "open_book", title: "Идёт сбор заявок" },
  { stage: "scheduled", title: "Скоро старт" },
  { stage: "early_announcement", title: "Ранние анонсы" },
];

const SOURCE_KIND_OPTIONS: readonly SegmentedOption<UpcomingSourceKindFilter>[] = [
  { value: "all", label: "Все", title: "Подтверждённые выпуски ОИС и ранние анонсы" },
  { value: "ois", label: "ОИС", title: "Только подтверждённые выпуски из каталогов ОИС" },
  { value: "telegram", label: "Telegram", title: "Только ранние анонсы из Telegram-каналов" },
  { value: "rss", label: "RSS", title: "Только ранние анонсы из RSS-лент" },
  { value: "web", label: "Веб / Cbonds", title: "Веб-источники: Cbonds и другие публикации" },
];

function syncErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 503) {
      return "сбор анонсов временно отключён настройками сервера. Лента остаётся доступной.";
    }
    if (error.status === 422) {
      return "не удалось распознать один из настроенных источников анонсов.";
    }
    if (error.status >= 500) {
      return `сервис сбора недоступен (HTTP ${error.status}). Попробуйте позже.`;
    }
    return error.message;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return "не удалось связаться с API.";
}

function syncSummary(result: UpcomingSyncResponse): string {
  const failed = result.sources.filter((source) => !source.available);
  const failedNote =
    failed.length > 0
      ? ` · ошибок: ${failed.length} (${failed.map((source) => syncSourceLabel(source.source_name)).join(", ")})`
      : "";
  return `Радар обновлён: анонсов ${result.announcements}, новых ${result.new_saved}, обновлено ${result.updated}, проверено ${result.posts_checked}${failedNote}`;
}

function sourceStatusClass(status: string): string {
  if (isUpcomingSourceAvailable(status)) {
    return "font-medium text-risk-low";
  }
  if (status === "failed") {
    return "font-medium text-risk-high";
  }
  return "text-muted";
}

function SourceStatusPopover({ sources }: { sources: UpcomingSourceStatus[] }) {
  if (sources.length === 0) {
    return (
      <span className="text-[11px] text-muted" title="Источники анонсов не настроены">
        Источники: —
      </span>
    );
  }
  const okCount = sources.filter((source) => isUpcomingSourceAvailable(source.status)).length;
  const failedCount = sources.filter((source) => source.status === "failed").length;
  const toneClass =
    failedCount > 0 ? "text-risk-high" : okCount > 0 ? "text-risk-low" : "text-muted";

  return (
    <details className="relative">
      <summary className="inline-flex cursor-pointer list-none items-center gap-1.5 rounded border border-line bg-surface px-2.5 py-1.5 text-xs text-muted transition-colors hover:border-line-strong hover:text-foreground">
        <span
          aria-hidden="true"
          className={`h-1.5 w-1.5 rounded-full ${
            failedCount > 0 ? "bg-risk-high" : okCount > 0 ? "bg-risk-low" : "bg-muted"
          }`}
        />
        <span>
          Источники:{" "}
          <span className={`tabular font-medium ${toneClass}`}>
            {okCount}/{sources.length}
          </span>{" "}
          ок
        </span>
        <span aria-hidden="true" className="text-[10px]">
          ▾
        </span>
      </summary>

      <div
        aria-label="Статус источников анонсов"
        className="absolute right-0 z-30 mt-1.5 w-80 max-w-[90vw] rounded-md border border-line-strong bg-surface p-2 shadow-popover"
      >
        <ul className="divide-y divide-line text-[11px]">
          {sources.map((source) => (
            <li key={source.source_name} className="flex flex-col gap-0.5 py-1.5 first:pt-0 last:pb-0">
              <div className="flex items-center justify-between gap-2">
                <span className="truncate font-medium text-foreground">
                  {syncSourceLabel(source.source_name)}
                </span>
                <span className={`shrink-0 ${sourceStatusClass(source.status)}`}>
                  {UPCOMING_SOURCE_STATUS_LABELS[source.status] ?? source.status}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-x-2 text-muted">
                <span>{UPCOMING_SOURCE_KIND_LABELS[source.source_kind] ?? source.source_kind}</span>
                <span className="tabular">
                  {source.last_run_at ? formatDateTime(source.last_run_at) : "без прогонов"}
                </span>
                <span className="tabular">анонсов: {source.records_processed}</span>
              </div>
              {source.error_message ? (
                <span className="break-words text-risk-high">{source.error_message}</span>
              ) : null}
            </li>
          ))}
        </ul>
      </div>
    </details>
  );
}

function CountdownCell({ item }: { item: UpcomingItem }) {
  const countdown: UpcomingCountdown | null = upcomingCountdown(item);
  if (countdown) {
    return (
      <span
        title={
          countdown.urgent
            ? "До конца или начала сбора меньше 24 часов"
            : "Остаток времени до события"
        }
        className={`tabular inline-flex whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] ${
          countdown.urgent
            ? "bg-risk-medium-bg font-medium text-risk-medium ring-1 ring-inset ring-risk-medium/35"
            : "bg-surface-muted text-foreground/90 ring-1 ring-inset ring-line"
        }`}
      >
        {countdown.label}
      </span>
    );
  }
  if (item.published_at) {
    return (
      <span className="tabular whitespace-nowrap text-[11px] text-muted" title="Дата публикации анонса">
        {formatDateTime(item.published_at).split(",")[0]}
      </span>
    );
  }
  return (
    <span className="text-[11px] text-muted" title="Сроки сбора пока не объявлены">
      —
    </span>
  );
}

function rowKey(item: UpcomingItem): string {
  return [
    item.stage,
    item.source_kind,
    item.source_name,
    item.external_id ?? item.issue_id ?? item.announcement_id ?? item.title,
  ].join("-");
}

function UpcomingRow({ item }: { item: UpcomingItem }) {
  const issuer = item.issuer;
  const inn = issuer.issuer_inn ?? null;
  const issuerName = issuer.issuer_name ?? null;
  const issuerLabel = issuerName ?? (inn ? `ИНН ${inn}` : null);
  const issuerHref = inn ? `/issuers/${encodeURIComponent(inn)}` : null;
  const oisName = item.ois_name ?? (item.ois_slug ? oisSlugLabel(item.ois_slug) : null);
  const showOis = item.source_kind === "ois" || oisName !== null;

  const rateLabel =
    item.rate_text ??
    (item.expected_rate_pct ? formatPercent(item.expected_rate_pct) : null) ??
    (item.coupon_rate ? formatPercent(item.coupon_rate) : null);
  const couponKind =
    item.coupon_type && item.coupon_type !== "unknown"
      ? (ANNOUNCEMENT_COUPON_KIND_LABELS[item.coupon_type] ?? null)
      : null;
  const volumeLabel = item.volume_rub ? formatMoneyCompact(item.volume_rub) : null;
  const links = item.announcement_links ?? [];
  const hasRatingOrRisk = Boolean(issuer.credit_rating || issuer.risk_level);

  return (
    <tr className="transition-colors hover:bg-surface-hover/50">
      <td className="w-[116px] whitespace-nowrap px-2.5 py-2 align-middle">
        <CountdownCell item={item} />
      </td>

      <td className="max-w-[300px] min-w-[200px] px-2.5 py-2 align-middle">
        <div className="flex min-w-0 flex-col gap-0.5">
          {item.issue_id !== null && item.issue_id !== undefined ? (
            <Link
              href={`/issues/${item.issue_id}`}
              title={item.title}
              className="truncate text-xs font-medium text-foreground hover:text-accent"
            >
              {item.title}
            </Link>
          ) : (
            <span className="truncate text-xs font-medium text-foreground" title={item.title}>
              {item.title}
            </span>
          )}
          <div className="flex min-w-0 items-center gap-1.5 text-[11px] text-muted">
            {issuerLabel ? (
              issuerHref ? (
                <Link
                  href={issuerHref}
                  className="truncate hover:text-accent hover:underline"
                  title={inn ? `${issuerLabel} · ИНН ${inn}` : issuerLabel}
                >
                  {issuerLabel}
                </Link>
              ) : (
                <span className="truncate">{issuerLabel}</span>
              )
            ) : (
              <span title="Эмитент пока не сопоставлен">эмитент не указан</span>
            )}
            {item.external_id ? (
              <span className="hidden shrink-0 font-mono text-[10px] text-muted/80 sm:inline">
                {item.external_id}
              </span>
            ) : null}
            {item.qualified_only === false ? (
              <span
                className="shrink-0 rounded bg-risk-low-bg px-1 text-[10px] text-risk-low"
                title="Доступно неквалифицированным инвесторам"
              >
                НК
              </span>
            ) : item.qualified_only === true ? (
              <span
                className="shrink-0 rounded bg-surface-muted px-1 text-[10px] text-muted"
                title="Только квалифицированным инвесторам"
              >
                КВ
              </span>
            ) : null}
            {issuer.has_cached_audit ? (
              <span
                className="h-1.5 w-1.5 shrink-0 rounded-full bg-accent"
                title="По эмитенту есть сохранённый ИИ-аудит отчётности"
              />
            ) : null}
          </div>
        </div>
      </td>

      <td className="whitespace-nowrap px-2.5 py-2 align-middle text-[11px]">
        {showOis ? (
          <OisBadge name={oisName ?? "ОИС"} />
        ) : (
          <span className="text-muted">
            {UPCOMING_SOURCE_KIND_LABELS[item.source_kind] ?? item.source_kind}
          </span>
        )}
      </td>

      <td className="whitespace-nowrap px-2.5 py-2 align-middle">
        {hasRatingOrRisk ? (
          <div className="flex items-center gap-1">
            {issuer.credit_rating ? <RatingBadge rating={issuer.credit_rating} /> : null}
            {issuer.risk_level ? <RiskBadge level={issuer.risk_level} compact /> : null}
          </div>
        ) : (
          <span className="text-xs text-muted" title="Эмитент не сопоставлен или без оценки риска">
            —
          </span>
        )}
      </td>

      <td className="whitespace-nowrap px-2.5 py-2 text-right align-middle">
        {rateLabel ? (
          <div className="flex flex-col items-end">
            <span className="tabular text-xs font-medium text-foreground">{rateLabel}</span>
            {couponKind ? <span className="text-[10px] text-muted">{couponKind}</span> : null}
          </div>
        ) : (
          <span className="text-xs text-muted" title="Условия ставки ещё не раскрыты до выхода PDF">
            —
          </span>
        )}
      </td>

      <td className="whitespace-nowrap px-2.5 py-2 text-right align-middle">
        {volumeLabel ? (
          <span className="tabular text-xs text-foreground">{volumeLabel}</span>
        ) : (
          <span className="text-xs text-muted" title="Объём выпуска не объявлен">
            —
          </span>
        )}
      </td>

      <td className="hidden whitespace-nowrap px-2.5 py-2 text-right align-middle lg:table-cell">
        {item.maturity_date ? (
          <div className="flex flex-col items-end">
            <span className="tabular text-xs text-foreground">
              {formatDate(item.maturity_date)}
            </span>
            {item.term_days ? (
              <span className="tabular text-[10px] text-muted">{item.term_days} дн</span>
            ) : null}
          </div>
        ) : item.term_days ? (
          <span className="tabular text-xs text-muted">{item.term_days} дн</span>
        ) : (
          <span className="text-xs text-muted" title="Дата погашения не указана">
            —
          </span>
        )}
      </td>

      <td className="hidden whitespace-nowrap px-2.5 py-2 text-right align-middle xl:table-cell">
        {issuer.moex_bond_gspread_bps !== null && issuer.moex_bond_gspread_bps !== undefined ? (
          <span
            className="tabular text-xs text-foreground"
            title="Медианный G-spread облигаций эмитента к ОФЗ (MOEX)"
          >
            {formatBpsValue(issuer.moex_bond_gspread_bps)}
          </span>
        ) : (
          <span className="text-xs text-muted" title="Нет торгуемых облигаций эмитента на Мосбирже">
            —
          </span>
        )}
      </td>

      <td className="whitespace-nowrap px-2.5 py-2 text-right align-middle text-[11px]">
        <div className="flex items-center justify-end gap-2">
          {item.source_url ? (
            <a
              href={item.source_url}
              target="_blank"
              rel="noreferrer"
              title={item.source_url}
              className="text-accent hover:underline"
            >
              {item.source_kind === "ois" ? "ОИС ↗" : "Источник ↗"}
            </a>
          ) : null}
          {links.length > 0 && links[0].source_url ? (
            <a
              href={links[0].source_url}
              target="_blank"
              rel="noreferrer"
              title={links
                .map(
                  (link) =>
                    `${link.source_name} · ${ANNOUNCEMENT_STAGE_LABELS[link.stage] ?? link.stage}`,
                )
                .join("\n")}
              className="text-muted hover:text-accent hover:underline"
            >
              Анонс{links.length > 1 ? ` (${links.length})` : ""}
            </a>
          ) : null}
          {!item.source_url && !(links.length > 0 && links[0].source_url) && issuerHref ? (
            <Link
              href={issuerHref}
              title="Открыть карточку эмитента"
              className="text-muted hover:text-accent hover:underline"
            >
              Эмитент →
            </Link>
          ) : null}
          {!item.source_url && !(links.length > 0 && links[0].source_url) && !issuerHref ? (
            <span className="text-muted" title="Внешние ссылки отсутствуют">
              —
            </span>
          ) : null}
        </div>
      </td>
    </tr>
  );
}

function UpcomingGroupTable({
  stage,
  title,
  items,
}: {
  stage: string;
  title: string;
  items: UpcomingItem[];
}) {
  const [visibleLimit, setVisibleLimit] = useState(INITIAL_GROUP_LIMIT);

  if (items.length === 0) {
    return null;
  }

  const visibleItems = items.slice(0, visibleLimit);
  const remaining = items.length - visibleItems.length;

  return (
    <section aria-label={title} data-stage-group={stage} className="panel">
      <div className="sticky top-12 z-10 flex items-center justify-between border-b border-line bg-surface-muted px-3 py-1.5">
        <h2 className="text-[11px] font-semibold uppercase tracking-wider text-foreground">
          {title}
        </h2>
        <span className="tabular text-[11px] text-muted">{items.length}</span>
      </div>

      <div className="overflow-x-auto">
        <table className="w-full min-w-[760px] text-xs">
          <thead>
            <tr className="border-b border-line bg-surface-muted/35 text-left text-[11px] uppercase tracking-wide text-muted">
              <th className="px-2.5 py-1.5 font-medium">Срок</th>
              <th className="px-2.5 py-1.5 font-medium">Выпуск / Эмитент</th>
              <th className="px-2.5 py-1.5 font-medium">Площадка</th>
              <th className="px-2.5 py-1.5 font-medium">Рейтинг / Риск</th>
              <th className="px-2.5 py-1.5 text-right font-medium">Ставка</th>
              <th className="px-2.5 py-1.5 text-right font-medium">Объём</th>
              <th className="hidden px-2.5 py-1.5 text-right font-medium lg:table-cell">
                Погашение
              </th>
              <th className="hidden px-2.5 py-1.5 text-right font-medium xl:table-cell">
                G-spread
              </th>
              <th className="px-2.5 py-1.5 text-right font-medium">Ссылки</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-line">
            {visibleItems.map((item) => (
              <UpcomingRow key={rowKey(item)} item={item} />
            ))}
          </tbody>
        </table>
      </div>

      {remaining > 0 ? (
        <div className="flex items-center justify-between border-t border-line bg-surface-muted/25 px-3 py-2 text-xs">
          <span className="tabular text-[11px] text-muted">
            Показано {visibleItems.length} из {items.length}
          </span>
          <button
            type="button"
            onClick={() => setVisibleLimit((prev) => prev + GROUP_LOAD_STEP)}
            className="rounded border border-line bg-surface px-2.5 py-1 text-xs font-medium text-foreground transition-colors hover:border-accent hover:text-accent"
          >
            Показать ещё {Math.min(GROUP_LOAD_STEP, remaining)}
          </button>
        </div>
      ) : null}
    </section>
  );
}

function buildStageOptions(counts: UpcomingCounts | null): SegmentedOption<UpcomingStageFilter>[] {
  return [
    {
      value: "all",
      label: "Все",
      count: counts?.total,
      title: "Все стадии: сбор, объявленные старты и ранние анонсы",
    },
    {
      value: "open_book",
      label: "Идёт сбор",
      count: counts?.open_book,
      title: "Сбор заявок уже идёт",
    },
    {
      value: "scheduled",
      label: "Скоро старт",
      count: counts?.scheduled,
      title: "Дата начала сбора объявлена и ещё впереди",
    },
    {
      value: "early_announcement",
      label: "Ранние анонсы",
      count: counts?.early_announcement,
      title: "Ранние анонсы без подтверждённых сроков",
    },
  ];
}

export function UpcomingRadar({ initialData }: { initialData: UpcomingResponse }) {
  const queryClient = useQueryClient();
  const [stage, setStage] = useState<UpcomingStageFilter>("all");
  const [sourceKind, setSourceKind] = useState<UpcomingSourceKindFilter>("all");
  const [ois, setOis] = useState("");
  const [onlyNonQual, setOnlyNonQual] = useState(false);
  const [search, setSearch] = useState("");
  const deferredSearch = useDeferredValue(search);

  const query = useMemo<UpcomingQuery>(
    () => ({
      stage,
      sourceKind,
      ois: ois || undefined,
      onlyNonQual: onlyNonQual ? true : undefined,
      search: deferredSearch.trim() || undefined,
      limit: UPCOMING_FEED_LIMIT,
      offset: 0,
    }),
    [stage, sourceKind, ois, onlyNonQual, deferredSearch],
  );

  const isDefaultQuery =
    stage === "all" && sourceKind === "all" && !ois && !onlyNonQual && !query.search;

  const { data, isFetching, isError, error, refetch } = useQuery({
    queryKey: ["upcoming", query],
    queryFn: () => fetchUpcoming(query),
    initialData: isDefaultQuery ? initialData : undefined,
    placeholderData: keepPreviousData,
  });

  const syncMutation = useMutation({
    mutationFn: () => syncUpcoming(),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["upcoming"] }),
  });

  const items = useMemo(() => data?.items ?? [], [data]);
  const counts = data?.counts ?? null;
  const sourcesStatus = data?.sources_status ?? [];
  const hasFilters =
    stage !== "all" || sourceKind !== "all" || Boolean(ois) || onlyNonQual || Boolean(search);

  const stageOptions = useMemo(() => buildStageOptions(counts), [counts]);

  const groups = useMemo(() => {
    const result: { stage: string; title: string; items: UpcomingItem[] }[] = STAGE_GROUPS.map(
      (group) => ({
        stage: group.stage,
        title: group.title,
        items: items.filter((item) => item.stage === group.stage),
      }),
    );
    const known = new Set<string>(STAGE_GROUPS.map((group) => group.stage));
    const other = items.filter((item) => !known.has(item.stage));
    if (other.length > 0) {
      result.push({ stage: "other", title: "Прочие статусы", items: other });
    }
    return result;
  }, [items]);

  const oisOptions = useMemo(() => {
    const seen = new Map<string, string>();
    for (const item of [...initialData.items, ...items]) {
      const value = item.ois_slug ?? item.ois_name ?? null;
      if (value && !seen.has(value)) {
        seen.set(value, item.ois_name ?? (item.ois_slug ? oisSlugLabel(item.ois_slug) : value));
      }
    }
    return [...seen.entries()]
      .map(([value, name]) => ({ value, name }))
      .sort((left, right) =>
        oisShortLabel(left.name).localeCompare(oisShortLabel(right.name), "ru"),
      );
  }, [initialData.items, items]);

  const resetFilters = () => {
    setStage("all");
    setSourceKind("all");
    setOis("");
    setOnlyNonQual(false);
    setSearch("");
  };

  const syncPending = syncMutation.isPending;

  return (
    <section className="flex min-w-0 flex-col gap-4 overflow-x-hidden">
      <div className="flex flex-col gap-0.5">
        <h1 className="text-xl font-semibold tracking-tight text-foreground">Скорые размещения</h1>
        <p className="text-xs text-muted">
          Открытые книги, объявленные старты и ранние анонсы ЦФА из ОИС, Telegram, RSS и веб /
          Cbonds — с рейтингом, риском и G-spread эмитента.
        </p>
      </div>

      <div className="panel flex flex-col gap-2.5 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <SegmentedControl
            options={stageOptions}
            value={stage}
            onChange={setStage}
            ariaLabel="Стадия размещения"
          />

          <div className="flex flex-wrap items-center gap-2">
            {isFetching ? (
              <span className="text-[11px] text-muted" aria-hidden="true">
                обновляю…
              </span>
            ) : null}
            <SourceStatusPopover sources={sourcesStatus} />
            <button
              type="button"
              onClick={() => syncMutation.mutate()}
              disabled={syncPending}
              aria-busy={syncPending}
              title="Пересобрать анонсы из Telegram, RSS и веб-источников"
              className="inline-flex items-center gap-1.5 rounded border border-line bg-surface px-2.5 py-1.5 text-xs font-medium text-foreground transition-colors hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-50"
            >
              {syncPending ? (
                <span
                  aria-hidden="true"
                  className="h-3 w-3 animate-spin rounded-full border-2 border-line border-t-accent"
                />
              ) : null}
              {syncPending ? "Обновляю…" : "Обновить радар"}
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2.5 border-t border-line pt-2.5">
          <SegmentedControl
            options={SOURCE_KIND_OPTIONS}
            value={sourceKind}
            onChange={setSourceKind}
            ariaLabel="Источник анонсов"
            size="xs"
          />

          <select
            aria-label="Площадка ОИС"
            value={ois}
            onChange={(event) => setOis(event.target.value)}
            className="h-8 w-36 rounded border border-line bg-background px-2 text-xs text-foreground outline-none focus:border-accent"
          >
            <option value="">Все площадки</option>
            {oisOptions.map((option) => (
              <option key={option.value} value={option.value} title={option.name}>
                {oisShortLabel(option.name)}
              </option>
            ))}
          </select>

          <input
            type="search"
            aria-label="Поиск по радару"
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Эмитент, название или ИНН"
            className="h-8 w-56 rounded border border-line bg-background px-2.5 text-xs text-foreground outline-none focus:border-accent"
          />

          <label className="flex h-8 cursor-pointer items-center gap-1.5 text-xs text-muted hover:text-foreground">
            <input
              type="checkbox"
              checked={onlyNonQual}
              onChange={(event) => setOnlyNonQual(event.target.checked)}
              className="h-3.5 w-3.5 rounded border-line accent-[var(--accent)]"
            />
            Неквалам
          </label>

          {hasFilters ? (
            <button
              type="button"
              onClick={resetFilters}
              className="ml-auto h-8 rounded border border-line px-2.5 text-xs text-muted transition-colors hover:border-accent hover:text-accent"
            >
              Сбросить
            </button>
          ) : null}
        </div>

        {syncMutation.isSuccess ? (
          <p
            role="status"
            className="border-t border-line border-l-2 border-l-risk-low bg-risk-low-bg/30 px-3 py-1.5 text-xs text-risk-low"
          >
            {syncSummary(syncMutation.data)}
          </p>
        ) : null}

        {syncMutation.isError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-t border-line border-l-2 border-l-risk-high bg-risk-high-bg/40 px-3 py-1.5 text-xs text-risk-high"
          >
            <span>Радар не обновлён: {syncErrorMessage(syncMutation.error)}</span>
            <button
              type="button"
              onClick={() => syncMutation.mutate()}
              disabled={syncPending}
              className="rounded border border-risk-high/40 bg-surface px-2 py-0.5 text-[11px] font-medium text-risk-high transition-colors hover:border-risk-high disabled:cursor-not-allowed disabled:opacity-50"
            >
              Повторить
            </button>
          </div>
        ) : null}
      </div>

      {isError ? (
        <div
          role="alert"
          className="panel flex flex-wrap items-center justify-between gap-2 border-l-2 border-l-risk-high bg-risk-high-bg/40 px-3.5 py-2.5 text-xs text-risk-high"
        >
          <span>
            Не удалось загрузить ленту радара:{" "}
            {error instanceof Error ? error.message : "неизвестная ошибка"}
          </span>
          <button
            type="button"
            onClick={() => void refetch()}
            className="rounded border border-risk-high/40 bg-surface px-2 py-1 text-xs font-medium text-risk-high"
          >
            Повторить
          </button>
        </div>
      ) : null}

      {items.length === 0 && !isError ? (
        <div className="panel px-4 py-8 text-center text-xs text-muted">
          {isFetching
            ? "Загружаем ленту радара…"
            : hasFilters
              ? "По выбранным фильтрам скорых размещений нет."
              : "Сейчас нет открытых книг, объявленных стартов или ранних анонсов."}
        </div>
      ) : (
        <div className="flex flex-col gap-4">
          {groups.map((group) => (
            <UpcomingGroupTable
              key={group.stage}
              stage={group.stage}
              title={group.title}
              items={group.items}
            />
          ))}
        </div>
      )}

      {data ? (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line pt-2 text-[11px] text-muted">
          <span>
            Лента обновлена <span className="tabular">{formatDateTime(data.generated_at)}</span>{" "}
            (МСК) · загружено <span className="tabular">{items.length}</span> из{" "}
            <span className="tabular">{data.counts.total}</span>
          </span>
          <span>Параметры выпусков без опубликованного PDF не досчитываются.</span>
        </div>
      ) : null}
    </section>
  );
}
