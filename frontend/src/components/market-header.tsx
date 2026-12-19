import { fetchMarketMeta, type MarketMetaResponse } from "@/lib/api";
import {
  SYNC_STATUS_LABELS,
  formatDate,
  formatDateTime,
  formatPercent,
  syncSourceLabel,
} from "@/lib/format";

/** Последний запуск синхронизации в терминах БД (`sync_runs`). */
type SyncInfo = NonNullable<MarketMetaResponse["last_ratings_acra_sync"]>;

const intFormatter = new Intl.NumberFormat("ru-RU");

function formatCount(value: number): string {
  return intFormatter.format(value);
}

/** Короткая дата (ДД.ММ.ГГГГ) в московском времени для компактной ленты. */
function formatDateMsk(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    timeZone: "Europe/Moscow",
  }).format(parsed);
}

/** Подпись статуса синхронизации для подсказок `title`. */
function syncSummary(run: SyncInfo | null | undefined, emptyLabel = "не синхронизировалось"): string {
  if (!run) {
    return emptyLabel;
  }
  const status = SYNC_STATUS_LABELS[run.status] ?? run.status;
  return `${status} ${formatDateTime(run.finished_at ?? run.started_at)}`;
}

/** Более свежая из двух дат синхронизации (для компактной подписи рейтингов). */
function latestSyncTimestamp(
  first: SyncInfo | null | undefined,
  second: SyncInfo | null | undefined,
): string | null {
  const firstTs = first?.finished_at ?? first?.started_at ?? null;
  const secondTs = second?.finished_at ?? second?.started_at ?? null;
  if (!firstTs) {
    return secondTs;
  }
  if (!secondTs) {
    return firstTs;
  }
  return new Date(firstTs).getTime() >= new Date(secondTs).getTime() ? firstTs : secondTs;
}

