"use client";

/**
 * Радар скорых размещений ЦФА (этап 6.2, `GET /api/v1/upcoming`).
 *
 * Это тонкий presentation-слой: лента, счётчики стадий и статусы источников
 * приходят из API готовыми. UI только группирует карточки по срочности,
 * показывает обратный отсчёт (`days_left`/`hours_left` считает backend) и
 * вызывает `POST /api/v1/upcoming/sync` по кнопке «Обновить радар».
 *
 * Финансовые величины (ставка, объём, G-spread) не пересчитываются: если
 * параметров выпуска ещё нет до разбора PDF, показывается честная подпись
 * «Условия до выхода PDF», а не выдуманные нули.
 */

import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useDeferredValue, useMemo, useState } from "react";
import { OisBadge, RatingBadge, RiskBadge } from "@/components/badges";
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
  upcomingCountdown,
  type UpcomingCountdown,
} from "@/lib/format";

/** Порядок групп в ленте при `stage=all`: от самой срочной к ранним анонсам. */
const STAGE_GROUPS: { stage: AnnouncementStage; title: string }[] = [
  { stage: "open_book", title: "Идёт сбор заявок" },
  { stage: "scheduled", title: "Скоро старт" },
  { stage: "early_announcement", title: "Ранние анонсы" },
];

const STAGE_OPTIONS: { value: UpcomingStageFilter; label: string; hint: string }[] = [
  { value: "all", label: "Все", hint: "Все стадии: сбор, объявленные старты и ранние анонсы" },
  { value: "open_book", label: "Идёт сбор", hint: "Сбор заявок уже идёт" },
  { value: "scheduled", label: "Скоро старт", hint: "Дата начала сбора объявлена и ещё впереди" },
  { value: "early_announcement", label: "Ранние анонсы", hint: "Ранние анонсы без подтверждённых сроков" },
];

const SOURCE_KIND_OPTIONS: { value: UpcomingSourceKindFilter; label: string; hint: string }[] = [
  { value: "all", label: "Все", hint: "Подтверждённые выпуски ОИС и ранние анонсы" },
  { value: "ois", label: "ОИС", hint: "Только подтверждённые выпуски из каталогов ОИС" },
  { value: "telegram", label: "Telegram", hint: "Только ранние анонсы из Telegram-каналов" },
  { value: "rss", label: "RSS", hint: "Только ранние анонсы из RSS-лент" },
  {
    value: "web",
    label: "Веб / Cbonds",
    hint: "Только ранние анонсы из веб-источников: Cbonds и другие сайты",
  },
];

const STAGE_COUNTERS: { stage: UpcomingStageFilter; label: string; key: keyof UpcomingCounts }[] = [
  { stage: "open_book", label: "Идёт сбор", key: "open_book" },
  { stage: "scheduled", label: "Скоро старт", key: "scheduled" },
  { stage: "early_announcement", label: "Ранние анонсы", key: "early_announcement" },
];

const SMALL_BADGE =
  "inline-flex items-center whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] ring-1 ring-inset";

