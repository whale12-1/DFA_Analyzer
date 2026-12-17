"use client";

/**
 * Блок «Аналитический отчёт (ИИ)» карточки выпуска.
 *
 * Отчёт строится на backend (локальная LLM Ollama или детерминированные
 * правила) по уже рассчитанным фактам выпуска: параметрам, рейтингу, БФО ГИР БО,
 * оговоркам PDF и симуляции Монте-Карло. Компонент ничего не считает — он только
 * читает кэш `issue_reports` (`GET /report`) и по явному действию пользователя
 * запускает генерацию (`POST /report/generate`).
 *
 * Важно: при открытии карточки LLM **не** вызывается — только чтение кэша.
 * Генерация может занимать 20–240 секунд (запас backend — `OLLAMA_TIMEOUT_SEC=420 с`),
 * поэтому клиентского таймаута нет,
 * а кнопки на время запроса блокируются.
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

/** Палитра бейджа вердикта: зелёный / сланцевый / янтарный / красный. */
const VERDICT_STYLES: Record<IssueReportVerdict, string> = {
  attractive: "bg-risk-low-bg text-risk-low ring-risk-low/40",
  neutral: "bg-surface-muted text-accent ring-accent/30",
  cautious: "bg-risk-medium-bg text-risk-medium ring-risk-medium/40",
  high_risk: "bg-risk-high-bg text-risk-high ring-risk-high/40",
};

const PRIMARY_BUTTON =
  "rounded border border-accent bg-accent px-3 py-1.5 text-xs font-semibold text-white transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50";

const SECONDARY_BUTTON =
  "rounded border border-line bg-surface px-3 py-1.5 text-xs font-medium text-foreground transition-colors hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-50";

/** Человекочитаемое сообщение об ошибке: 5xx не должен пугать стектрейсом. */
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

/** Время генерации из миллисекунд API: `18,6 с` в формате ru-RU. */
function generationSeconds(generationMs: number): string {
  return `${new Intl.NumberFormat("ru-RU", {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
  }).format(generationMs / 1000)} с`;
}