/**
 * Плоская двухстрочная телеметрическая лента рынка: ключевая ставка ЦБ РФ,
 * кривая ОФЗ, покрытие данными, честная разбивка статусов выпусков и здоровье
 * всех источников синхронизации.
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
  const metricsSync = syncs.find((run) => run.source === "metrics") ?? null;

  const girboTimestamp = meta.last_girbo_sync?.finished_at ?? meta.last_girbo_sync?.started_at ?? null;
  const girboFailed = meta.last_girbo_sync?.status === "failed";

  const ratingsLatestTs = latestSyncTimestamp(
    meta.last_ratings_acra_sync,
    meta.last_ratings_raexpert_sync,
  );
  const ratingsFailed =
    meta.last_ratings_acra_sync?.status === "failed" ||
    meta.last_ratings_raexpert_sync?.status === "failed";
  const ratingsTitle = [
    `АКРА: ${syncSummary(meta.last_ratings_acra_sync)}`,
    `Эксперт РА: ${syncSummary(meta.last_ratings_raexpert_sync)}`,
  ].join(" · ");

  const issuesBreakdownTitle = [
    `Всего выпусков: ${formatCount(meta.issues_total)}`,
    `живых ОИС: ${formatCount(meta.live_issues_count)}`,
    `демо: ${formatCount(meta.demo_issues_count)}`,
    `ждут скачивания документа: ${formatCount(meta.awaiting_document_count)}`,
    `документ скачан, не хватает полей парсера: ${formatCount(meta.parser_gap_count)}`,
    `недолговые/гибридные инструменты: ${formatCount(meta.non_debt_count)}`,
    `документ недоступен у ОИС: ${formatCount(meta.document_unavailable_count)}`,
    `облигаций MOEX в базе: ${formatCount(meta.moex_bonds_total)}`,
  ].join(" · ");

  return (
    <section
      aria-label="Рыночные данные"
      className="panel relative z-20 grid grid-cols-2 md:grid-cols-3 xl:grid-cols-[auto_auto_auto_auto_1fr_auto]"
    >
      {/* 1. Ключевая ставка ЦБ */}
      <div className="flex min-w-0 flex-col justify-center border-b border-r border-line px-3 py-1.5 xl:border-b-0 xl:px-3.5 xl:py-2.5">
        <span className="truncate text-[10px] font-semibold leading-3.5 tracking-wider text-muted uppercase">
          КС ЦБ
        </span>
        <span className="tabular mt-0.5 text-sm font-semibold leading-5 text-foreground">
          {meta.key_rate ? formatPercent(meta.key_rate.value_percent) : "—"}
        </span>
        <span
          className="tabular truncate text-[11px] leading-4 text-muted"
          title={
            meta.key_rate
              ? `Ключевая ставка Банка России действует с ${formatDate(meta.key_rate.effective_date)}`
              : "Ключевая ставка Банка России не загружена"
          }
        >
          {meta.key_rate ? `с ${formatDate(meta.key_rate.effective_date)}` : "нет данных"}
        </span>
      </div>

      {/* 2. Кривая ОФЗ */}
      <div className="flex min-w-0 flex-col justify-center border-b border-line px-3 py-1.5 md:border-r xl:border-b-0 xl:px-3.5 xl:py-2.5">
        <span className="truncate text-[10px] font-semibold leading-3.5 tracking-wider text-muted uppercase">
          Кривая ОФЗ
        </span>
        <span
          className="tabular mt-0.5 text-sm font-semibold leading-5 text-foreground"
          title={
            meta.ofz_curve_points > 0
              ? `Узлов кривой бескупонной доходности ОФЗ: ${meta.ofz_curve_points}`
              : "Кривая ОФЗ не загружена"
          }
        >
          {meta.ofz_curve_points > 0 ? `${meta.ofz_curve_points} т.` : "—"}
        </span>
        <span className="tabular truncate text-[11px] leading-4 text-muted">
          {meta.ofz_curve_date ? `на ${formatDate(meta.ofz_curve_date)}` : "нет данных"}
        </span>
      </div>

      {/* 3. ГИР БО · Банки ЦБ */}
      <div className="flex min-w-0 flex-col justify-center border-b border-r border-line px-3 py-1.5 md:border-r-0 xl:border-b-0 xl:border-r xl:px-3.5 xl:py-2.5">
        <span className="truncate text-[10px] font-semibold leading-3.5 tracking-wider text-muted uppercase">
          ГИР БО · Банки ЦБ
        </span>
        <span
          className="tabular mt-0.5 text-sm font-semibold leading-5 text-foreground"
          title={`Эмитентов с отчётностью ГИР БО: ${meta.issuers_with_financials_count} · Банков с нормативами ЦБ РФ: ${meta.issuers_with_bank_metrics_count}`}
        >
          {formatCount(meta.issuers_with_financials_count)} ·{" "}
          {formatCount(meta.issuers_with_bank_metrics_count)}
        </span>
        <span
          className={`tabular truncate text-[11px] leading-4 ${
            girboFailed ? "text-risk-high" : "text-muted"
          }`}
          title={`ГИР БО: ${syncSummary(meta.last_girbo_sync)}`}
        >
          {girboTimestamp
            ? `${girboFailed ? "ошибка" : "синхр."} ${formatDateMsk(girboTimestamp)}`
            : "не синхр."}
        </span>
      </div>

      {/* 4. Рейтинги · Суды */}
      <div className="flex min-w-0 flex-col justify-center border-b border-line px-3 py-1.5 md:border-b-0 md:border-r xl:px-3.5 xl:py-2.5">
        <span className="truncate text-[10px] font-semibold leading-3.5 tracking-wider text-muted uppercase">
          Рейтинги · Суды
        </span>
        <span
          className="tabular mt-0.5 text-sm font-semibold leading-5 text-foreground"
          title={`Эмитентов с действующим рейтингом: ${meta.issuers_with_ratings_count} · Со снимком арбитража/Федресурса: ${meta.issuers_with_litigation_count}`}
        >
          {formatCount(meta.issuers_with_ratings_count)} ·{" "}
          {formatCount(meta.issuers_with_litigation_count)}
        </span>
        <span
          className={`tabular truncate text-[11px] leading-4 ${
            ratingsFailed ? "text-risk-high" : "text-muted"
          }`}
          title={ratingsTitle}
        >
          АКРА / Эксперт РА {ratingsLatestTs ? formatDateMsk(ratingsLatestTs) : "—"}
        </span>
      </div>

      {/* 5. Выпуски / Эмитенты — честная разбивка воронки */}
      <div
        className="flex min-w-0 flex-col justify-center border-r border-line px-3 py-1.5 xl:px-3.5 xl:py-2.5"
        title={issuesBreakdownTitle}
      >
        <span className="truncate text-[10px] font-semibold leading-3.5 tracking-wider text-muted uppercase">
          Выпуски / Эмитенты
        </span>
        <div className="mt-0.5 flex items-baseline gap-2 overflow-hidden whitespace-nowrap leading-5">
          <span className="tabular text-sm font-semibold text-foreground">
            {formatCount(meta.issues_total)} / {formatCount(meta.issuers_total)}
          </span>
          <span className="tabular truncate text-[11px] text-muted">
            живых {formatCount(meta.live_issues_count)} · демо {formatCount(meta.demo_issues_count)}
          </span>
        </div>
        <span className="tabular truncate text-[11px] leading-4 text-muted">
          ждут док. {formatCount(meta.awaiting_document_count)} · парсер{" "}
          {formatCount(meta.parser_gap_count)} · недолг. {formatCount(meta.non_debt_count)} · недост.{" "}
          {formatCount(meta.document_unavailable_count)}
        </span>
      </div>

      {/* 6. Источники синхронизации */}
      <div className="flex min-w-0 flex-col justify-center px-3 py-1.5 xl:px-3.5 xl:py-2.5">
        <span className="truncate text-[10px] font-semibold leading-3.5 tracking-wider text-muted uppercase">
          Источники
        </span>
        {syncs.length === 0 ? (
          <>
            <span className="mt-0.5 text-sm font-semibold leading-5 text-muted">—</span>
            <span
              className="truncate text-[11px] leading-4 text-muted"
              title="Данные ещё не проходили первичную синхронизацию"
            >
              нет запусков
            </span>
          </>
        ) : (
          <>
            <div className="mt-0.5 flex items-baseline gap-1.5 whitespace-nowrap leading-5">
              <span className="tabular text-sm font-semibold text-foreground">
                {okCount}/{syncs.length}
              </span>
              {failed.length > 0 ? (
                <span
                  className="tabular text-[11px] font-medium text-risk-high"
                  title={`Источников с ошибкой: ${failed.length}`}
                >
                  ошиб.: {failed.length}
                </span>
              ) : metricsSync ? (
                <span
                  className={`tabular text-[11px] ${
                    metricsSync.status === "failed" ? "text-risk-high" : "text-muted"
                  }`}
                  title={`Пересчёт метрик: ${syncSummary(metricsSync)}`}
                >
                  {formatDateMsk(metricsSync.finished_at ?? metricsSync.started_at)}
                </span>
              ) : null}
            </div>
            <details className="group relative">
              <summary className="inline-flex cursor-pointer list-none items-center gap-0.5 whitespace-nowrap text-[11px] font-medium leading-4 text-accent transition-colors hover:text-foreground [&::-webkit-details-marker]:hidden">
                <span>Статусы</span>
                <span
                  aria-hidden="true"
                  className="inline-block text-[10px] transition-transform duration-150 group-open:rotate-180"
                >
                  ▾
                </span>
              </summary>
              <div className="absolute right-0 top-full z-40 mt-2 max-h-80 w-80 max-w-[calc(100vw-2rem)] overflow-y-auto rounded-lg border border-line-strong bg-surface p-2.5 shadow-popover">
                <div className="mb-1.5 flex items-center justify-between border-b border-line pb-1.5 text-[11px]">
                  <span className="font-semibold text-foreground">Состояние источников</span>
                  <span className="tabular text-muted">
                    успешно {okCount} из {syncs.length}
                  </span>
                </div>
                <ul className="flex flex-col gap-1 text-[11px]">
                  {syncs.map((run) => {
                    const label = syncSourceLabel(run.source);
                    return (
                      <li
                        key={run.source}
                        className="flex items-baseline justify-between gap-2 border-b border-line/60 pb-1 last:border-b-0 last:pb-0"
                      >
                        <span className="truncate text-muted" title={label}>
                          {label}
                        </span>
                        <span className="flex shrink-0 items-baseline gap-1.5">
                          <span
                            className={
                              run.status === "failed"
                                ? "font-medium text-risk-high"
                                : run.status === "running"
                                  ? "font-medium text-risk-medium"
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
                    );
                  })}
                </ul>
                {failed.length > 0 ? (
                  <div className="mt-2 flex flex-col gap-1.5 border-t border-line pt-2 text-[11px] text-risk-high">
                    {failed.map((run) => (
                      <p key={run.source} className="break-words leading-snug">
                        <span className="font-medium">{syncSourceLabel(run.source)}:</span>{" "}
                        {run.error_message ?? "подробности в журнале сервера"}
                      </p>
                    ))}
                  </div>
                ) : null}
              </div>
            </details>
          </>
        )}
      </div>
    </section>
  );
}
