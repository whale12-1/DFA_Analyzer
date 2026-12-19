"use client";

/**
 * Блок «Аналитический отчёт (ИИ)» карточки выпуска.
 *
 * При открытии карточки читает только кэш `GET /report` — локальная LLM
 * никогда не запускается автоматически. Генерация (`POST /report/generate`)
 * стартует только по явному нажатию кнопки и без клиентского таймаута.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiError,
  fetchIssueReport,
  generateIssueReport,
  type GenerateIssueReportOptions,
  type IssueReportDetails,
  type IssueReportResponse,
  type IssueReportVerdict,
} from "@/lib/api";
import { formatDateTime } from "@/lib/format";

const VERDICT_ACCENT: Record<
  IssueReportVerdict,
  { border: string; bg: string; text: string }
> = {
  attractive: {
    border: "border-l-risk-low",
    bg: "bg-risk-low-bg/35",
    text: "text-risk-low",
  },
  neutral: {
    border: "border-l-accent",
    bg: "bg-surface-muted/40",
    text: "text-accent",
  },
  cautious: {
    border: "border-l-risk-medium",
    bg: "bg-risk-medium-bg/35",
    text: "text-risk-medium",
  },
  high_risk: {
    border: "border-l-risk-high",
    bg: "bg-risk-high-bg/35",
    text: "text-risk-high",
  },
};

const PRIMARY_BUTTON =
  "rounded border border-accent bg-accent px-2.5 py-1.5 text-xs font-medium text-white transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50";

const SECONDARY_BUTTON =
  "rounded border border-line bg-surface px-2.5 py-1.5 text-xs font-medium text-foreground transition-colors hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-50";

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status >= 500) {
      return `Сервер не смог обработать запрос (HTTP ${error.status}). Попробуйте ещё раз чуть позже.`;
    }
    return error.message;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return "Не удалось связаться с API.";
}

function generationSeconds(generationMs: number): string {
  return `${new Intl.NumberFormat("ru-RU", {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  }).format(generationMs / 1000)} с`;
}

function ReportList({
  title,
  items,
  marker,
  markerClassName,
  emptyText,
}: {
  title: string;
  items: string[];
  marker: string;
  markerClassName: string;
  emptyText: string;
}) {
  return (
    <div className="flex flex-col gap-2 px-3.5 py-3">
      <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted">{title}</h3>
      {items.length === 0 ? (
        <p className="text-xs text-muted">{emptyText}</p>
      ) : (
        <ul aria-label={title} className="flex flex-col gap-1.5 text-xs leading-relaxed">
          {items.map((item, index) => (
            <li key={`${title}-${index}`} className="flex items-start gap-2">
              <span aria-hidden="true" className={`mt-0.5 shrink-0 font-semibold ${markerClassName}`}>
                {marker}
              </span>
              <span className="text-foreground/95">{item}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function ReportBody({
  data,
  report,
  busy,
  onGenerate,
}: {
  data: IssueReportResponse;
  report: IssueReportDetails;
  busy: boolean;
  onGenerate: (options: GenerateIssueReportOptions) => void;
}) {
  const accent = VERDICT_ACCENT[report.verdict];
  const sourceLabel =
    report.source === "ollama" ? `Ollama · ${report.model_name}` : "Алгоритмический разбор";
  const cacheLabel = data.cached ? "Из кэша" : "Сгенерировано сейчас";
  const generationTime = report.generation_ms > 0 ? generationSeconds(report.generation_ms) : null;

  return (
    <div className="flex flex-col">
      <div className={`border-l-2 px-3.5 py-3 ${accent.border} ${accent.bg}`}>
        <div
          data-verdict={report.verdict}
          title={`Вердикт: ${report.verdict_label}`}
          className={`inline-flex items-center gap-1.5 text-xs font-semibold ${accent.text}`}
        >
          <span aria-hidden="true" className="text-[9px]">
            ●
          </span>
          <span>{report.verdict_label}</span>
        </div>
        <p className="mt-1.5 text-sm leading-relaxed text-foreground">{report.summary}</p>
      </div>

      {data.is_stale ? (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line border-l-2 border-l-risk-medium bg-risk-medium-bg/35 px-3.5 py-2 text-xs text-risk-medium">
          <span>
            Данные выпуска обновились после создания отчёта — вердикт может быть неактуальным.
          </span>
          <button
            type="button"
            disabled={busy}
            onClick={() => onGenerate({ force: true, useLlm: true })}
            className="rounded border border-risk-medium/50 bg-surface px-2 py-1 text-xs font-medium text-risk-medium transition-colors hover:border-risk-medium disabled:cursor-not-allowed disabled:opacity-50"
          >
            Обновить отчёт
          </button>
        </div>
      ) : null}

      {report.source === "fallback" ? (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line bg-surface-muted/40 px-3.5 py-2.5 text-xs">
          <div className="min-w-0 flex-1">
            <p className="font-medium text-foreground">
              Использован алгоритмический разбор без LLM — в кэш он не сохраняется.
            </p>
            {data.fallback_reason ? (
              <p className="mt-0.5 text-muted">Причина: {data.fallback_reason}</p>
            ) : null}
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() => onGenerate({ force: true, useLlm: true })}
            className={SECONDARY_BUTTON}
          >
            Сгенерировать через LLM
          </button>
        </div>
      ) : null}

      <div className="grid grid-cols-1 divide-y divide-line border-t border-line lg:grid-cols-3 lg:divide-x lg:divide-y-0">
        <ReportList
          title="Сильные стороны"
          items={report.pros}
          marker="▲"
          markerClassName="text-risk-low"
          emptyText="Сильных сторон по переданным фактам не выявлено."
        />
        <ReportList
          title="Риски и ограничения"
          items={report.red_flags}
          marker="!"
          markerClassName="text-risk-medium"
          emptyText="Явных красных флагов не выявлено."
        />
        <ReportList
          title="Что проверить перед покупкой"
          items={report.checklist}
          marker="☐"
          markerClassName="text-muted"
          emptyText="Дополнительных пунктов для проверки нет."
        />
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line bg-surface-muted/30 px-3.5 py-2.5 text-[11px] text-muted">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
          <span>
            Источник: <span className="font-medium text-foreground">{sourceLabel}</span> ·{" "}
            {cacheLabel}
          </span>
          <span className="tabular">
            {generationTime ? `· генерация ${generationTime} ` : ""}· сформирован{" "}
            {formatDateTime(report.generated_at)}
          </span>
        </div>
        <button
          type="button"
          disabled={busy}
          onClick={() => onGenerate({ force: true, useLlm: true })}
          className={SECONDARY_BUTTON}
        >
          Перегенерировать
        </button>
      </div>

      <p className="border-t border-line px-3.5 py-2 text-[11px] text-muted">{data.disclaimer}</p>
    </div>
  );
}

export function AnalystReportPanel({ issueId }: { issueId: number }) {
  const queryClient = useQueryClient();
  const queryKey = ["issue-report", issueId] as const;

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey,
    queryFn: () => fetchIssueReport(issueId),
  });

  const mutation = useMutation({
    mutationFn: (options: GenerateIssueReportOptions) => generateIssueReport(issueId, options),
    onSuccess: (payload) => {
      queryClient.setQueryData(queryKey, payload);
    },
  });

  const busy = mutation.isPending;
  const report = data?.report ?? null;
  const hasReport = data?.status === "ready" && report !== null;
  const missing = data !== undefined && !hasReport;
  const llmPending = mutation.variables?.useLlm !== false;
  const generate = (options: GenerateIssueReportOptions) => mutation.mutate(options);

  return (
    <section aria-label="Аналитический отчёт (ИИ)" className="flex flex-col gap-2">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-[11px] font-semibold uppercase tracking-wider text-muted">
          Аналитический отчёт (ИИ)
        </h2>
        {data ? (
          <span className="font-mono text-[11px] text-muted">
            {data.external_id} · {data.ois_name}
          </span>
        ) : null}
      </div>

      <div className="panel overflow-hidden">
        {isLoading ? (
          <p className="px-3.5 py-4 text-xs text-muted">Загружаем сохранённый отчёт…</p>
        ) : null}

        {isError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-l-2 border-l-risk-high bg-risk-high-bg/50 px-3.5 py-2.5 text-xs text-risk-high"
          >
            <span>
              Не удалось загрузить отчёт: {errorMessage(error)}. Остальная карточка выпуска работает.
            </span>
            <button type="button" onClick={() => void refetch()} className={SECONDARY_BUTTON}>
              Повторить
            </button>
          </div>
        ) : null}

        {mutation.isError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-t border-line border-l-2 border-l-risk-high bg-risk-high-bg/50 px-3.5 py-2.5 text-xs text-risk-high"
          >
            <span>
              Не удалось построить отчёт: {errorMessage(mutation.error)}. Остальная карточка выпуска
              работает.
            </span>
            <button
              type="button"
              disabled={busy}
              onClick={() => mutation.mutate(mutation.variables ?? {})}
              className={SECONDARY_BUTTON}
            >
              Повторить
            </button>
          </div>
        ) : null}

        {busy ? (
          <div
            role="status"
            className="flex items-center gap-2 border-b border-line bg-surface-muted/40 px-3.5 py-2.5 text-xs text-muted"
          >
            <span
              aria-hidden="true"
              className="h-3 w-3 animate-spin rounded-full border-2 border-line border-t-accent"
            />
            <span>
              {llmPending
                ? "Анализирую выпуск в локальной LLM (обычно 1–4 мин)…"
                : "Готовлю алгоритмический разбор без LLM…"}
            </span>
          </div>
        ) : null}

        {hasReport && data && report ? (
          <ReportBody data={data} report={report} busy={busy} onGenerate={generate} />
        ) : missing ? (
          <div className="flex flex-col gap-2.5 px-3.5 py-3.5">
            <p className="text-xs leading-relaxed text-muted">
              По этому выпуску отчёт ещё не строился. Он формируется один раз по текущим данным
              (параметры, рейтинг, отчётность, оговорки PDF, симуляция) и кэшируется в БД — повторные
              открытия карточки получают его мгновенно.
            </p>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => generate({ useLlm: true })}
                className={PRIMARY_BUTTON}
              >
                Сгенерировать ИИ-отчёт
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => generate({ useLlm: false })}
                className={SECONDARY_BUTTON}
              >
                Быстрый разбор без LLM
              </button>
            </div>
          </div>
        ) : null}
      </div>
    </section>
  );
}