/** Один структурированный список отчёта с заглушкой для пустого массива. */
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
    <div className="flex flex-col gap-1.5">
      <h3 className="text-xs font-semibold tracking-wide text-muted uppercase">{title}</h3>
      {items.length === 0 ? (
        <p className="text-sm text-muted">{emptyText}</p>
      ) : (
        <ul aria-label={title} className="flex flex-col gap-1.5 text-sm">
          {items.map((item, index) => (
            <li key={`${title}-${index}`} className="flex items-start gap-2">
              <span aria-hidden="true" className={`mt-0.5 shrink-0 font-semibold ${markerClassName}`}>
                {marker}
              </span>
              <span>{item}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** Содержимое готового отчёта: вердикт, предупреждения, резюме, списки, метаданные. */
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
  const sourceLabel =
    report.source === "ollama" ? `Ollama · ${report.model_name}` : "Алгоритмический разбор";
  const cacheLabel = data.cached ? "Из кэша" : "Сгенерировано сейчас";
  const generationTime = report.generation_ms > 0 ? generationSeconds(report.generation_ms) : null;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <span
          data-verdict={report.verdict}
          title={`Вердикт: ${report.verdict_label}`}
          className={`inline-flex max-w-full items-start gap-1 rounded-full px-2.5 py-1 text-left text-xs font-semibold whitespace-normal break-words ring-1 ring-inset ${VERDICT_STYLES[report.verdict]}`}
        >
          <span aria-hidden="true" className="mt-0.5 shrink-0">
            ●
          </span>
          <span className="min-w-0">{report.verdict_label}</span>
        </span>
      </div>

      {data.is_stale ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-risk-medium/40 bg-risk-medium-bg px-3 py-2 text-xs text-risk-medium">
          <span>
            Данные выпуска обновились после создания отчёта — вердикт может быть неактуальным.
          </span>
          <button
            type="button"
            disabled={busy}
            onClick={() => onGenerate({ force: true, useLlm: true })}
            className="rounded border border-risk-medium/50 bg-surface px-2 py-1 font-medium text-risk-medium transition-colors hover:border-risk-medium disabled:cursor-not-allowed disabled:opacity-50"
          >
            Обновить отчёт
          </button>
        </div>
      ) : null}

      {report.source === "fallback" ? (
        <div className="flex flex-col gap-2 rounded-md border border-accent/30 bg-surface-muted px-3 py-2 text-xs">
          <p className="font-medium text-foreground">
            Использован алгоритмический разбор без LLM — в кэш он не сохраняется.
          </p>
          {data.fallback_reason ? (
            <p className="text-muted">Причина: {data.fallback_reason}</p>
          ) : null}
          <p className="text-muted">
            Генерация через локальную Ollama сохранит отчёт в БД, и следующее открытие карточки
            получит его мгновенно из кэша.
          </p>
          <button
            type="button"
            disabled={busy}
            onClick={() => onGenerate({ force: true, useLlm: true })}
            className={`self-start ${SECONDARY_BUTTON}`}
          >
            Сгенерировать через LLM
          </button>
        </div>
      ) : null}

      <p className="text-sm leading-relaxed text-foreground">{report.summary}</p>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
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

      <div className="flex flex-wrap items-end justify-between gap-2 border-t border-line pt-2 text-xs text-muted">
        <div className="flex flex-col gap-0.5">
          <span>
            Источник: <span className="font-medium text-foreground">{sourceLabel}</span> ·{" "}
            {cacheLabel}
          </span>
          <span className="tabular">
            {generationTime ? `генерация ${generationTime} · ` : ""}
            сформирован {formatDateTime(report.generated_at)}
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

      <p className="text-[11px] text-muted">{data.disclaimer}</p>
    </div>
  );
}

/** Клиентский блок аналитического отчёта: чтение кэша + явная генерация. */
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
      // Сгенерированный отчёт сразу становится данными запроса: без лишнего
      // повторного GET и мигания блока.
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
    <section
      aria-label="Аналитический отчёт (ИИ)"
      className="flex flex-col gap-3 rounded-xl border border-line bg-surface shadow-panel p-4"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Аналитический отчёт (ИИ)
        </h2>
        {data ? (
          <span className="text-xs text-muted">
            {data.external_id} · {data.ois_name}
          </span>
        ) : null}
      </div>

      {isLoading ? (
        <p className="rounded-md border border-dashed border-line bg-surface-muted px-3 py-4 text-sm text-muted">
          Загружаем сохранённый отчёт…
        </p>
      ) : null}

      {isError ? (
        <div
          role="alert"
          className="flex flex-col gap-2 rounded-md border border-risk-high/40 bg-risk-high-bg px-3 py-2 text-sm text-risk-high"
        >
          <span>Не удалось загрузить отчёт: {errorMessage(error)}</span>
          <span className="text-xs opacity-80">Остальная карточка выпуска работает.</span>
          <button
            type="button"
            onClick={() => void refetch()}
            className={`self-start ${SECONDARY_BUTTON}`}
          >
            Повторить
          </button>
        </div>
      ) : null}

      {mutation.isError ? (
        <div
          role="alert"
          className="flex flex-col gap-2 rounded-md border border-risk-high/40 bg-risk-high-bg px-3 py-2 text-sm text-risk-high"
        >
          <span>Не удалось построить отчёт: {errorMessage(mutation.error)}</span>
          <span className="text-xs opacity-80">Остальная карточка выпуска работает.</span>
          <button
            type="button"
            disabled={busy}
            onClick={() => mutation.mutate(mutation.variables ?? {})}
            className={`self-start ${SECONDARY_BUTTON}`}
          >
            Повторить
          </button>
        </div>
      ) : null}

      {busy ? (
        <div role="status" className="flex items-center gap-2 text-sm text-muted">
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
        <div className="flex flex-col gap-2 rounded-md border border-dashed border-line bg-surface-muted px-3 py-4">
          <p className="text-sm text-foreground">
            По этому выпуску отчёт ещё не строился. Он создаётся один раз по текущим данным
            (параметры, рейтинг, БФО, оговорки PDF, симуляция) и кэшируется в БД — повторные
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
    </section>
  );
}


