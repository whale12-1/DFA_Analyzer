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

  return (
    <section
      aria-label="Рыночные данные"
      className="grid gap-3 rounded-xl border border-line bg-surface shadow-panel p-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6"
    >
      <div className="flex flex-col gap-0.5">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">Ключевая ставка ЦБ</span>
        <span className="tabular text-lg font-semibold text-foreground">
          {meta.key_rate ? formatPercent(meta.key_rate.value_percent) : "—"}
        </span>
        <span className="text-xs text-muted">
          {meta.key_rate ? `с ${formatDate(meta.key_rate.effective_date)}` : "нет данных"}
        </span>
      </div>

      <div className="flex flex-col gap-0.5">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">Кривая ОФЗ</span>
        <span className="tabular text-lg font-semibold text-foreground">
          {meta.ofz_curve_points > 0 ? `${meta.ofz_curve_points} точек` : "—"}
        </span>
        <span className="text-xs text-muted">
          {meta.ofz_curve_date ? `на ${formatDate(meta.ofz_curve_date)}` : "нет данных"}
        </span>
      </div>

      <div className="flex flex-col gap-0.5">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">БФО ФНС (ГИР БО)</span>
        <span className="tabular text-lg font-semibold text-foreground">
          {meta.issuers_with_financials_count}
        </span>
        <span className="text-xs text-muted">
          эмитентов с отчётностью ·{" "}
          {meta.last_girbo_sync
            ? `${SYNC_STATUS_LABELS[meta.last_girbo_sync.status] ?? meta.last_girbo_sync.status} ${formatDateTime(
                meta.last_girbo_sync.finished_at ?? meta.last_girbo_sync.started_at,
              )}`
            : "синхронизаций не было"}
        </span>
      </div>

      <div className="flex flex-col gap-0.5">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">Кредитные рейтинги</span>
        <span className="tabular text-lg font-semibold text-foreground">
          {meta.issuers_with_ratings_count}
        </span>
        <span className="text-xs text-muted">эмитентов с действующим рейтингом</span>
        <ul className="flex flex-col gap-0.5 text-xs">
          <li className="flex flex-wrap items-baseline gap-x-1.5">
            <span className="text-muted">АКРА:</span>
            <span
              className={
                meta.last_ratings_acra_sync?.status === "failed"
                  ? "font-medium text-risk-high"
                  : "font-medium text-foreground"
              }
            >
              {syncSummary(meta.last_ratings_acra_sync, "синхронизаций не было")}
            </span>
          </li>
          <li className="flex flex-wrap items-baseline gap-x-1.5">
            <span className="text-muted">Эксперт РА:</span>
            <span
              className={
                meta.last_ratings_raexpert_sync?.status === "failed"
                  ? "font-medium text-risk-high"
                  : "font-medium text-foreground"
              }
            >
              {syncSummary(meta.last_ratings_raexpert_sync, "синхронизаций не было")}
            </span>
          </li>
        </ul>
      </div>

      <div className="flex flex-col gap-0.5">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">Выпуски / эмитенты</span>
        <span className="tabular text-lg font-semibold text-foreground">
          {meta.issues_total} / {meta.issuers_total}
        </span>
        <span className="text-xs text-muted">
          живых {meta.live_issues_count} · демо {meta.demo_issues_count} · ждут PDF{" "}
          {meta.needs_extraction_count} · на проверке {meta.needs_review_count}
        </span>
        <span className="text-xs text-muted">облигаций MOEX: {meta.moex_bonds_total}</span>
      </div>

      <div className="flex flex-col gap-1">
        <span className="text-[11px] font-semibold tracking-wider text-muted uppercase">Обновление данных</span>
        {syncs.length === 0 ? (
          <span className="text-xs text-muted">
            Синхронизаций ещё не было: <code className="font-mono">dev.ps1 sync-market</code>
          </span>
        ) : (
          <ul className="flex flex-col gap-0.5 text-xs">
            {syncs.map((run) => (
              <li key={run.source} className="flex flex-wrap items-baseline gap-x-1.5">
                <span className="text-muted">{SYNC_SOURCE_LABELS[run.source] ?? run.source}:</span>
                <span
                  className={
                    run.status === "failed"
                      ? "font-medium text-risk-high"
                      : "font-medium text-foreground"
                  }
                >
                  {SYNC_STATUS_LABELS[run.status] ?? run.status}
                </span>
                <span className="tabular text-muted">
                  {formatDateTime(run.finished_at ?? run.started_at)}
                </span>
              </li>
            ))}
          </ul>
        )}
        {failed.length > 0 ? (
          <span className="text-xs text-risk-high">
            Ошибка синхронизации: {failed[0].error_message ?? "подробности в логах"}
          </span>
        ) : null}
      </div>
    </section>
  );
}