/** Понятный текст ошибки обновления: 503 — радар отключён настройками backend. */
function syncErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 503) {
      return "сбор анонсов отключён настройками радара на backend (UPCOMING_RADAR_ENABLED). Лента остаётся доступной.";
    }
    if (error.status === 422) {
      return "неизвестный источник анонсов — проверьте UPCOMING_TG_CHANNELS и UPCOMING_RSS_FEEDS на backend.";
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

/** Итог ручного обновления радара одной строкой. */
function syncSummary(result: UpcomingSyncResponse): string {
  const failed = result.sources.filter((source) => !source.available);
  const failedNote =
    failed.length > 0
      ? ` · источников с ошибкой: ${failed.length} (${failed.map((source) => source.source_name).join(", ")})`
      : "";
  return `Радар обновлён: анонсов ${result.announcements}, новых ${result.new_saved}, обновлено ${result.updated}, проверено публикаций ${result.posts_checked}${failedNote}`;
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

/** Полоса счётчиков по стадиям: клик по счётчику включает фильтр стадии. */
function StageCounters({
  counts,
  stage,
  onSelect,
}: {
  counts: UpcomingCounts;
  stage: UpcomingStageFilter;
  onSelect: (stage: UpcomingStageFilter) => void;
}) {
  return (
    <div role="group" aria-label="Счётчики по стадиям" className="flex flex-wrap items-center gap-2">
      {STAGE_COUNTERS.map((counter) => {
        const active = stage === counter.stage;
        return (
          <button
            key={counter.stage}
            type="button"
            aria-pressed={active}
            onClick={() => onSelect(counter.stage)}
            title={`Показать стадию «${counter.label}»`}
            className={`flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs transition-colors ${
              active
                ? "border-accent bg-surface-muted font-semibold text-accent"
                : "border-line bg-surface text-foreground hover:border-accent"
            }`}
          >
            <span className={active ? "text-accent" : "text-muted"}>{counter.label}</span>
            <span className="tabular text-sm font-semibold">{counts[counter.key]}</span>
          </button>
        );
      })}
      <span className="flex items-center gap-1.5 rounded-md border border-dashed border-line px-2.5 py-1.5 text-xs text-muted">
        Всего <span className="tabular text-sm font-semibold text-foreground">{counts.total}</span>
      </span>
    </div>
  );
}

/** Компактный индикатор источников анонсов с раскрываемым списком статусов. */
function SourceStatusList({ sources }: { sources: UpcomingSourceStatus[] }) {
  const [open, setOpen] = useState(false);
  if (sources.length === 0) {
    return <span className="text-xs text-muted">Источники анонсов ещё не настроены на backend.</span>;
  }
  const ok = sources.filter((source) => isUpcomingSourceAvailable(source.status));
  const failed = sources.filter((source) => source.status === "failed");
  const missing = sources.filter((source) => source.status === "missing");
  const summaryColor =
    failed.length > 0 ? "text-risk-high" : ok.length > 0 ? "text-risk-low" : "text-muted";

  return (
    <div className="flex flex-col gap-1.5 text-xs">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <button
          type="button"
          onClick={() => setOpen((value) => !value)}
          aria-expanded={open}
          className="flex items-center gap-1 text-left"
        >
          <span className={`font-medium ${summaryColor}`}>
            Источники анонсов: <span className="tabular">{ok.length}</span> из{" "}
            <span className="tabular">{sources.length}</span> доступны
          </span>
          <span aria-hidden="true" className="text-muted">
            {open ? "▲" : "▾"}
          </span>
        </button>
        {failed.length > 0 ? (
          <span className="text-risk-high">
            Не отвечают: {failed.map((source) => source.source_name).join(", ")}
          </span>
        ) : null}
        {failed.length === 0 && missing.length > 0 ? (
          <span className="text-muted">
            ещё не собирались: {missing.map((source) => source.source_name).join(", ")}
          </span>
        ) : null}
      </div>
      {open ? (
        <ul
          aria-label="Статус источников анонсов"
          className="flex flex-col gap-1 rounded-md border border-line bg-surface-muted/50 px-2.5 py-2"
        >
          {sources.map((source) => (
            <li key={source.source_name} className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
              <span className="font-medium text-foreground">{source.source_name}</span>
              <span className="text-muted">
                {UPCOMING_SOURCE_KIND_LABELS[source.source_kind] ?? source.source_kind}
              </span>
              <span className={sourceStatusClass(source.status)}>
                {UPCOMING_SOURCE_STATUS_LABELS[source.status] ?? source.status}
              </span>
              <span className="tabular text-muted">
                {source.last_run_at
                  ? `прогон ${formatDateTime(source.last_run_at)}`
                  : "прогонов не было"}
              </span>
              <span className="tabular text-muted">анонсов: {source.records_processed}</span>
              {source.error_message ? (
                <span className="break-words text-risk-high">{source.error_message}</span>
              ) : null}
            </li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

/** Обратный отсчёт; меньше суток — заметный акцентный бейдж срочности. */
function CountdownBadge({ countdown }: { countdown: UpcomingCountdown }) {
  return (
    <span
      title={
        countdown.urgent
          ? "До конца или начала сбора меньше 24 часов"
          : "Остаток времени по данным backend"
      }
      className={`tabular ${SMALL_BADGE} ${
        countdown.urgent
          ? "bg-risk-medium-bg font-semibold text-risk-medium ring-risk-medium/40"
          : "bg-surface-muted text-foreground ring-line"
      }`}
    >
      {countdown.label}
    </span>
  );
}

/** Доступность выпуска: `qualified_only` из API, «не указано» — без бейджа. */
function QualBadge({ qualifiedOnly }: { qualifiedOnly: boolean | null | undefined }) {
  if (qualifiedOnly === null || qualifiedOnly === undefined) {
    return null;
  }
  return qualifiedOnly ? (
    <span
      title="Выпуск доступен только квалифицированным инвесторам"
      className={`${SMALL_BADGE} bg-surface-muted text-foreground ring-line`}
    >
      Только квал
    </span>
  ) : (
    <span
      title="Выпуск доступен неквалифицированным инвесторам"
      className={`${SMALL_BADGE} bg-risk-low-bg text-risk-low ring-risk-low/30`}
    >
      Неквалам
    </span>
  );
}

/** Метка сохранённого ИИ-аудита отчётности эмитента (`issuer_audits`). */
function AuditBadge() {
  return (
    <span
      title="По эмитенту сохранён ИИ-аудит отчётности — откройте карточку эмитента"
      className={`${SMALL_BADGE} bg-surface-muted text-accent ring-accent/30`}
    >
      Есть аудит
    </span>
  );
}

/** Карточка ленты: обратный отсчёт, риск-контекст эмитента, параметры и источники. */
function UpcomingCard({ item }: { item: UpcomingItem }) {
  const issuer = item.issuer;
  const inn = issuer.issuer_inn ?? null;
  const issuerName = issuer.issuer_name ?? null;
  const issuerLabel = issuerName ?? (inn ? `ИНН ${inn}` : null);
  const oisName = item.ois_name ?? (item.ois_slug ? oisSlugLabel(item.ois_slug) : null);
  const countdown = upcomingCountdown(item);
  const rateLabel =
    item.rate_text ??
    (item.expected_rate_pct ? formatPercent(item.expected_rate_pct) : null) ??
    (item.coupon_rate ? formatPercent(item.coupon_rate) : null);
  const volumeLabel = item.volume_rub ? formatMoneyCompact(item.volume_rub) : null;
  const hasPriceParams = Boolean(rateLabel || volumeLabel);
  const couponKind =
    item.coupon_type && item.coupon_type !== "unknown"
      ? (ANNOUNCEMENT_COUPON_KIND_LABELS[item.coupon_type] ?? item.coupon_type)
      : null;
  const links = item.announcement_links ?? [];
  const showOis = item.source_kind === "ois" || oisName !== null;
  const issuerHref = inn ? `/issuers/${encodeURIComponent(inn)}` : null;

  return (
    <article className="flex min-w-0 flex-col gap-2 rounded-xl border border-line bg-surface p-3.5 transition-colors hover:border-accent/40 hover:bg-surface-muted/30">
      <div className="flex flex-wrap items-center gap-1.5">
        {countdown ? <CountdownBadge countdown={countdown} /> : null}
        {showOis ? (
          <OisBadge name={oisName ?? "ОИС"} />
        ) : (
          <span className={`${SMALL_BADGE} bg-surface-muted font-medium text-foreground ring-line`}>
            {UPCOMING_SOURCE_KIND_LABELS[item.source_kind] ?? item.source_kind}
          </span>
        )}
        {couponKind ? (
          <span className={`${SMALL_BADGE} bg-surface-muted text-muted ring-line`}>{couponKind}</span>
        ) : null}
        <QualBadge qualifiedOnly={item.qualified_only} />
        {!countdown && item.published_at ? (
          <span className="tabular text-[11px] text-muted">
            анонс от {formatDateTime(item.published_at)}
          </span>
        ) : null}
      </div>

      <div className="flex min-w-0 flex-col gap-1">
        {item.issue_id !== null && item.issue_id !== undefined ? (
          <Link
            href={`/issues/${item.issue_id}`}
            title="Открыть карточку выпуска"
            className="text-sm font-semibold break-words text-foreground hover:text-accent"
          >
            {item.title}
          </Link>
        ) : (
          <h3 className="text-sm font-semibold break-words text-foreground">{item.title}</h3>
        )}
        {issuerLabel ? (
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
            {issuerHref ? (
              <Link
                href={issuerHref}
                title="Карточка эмитента: финансы, рейтинги, аудит отчётности"
                className="text-xs font-medium text-accent hover:underline"
              >
                {issuerLabel}
              </Link>
            ) : (
              <span className="text-xs text-muted">{issuerLabel}</span>
            )}
            {inn && issuerName ? (
              <span className="tabular text-[11px] text-muted">ИНН {inn}</span>
            ) : null}
          </div>
        ) : null}
        <div className="flex flex-wrap items-center gap-1.5">
          <RatingBadge rating={issuer.credit_rating} />
          {issuer.risk_level ? <RiskBadge level={issuer.risk_level} /> : null}
          {issuer.risk_score !== null && issuer.risk_score !== undefined ? (
            <span
              className="tabular text-[11px] text-muted"
              title="Суммарный вес причин риска эмитента"
            >
              балл {issuer.risk_score}
            </span>
          ) : null}
          {issuer.moex_bond_gspread_bps !== null &&
          issuer.moex_bond_gspread_bps !== undefined ? (
            <span
              className="tabular text-[11px] text-foreground"
              title="Медианный G-spread облигаций эмитента к ОФЗ (MOEX), б.п."
            >
              G-spread {formatBpsValue(issuer.moex_bond_gspread_bps)}
            </span>
          ) : null}
          {issuer.has_cached_audit ? <AuditBadge /> : null}
        </div>
      </div>

      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-xs">
        {hasPriceParams ? (
          <>
            <span className="text-muted">
              Ставка{" "}
              <span className="tabular font-medium text-foreground">{rateLabel ?? "—"}</span>
            </span>
            <span className="text-muted">
              Объём{" "}
              <span className="tabular font-medium text-foreground">{volumeLabel ?? "—"}</span>
            </span>
          </>
        ) : (
          <span className="text-muted">Условия до выхода PDF</span>
        )}
        {item.maturity_date ? (
          <span className="text-muted">
            Погашение{" "}
            <span className="tabular font-medium text-foreground">
              {formatDate(item.maturity_date)}
            </span>
          </span>
        ) : null}
        {item.term_days ? (
          <span className="text-muted">
            Срок <span className="tabular font-medium text-foreground">{item.term_days} дн</span>
          </span>
        ) : null}
      </div>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-line pt-2 text-[11px] text-muted">
        {item.source_url ? (
          <a
            href={item.source_url}
            target="_blank"
            rel="noreferrer"
            title={item.source_url}
            className="max-w-full truncate text-accent hover:underline"
          >
            {item.source_kind === "ois"
              ? `Каталог ${oisShortLabel(oisName)}`
              : `Источник ${item.source_name}`}{" "}
            ↗
          </a>
        ) : (
          <span>{item.source_name}</span>
        )}
        {links.length > 0 ? (
          <span className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
            <span>Ранние анонсы:</span>
            {links.map((link, index) =>
              link.source_url ? (
                <a
                  key={`${link.source_name}-${index}`}
                  href={link.source_url}
                  target="_blank"
                  rel="noreferrer"
                  title={`${link.source_name} · ${
                    ANNOUNCEMENT_STAGE_LABELS[link.stage] ?? link.stage
                  }${link.published_at ? ` · ${formatDateTime(link.published_at)}` : ""}`}
                  className="text-accent hover:underline"
                >
                  {link.source_name}
                </a>
              ) : (
                <span key={`${link.source_name}-${index}`}>{link.source_name}</span>
              ),
            )}
          </span>
        ) : null}
        {issuerHref ? (
          <Link
            href={issuerHref}
            title="Карточка эмитента: финансы, рейтинги, аудит отчётности"
            className="ml-auto font-medium text-accent hover:underline"
          >
            Досье эмитента →
          </Link>
        ) : null}
      </div>
    </article>
  );
}

/** Ключ карточки ленты: выпуск ОИС и ранний анонс не пересекаются по `external_id`. */
function cardKey(item: UpcomingItem): string {
  return [
    item.stage,
    item.source_kind,
    item.source_name,
    item.external_id ?? item.issue_id ?? item.announcement_id ?? item.title,
  ].join("-");
}

/** Группа ленты по срочности: заголовок стадии + сетка карточек. */
function UpcomingGroup({ title, items }: { title: string; items: UpcomingItem[] }) {
  if (items.length === 0) {
    return null;
  }
  return (
    <section aria-label={title} className="flex flex-col gap-2">
      <div className="flex items-baseline gap-2">
        <h2 className="text-[11px] font-semibold tracking-wider text-muted uppercase">{title}</h2>
        <span className="tabular text-xs text-muted">{items.length}</span>
      </div>
      <div className="grid gap-3 lg:grid-cols-2">
        {items.map((item) => (
          <UpcomingCard key={cardKey(item)} item={item} />
        ))}
      </div>
    </section>
  );
}

/**
 * Клиентский радар скорых размещений: счётчики стадий, фильтры, лента по
 * группам срочности и кнопка ручного обновления (`POST /api/v1/upcoming/sync`).
 *
 * Первичная выдача приходит из SSR (`initialData`), дальше фильтры работают
 * через TanStack Query — как в скринере.
 */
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

  // Ручной рефреш радара: после успеха перечитываем и ленту, и бейдж в шапке.
  const syncMutation = useMutation({
    mutationFn: () => syncUpcoming(),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["upcoming"] }),
  });

  const items = useMemo(() => data?.items ?? [], [data]);
  const counts = data?.counts ?? null;
  const sourcesStatus = data?.sources_status ?? [];
  const hasFilters =
    stage !== "all" || sourceKind !== "all" || Boolean(ois) || onlyNonQual || Boolean(search);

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
    <section className="flex min-w-0 flex-col gap-5 overflow-x-hidden">
      <div className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold tracking-tight text-foreground">
          Скорые размещения
        </h1>
        <p className="max-w-3xl text-sm text-muted">
          Радар будущих выпусков ЦФА: открытые книги заявок, объявленные старты и ранние анонсы
          из Telegram и RSS. Подтверждённые выпуски ОИС приходят с условиями и риск-контекстом
          эмитента (рейтинг, риск-скор, G-spread облигаций Мосбиржи), ранние анонсы — с честной
          пометкой, что параметры ещё не подтверждены. Все расчёты выполняются на backend в
          Decimal.
        </p>
      </div>

      {/* Счётчики стадий, статус источников и ручное обновление радара */}
      <div className="flex flex-col gap-3 rounded-xl border border-line bg-surface p-4 shadow-panel">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {counts ? (
            <StageCounters
              counts={counts}
              stage={stage}
              onSelect={(value) => setStage(value === stage ? "all" : value)}
            />
          ) : (
            <span className="text-xs text-muted">Счётчики стадий недоступны.</span>
          )}
          <div className="flex items-center gap-3 text-xs text-muted">
            {isFetching ? <span aria-hidden="true">обновляю…</span> : null}
            <button
              type="button"
              onClick={() => syncMutation.mutate()}
              disabled={syncPending}
              aria-busy={syncPending}
              title="Пересобрать анонсы из Telegram-каналов и RSS-лент (без LLM, секунды)"
              className="flex h-9 items-center gap-2 rounded-md border border-accent bg-accent px-3 text-sm font-semibold text-white transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {syncPending ? (
                <span
                  aria-hidden="true"
                  className="h-3 w-3 animate-spin rounded-full border-2 border-white/40 border-t-white"
                />
              ) : null}
              {syncPending ? "Обновляю…" : "Обновить радар"}
            </button>
          </div>
        </div>

        <SourceStatusList sources={sourcesStatus} />

        {syncMutation.isSuccess ? (
          <p
            role="status"
            className="rounded-md border border-risk-low/30 bg-risk-low-bg px-3 py-2 text-xs text-risk-low"
          >
            {syncSummary(syncMutation.data)}
          </p>
        ) : null}

        {syncMutation.isError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-risk-high/40 bg-risk-high-bg px-3 py-2 text-xs text-risk-high"
          >
            <span>Радар не обновлён: {syncErrorMessage(syncMutation.error)}</span>
            <button
              type="button"
              onClick={() => syncMutation.mutate()}
              disabled={syncPending}
              className="rounded border border-risk-high/40 bg-surface px-2 py-1 font-medium text-risk-high transition-colors hover:border-risk-high disabled:cursor-not-allowed disabled:opacity-50"
            >
              Повторить
            </button>
          </div>
        ) : null}
      </div>

      <div className="flex flex-wrap items-end gap-3 rounded-xl border border-line bg-surface p-4 shadow-panel">
        <div className="flex flex-col gap-1 text-xs text-muted">
          Стадия
          <div
            role="group"
            aria-label="Стадия размещения"
            className="flex h-9 items-center gap-0.5 rounded-md border border-line p-0.5"
          >
            {STAGE_OPTIONS.map((option) => {
              const active = stage === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  onClick={() => setStage(option.value)}
                  aria-pressed={active}
                  title={option.hint}
                  className={`h-8 whitespace-nowrap rounded px-2 text-xs transition-colors ${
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

        <div className="flex flex-col gap-1 text-xs text-muted">
          Источник
          <div
            role="group"
            aria-label="Источник анонсов"
            className="flex h-9 items-center gap-0.5 rounded-md border border-line p-0.5"
          >
            {SOURCE_KIND_OPTIONS.map((option) => {
              const active = sourceKind === option.value;
              return (
                <button
                  key={option.value}
                  type="button"
                  onClick={() => setSourceKind(option.value)}
                  aria-pressed={active}
                  title={option.hint}
                  className={`h-8 whitespace-nowrap rounded px-2 text-xs transition-colors ${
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
          Площадка ОИС
          <select
            value={ois}
            onChange={(event) => setOis(event.target.value)}
            className="h-9 w-40 rounded-md border border-line bg-surface px-2 text-sm text-foreground outline-none focus:border-accent"
          >
            <option value="">Все площадки</option>
            {oisOptions.map((option) => (
              <option key={option.value} value={option.value} title={option.name}>
                {oisShortLabel(option.name)}
              </option>
            ))}
          </select>
        </label>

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

        <label className="flex h-9 items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={onlyNonQual}
            onChange={(event) => setOnlyNonQual(event.target.checked)}
            className="h-4 w-4 rounded border-line accent-[var(--accent)]"
          />
          Доступно неквалам
        </label>

        {hasFilters ? (
          <button
            type="button"
            onClick={resetFilters}
            className="h-9 rounded-md border border-line px-3 text-sm text-muted transition-colors hover:border-accent hover:text-accent"
          >
            Сбросить
          </button>
        ) : null}
      </div>

      {isError ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-risk-high/40 bg-risk-high-bg px-4 py-3 text-sm text-risk-high"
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
        <div className="rounded-xl border border-dashed border-line bg-surface px-4 py-8 text-center text-sm text-muted">
          {isFetching
            ? "Загружаем ленту радара…"
            : hasFilters
              ? "По выбранным фильтрам скорых размещений нет."
              : "Сейчас нет открытых книг, объявленных стартов или ранних анонсов."}
        </div>
      ) : (
        <div className="flex flex-col gap-5">
          {groups.map((group) => (
            <UpcomingGroup key={group.stage} title={group.title} items={group.items} />
          ))}
        </div>
      )}

      {data ? (
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
          <span>
            Лента собрана на backend <span className="tabular">{formatDateTime(data.generated_at)}</span>{" "}
            (МСК) · показано <span className="tabular">{items.length}</span> из{" "}
            <span className="tabular">{data.counts.total}</span>
          </span>
          <span>
            Счётчики стадий считаются по фильтрованной выборке; параметры выпусков без PDF не
            досчитываются.
          </span>
        </div>
      ) : null}
    </section>
  );
}

