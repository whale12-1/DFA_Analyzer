import { fetchMarketMeta, type MarketMetaResponse } from "@/lib/api";
import {
  SYNC_SOURCE_LABELS,
  SYNC_STATUS_LABELS,
  formatDate,
  formatDateTime,
  formatPercent,
} from "@/lib/format";

/** Последний запуск синхронизации в терминах БД (`sync_runs`). */
type SyncInfo = NonNullable<MarketMetaResponse["last_ratings_acra_sync"]>;

/** Подпись статуса синхронизации: «успешно 11.12.2026, 11:43» или «нет данных». */
function syncSummary(run: SyncInfo | null | undefined, emptyLabel = "нет данных"): string {
  if (!run) {
    return emptyLabel;
  }
  const status = SYNC_STATUS_LABELS[run.status] ?? run.status;
  return `${status} ${formatDateTime(run.finished_at ?? run.started_at)}`;
}

/**
 * Рыночная шапка: ключевая ставка ЦБ РФ, кривая ОФЗ и статусы синхронизаций.
 *
 * Это серверный компонент: данные берутся из `/api/v1/meta/market` (Next.js не
 * ходит в БД и не считает финансы). Если API недоступен — шапка просто не
 * рендерится, страница остаётся работоспособной.
 */
export async function MarketHeader() {
  let meta: MarketMetaResponse;
  try {
    meta = await fetchMarketMeta();
  } catch {
    return null;
  }

  const syncs = meta.latest_syncs ?? [];
  const failed = syncs.filter((run) => run.status === "failed");
  const okCount = syncs.filter((run) => run.status === "success").length;
  const metricsSync = syncs.find((run) => run.source === "metrics") ?? syncs[0] ?? null;

  return (
    <section
      aria-label="Рыночные данные"
      className="grid gap-3 rounded-xl border border-line bg-surface px-4 py-3 shadow-panel sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6 xl:gap-0 xl:divide-x xl:divide-line"
    >
      <div className="flex flex-col gap-0.5 xl:pr-4">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">
          Ключевая ставка ЦБ
        </span>
        <span className="tabular text-lg font-semibold leading-snug text-foreground">
          {meta.key_rate ? formatPercent(meta.key_rate.value_percent) : "—"}
        </span>
        <span className="text-xs text-muted">
          {meta.key_rate ? `с ${formatDate(meta.key_rate.effective_date)}` : "нет данных"}
        </span>
      </div>

      <div className="flex flex-col gap-0.5 xl:px-4">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">
          Кривая ОФЗ
        </span>
        <span className="tabular text-lg font-semibold leading-snug text-foreground">
          {meta.ofz_curve_points > 0 ? `${meta.ofz_curve_points} точек` : "—"}
        </span>
        <span className="text-xs text-muted">
          {meta.ofz_curve_date ? `на ${formatDate(meta.ofz_curve_date)}` : "нет данных"}
        </span>
      </div>

      <div className="flex flex-col gap-0.5 xl:px-4">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">
          БФО ФНС (ГИР БО)
        </span>
        <span className="tabular text-lg font-semibold leading-snug text-foreground">
          {meta.issuers_with_financials_count}
        </span>
        <span className="text-xs leading-snug text-muted">
          эмитентов с отчётностью ·{" "}
          {meta.last_girbo_sync
            ? `${SYNC_STATUS_LABELS[meta.last_girbo_sync.status] ?? meta.last_girbo_sync.status} ${formatDateTime(
                meta.last_girbo_sync.finished_at ?? meta.last_girbo_sync.started_at,
              )}`
            : "синхронизаций не было"}
        </span>
      </div>

      <div className="flex flex-col gap-0.5 xl:px-4">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">
          Кредитные рейтинги
        </span>
        <span className="tabular text-lg font-semibold leading-snug text-foreground">
          {meta.issuers_with_ratings_count}
        </span>
        <span className="text-xs text-muted">эмитентов с действующим рейтингом</span>
        <ul className="mt-0.5 flex flex-col gap-0.5 text-[11px] leading-tight">
          <li className="flex flex-wrap items-baseline gap-x-1">
            <span className="text-muted">АКРА:</span>
            <span
              className={
                meta.last_ratings_acra_sync?.status === "failed"
                  ? "font-medium text-risk-high"
                  : "tabular font-medium text-foreground"
              }
            >
              {syncSummary(meta.last_ratings_acra_sync, "синхронизаций не было")}
            </span>
          </li>
          <li className="flex flex-wrap items-baseline gap-x-1">
            <span className="text-muted">Эксперт РА:</span>
            <span
              className={
                meta.last_ratings_raexpert_sync?.status === "failed"
                  ? "font-medium text-risk-high"
                  : "tabular font-medium text-foreground"
              }
            >
              {syncSummary(meta.last_ratings_raexpert_sync, "синхронизаций не было")}
            </span>
          </li>
        </ul>
      </div>

      <div className="flex flex-col gap-0.5 xl:px-4">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">
          Выпуски / эмитенты
        </span>
        <span className="tabular text-lg font-semibold leading-snug text-foreground">
          {meta.issues_total} / {meta.issuers_total}
        </span>
        <span className="text-xs leading-snug text-muted">
          живых {meta.live_issues_count} · демо {meta.demo_issues_count} · ждут PDF{" "}
          {meta.needs_extraction_count} · на проверке {meta.needs_review_count}
        </span>
        <span className="text-[11px] text-muted">облигаций MOEX: {meta.moex_bonds_total}</span>
      </div>

      <div className="flex flex-col gap-1 xl:pl-4">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">
          Обновление данных
        </span>
        {syncs.length === 0 ? (
          <span className="text-xs text-muted">
            Синхронизаций ещё не было: <code className="font-mono">dev.ps1 sync-market</code>
          </span>
        ) : (
          <>
            <div className="flex flex-wrap items-baseline gap-x-1.5 text-xs">
              <span className="tabular text-lg font-semibold leading-snug text-foreground">
                {okCount}/{syncs.length}
              </span>
              <span className="text-muted">источников ок</span>
              {failed.length > 0 ? (
                <span className="rounded bg-risk-high-bg px-1.5 py-0.5 text-[11px] font-medium text-risk-high ring-1 ring-inset ring-risk-high/30">
                  ошибок: {failed.length}
                </span>
              ) : null}
            </div>
            {metricsSync ? (
              <span className="text-[11px] leading-snug text-muted">
                {SYNC_SOURCE_LABELS[metricsSync.source] ?? metricsSync.source}:{" "}
                <span
                  className={
                    metricsSync.status === "failed"
                      ? "font-medium text-risk-high"
                      : "font-medium text-foreground"
                  }
                >
                  {SYNC_STATUS_LABELS[metricsSync.status] ?? metricsSync.status}
                </span>{" "}
                <span className="tabular">
                  {formatDateTime(metricsSync.finished_at ?? metricsSync.started_at)}
                </span>
              </span>
            ) : null}
            <details className="group relative mt-0.5">
              <summary className="cursor-pointer list-none text-[11px] font-medium text-accent transition-colors hover:text-foreground [&::-webkit-details-marker]:hidden">
                Все источники ({syncs.length}) <span className="inline-block transition-transform duration-150 group-open:rotate-180">▾</span>
              </summary>
              <div className="mt-2 max-h-64 overflow-y-auto rounded-lg border border-line-strong bg-background p-2.5 shadow-panel xl:absolute xl:right-0 xl:z-20 xl:w-80">
                <ul className="flex flex-col gap-1 text-[11px]">
                  {syncs.map((run) => (
                    <li key={run.source} className="flex items-baseline justify-between gap-2 border-b border-line/60 pb-1 last:border-b-0 last:pb-0">
                      <span className="truncate text-muted" title={SYNC_SOURCE_LABELS[run.source] ?? run.source}>
                        {SYNC_SOURCE_LABELS[run.source] ?? run.source}
                      </span>
                      <span className="flex shrink-0 items-baseline gap-1.5">
                        <span
                          className={
                            run.status === "failed"
                              ? "font-medium text-risk-high"
                              : "font-medium text-risk-low"
                          }
                        >
                          {SYNC_STATUS_LABELS[run.status] ?? run.status}
                        </span>
                        <span className="tabular text-muted">
                          {formatDateTime(run.finished_at ?? run.started_at)}
                        </span>
                      </span>
                    </li>
                  ))}
                </ul>
                {failed.length > 0 ? (
                  <p className="mt-2 break-words border-t border-line pt-1.5 text-[11px] text-risk-high">
                    Ошибка ({SYNC_SOURCE_LABELS[failed[0].source] ?? failed[0].source}):{" "}
                    {failed[0].error_message ?? "подробности в логах"}
                  </p>
                ) : null}
              </div>
            </details>
          </>
        )}
      </div>
    </section>
  );
}
