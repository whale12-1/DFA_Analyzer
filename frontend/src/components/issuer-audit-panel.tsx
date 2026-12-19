"use client";

/**
 * Блок «ИИ-аудит отчётности эмитента» карточки эмитента.
 *
 * При открытии делает только `GET /issuers/{id}/audit` — чтение кэша без
 * запуска Ollama. Генерация выполняется строго по явному действию пользователя
 * и без клиентского таймаута.
 */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRef, useState, type ChangeEvent } from "react";
import { SectionHeader } from "@/components/ui";
import {
  ApiError,
  IssuerAuditUnavailableError,
  IssuerAuditUploadError,
  fetchIssuerAudit,
  generateIssuerAudit,
  uploadIssuerAuditReport,
  type AuditRiskLevel,
  type GenerateIssuerAuditOptions,
  type IssuerAuditDetails,
  type IssuerAuditFlagItem,
  type IssuerAuditFragmentItem,
  type IssuerAuditResponse,
  type IssuerAuditSourceItem,
  type IssuerDisclosureStatusItem,
} from "@/lib/api";
import {
  AUDIT_RISK_LABELS,
  AUDIT_SECTION_LABELS,
  AUDIT_SOURCE_KIND_LABELS,
  formatDateTime,
} from "@/lib/format";

const AUDIT_RISK_STYLES: Record<AuditRiskLevel, string> = {
  low: "bg-risk-low-bg text-risk-low ring-risk-low/30",
  medium: "bg-risk-medium-bg text-risk-medium ring-risk-medium/30",
  high: "bg-risk-high-bg text-risk-high ring-risk-high/30",
  unknown: "bg-surface-muted text-muted ring-line",
};

const PRIMARY_BUTTON =
  "rounded border border-accent bg-accent px-2.5 py-1.5 text-xs font-medium text-white transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50";

const SECONDARY_BUTTON =
  "rounded border border-line bg-surface px-2.5 py-1.5 text-xs font-medium text-foreground transition-colors hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-50";

const DISCLOSURE_REASON_LABELS: Record<string, string> = {
  javascript_challenge: "JS-челлендж",
  captcha_or_js_challenge: "капча/JS-челлендж",
  forbidden: "403 Forbidden",
  access_denied: "доступ запрещён",
  http_error: "HTTP-ошибка",
};

export function AuditRiskBadge({ level }: { level: AuditRiskLevel }) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset ${AUDIT_RISK_STYLES[level]}`}
      title={`Уровень риска по аудиту отчётности: ${AUDIT_RISK_LABELS[level].toLowerCase()}`}
    >
      <span aria-hidden="true" className="text-[9px]">
        ●
      </span>
      {AUDIT_RISK_LABELS[level]}
    </span>
  );
}

export function QuoteVerificationBadge({ verified }: { verified: boolean }) {
  return verified ? (
    <span
      className="inline-flex whitespace-nowrap items-center rounded bg-risk-low-bg px-1.5 py-0.5 text-[11px] font-medium text-risk-low ring-1 ring-inset ring-risk-low/30"
      title="Цитата найдена в переданных фрагментах отчёта"
    >
      Цитата подтверждена
    </span>
  ) : (
    <span
      className="inline-flex whitespace-nowrap items-center rounded bg-risk-medium-bg px-1.5 py-0.5 text-[11px] font-medium text-risk-medium ring-1 ring-inset ring-risk-medium/30"
      title="Цитата не найдена дословно — проверьте формулировку по документу"
    >
      Неточное совпадение
    </span>
  );
}

function errorMessage(error: unknown): string {
  if (error instanceof IssuerAuditUnavailableError) {
    return error.message;
  }
  if (error instanceof IssuerAuditUploadError) {
    return error.message;
  }
  if (error instanceof ApiError) {
    if (error.status >= 500) {
      return `Сервер не смог обработать запрос (HTTP ${error.status}). Попробуйте ещё раз чуть позже.`;
    }
    if (error.status === 404) {
      return "Эмитент не найден или для него нет сохранённого аудита.";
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

function disclosureText(disclosure: IssuerDisclosureStatusItem | null | undefined): string | null {
  if (!disclosure || !disclosure.checked) {
    return null;
  }
  if (disclosure.available === true) {
    return `e-disclosure доступен · найдено компаний: ${disclosure.companies_found}`;
  }
  if (disclosure.available === false) {
    const reason = disclosure.reason
      ? (DISCLOSURE_REASON_LABELS[disclosure.reason] ?? "нет доступа")
      : "нет доступа";
    return `e-disclosure недоступен: ${reason}; аудит по выписке ГИР БО`;
  }
  return "e-disclosure: статус не определён";
}

function sourcesText(sources: IssuerAuditSourceItem[] | undefined): string {
  if (!sources || sources.length === 0) {
    return "Исходные отчёты не сохранены";
  }
  return sources
    .map(
      (source) =>
        `${AUDIT_SOURCE_KIND_LABELS[source.kind] ?? source.kind} · ${source.name} (${source.period_key})`,
    )
    .join("; ");
}

function fragmentsText(fragments: IssuerAuditFragmentItem[] | undefined): string | null {
  if (!fragments || fragments.length === 0) {
    return null;
  }
  return fragments
    .map(
      (fragment) =>
        `${fragment.title}${fragment.pages.length > 0 ? ` (стр. ${fragment.pages.join(", ")})` : ""}`,
    )
    .join("; ");
}

function isAuditOlderThanBfo(
  auditGeneratedAt: string | null | undefined,
  latestFinancialFetchedAt: string | null | undefined,
): boolean {
  if (!auditGeneratedAt || !latestFinancialFetchedAt) {
    return false;
  }
  const auditMs = Date.parse(auditGeneratedAt);
  const bfoMs = Date.parse(latestFinancialFetchedAt);
  if (!Number.isFinite(auditMs) || !Number.isFinite(bfoMs)) {
    return false;
  }
  return auditMs < bfoMs;
}

function SourcesStrip({
  sources,
  disclosure,
  fragments,
}: {
  sources: IssuerAuditSourceItem[] | undefined;
  disclosure: IssuerDisclosureStatusItem | null | undefined;
  fragments: IssuerAuditFragmentItem[] | undefined;
}) {
  const disclosureLine = disclosureText(disclosure);
  const fragmentsLine = fragmentsText(fragments);
  return (
    <div className="flex flex-col gap-1 border-t border-line bg-surface-muted/30 px-3.5 py-2.5 text-[11px] text-muted">
      <p>
        <span className="font-medium text-foreground">Источники:</span>{" "}
        <span className="break-words">{sourcesText(sources)}</span>
      </p>
      {disclosureLine ? <p className="break-words">{disclosureLine}</p> : null}
      {fragmentsLine ? (
        <p className="break-words">
          <span className="font-medium text-foreground">В контексте модели:</span> {fragmentsLine}
        </p>
      ) : null}
    </div>
  );
}

function AuditFlag({ flag }: { flag: IssuerAuditFlagItem }) {
  const section = flag.source_section
    ? (AUDIT_SECTION_LABELS[flag.source_section] ?? "Раздел отчёта")
    : null;
  return (
    <li className="px-3.5 py-2.5">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <span className="min-w-0 text-xs font-medium text-foreground">{flag.text}</span>
        <QuoteVerificationBadge verified={flag.quote_verified} />
      </div>
      {flag.quote ? (
        <blockquote
          className={`mt-1.5 border-l-2 pl-3 text-xs leading-relaxed italic ${
            flag.quote_verified
              ? "border-l-risk-low/60 text-foreground/85"
              : "border-l-risk-medium/60 text-muted"
          }`}
        >
          «{flag.quote}»
        </blockquote>
      ) : null}
      <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[11px] text-muted">
        {section ? <span>{section}</span> : null}
        {flag.page !== null && flag.page !== undefined ? (
          <span className="tabular">стр. {flag.page}</span>
        ) : null}
        {flag.note ? <span className="break-words">{flag.note}</span> : null}
      </div>
    </li>
  );
}

function NoteList({ title, items }: { title: string; items: string[] | undefined }) {
  const list = items ?? [];
  if (list.length === 0) {
    return null;
  }
  return (
    <div className="flex flex-col gap-1.5 px-3.5 py-3">
      <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted">{title}</h3>
      <ul className="flex flex-col gap-1 text-xs leading-relaxed">
        {list.map((item, index) => (
          <li key={`${title}-${index}`} className="flex items-start gap-2">
            <span aria-hidden="true" className="shrink-0 text-muted">
              ·
            </span>
            <span className="break-words text-foreground/95">{item}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function AuditBody({
  data,
  report,
  latestFinancialFetchedAt,
  busy,
  onGenerate,
}: {
  data: IssuerAuditResponse;
  report: IssuerAuditDetails;
  latestFinancialFetchedAt: string | null | undefined;
  busy: boolean;
  onGenerate: (options: GenerateIssuerAuditOptions) => void;
}) {
  const sourceLabel =
    report.source === "ollama" ? `Ollama · ${report.model_name}` : "Алгоритмический разбор";
  const cacheLabel = data.cached ? "Из кэша" : "Сгенерировано сейчас";
  const generationTime = report.generation_ms > 0 ? generationSeconds(report.generation_ms) : null;
  const flags = report.red_flags ?? [];
  const hasNotes =
    (report.audit_opinion_notes?.length ?? 0) > 0 ||
    (report.related_party_notes?.length ?? 0) > 0 ||
    (report.contingent_liabilities_notes?.length ?? 0) > 0;
  const bfoNewerThanAudit = isAuditOlderThanBfo(report.generated_at, latestFinancialFetchedAt);

  return (
    <div className="flex flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-3.5 py-2.5">
        <AuditRiskBadge level={report.risk_level} />
        <span className="text-[11px] text-muted">
          {data.status === "ready" ? "Аудит готов" : "Нет аудита"} · {cacheLabel}
        </span>
        {data.is_stale ? (
          <span className="rounded bg-risk-medium-bg px-1.5 py-0.5 text-[11px] font-medium text-risk-medium ring-1 ring-inset ring-risk-medium/30">
            Документ обновился
          </span>
        ) : null}
      </div>

      {bfoNewerThanAudit ? (
        <div
          role="status"
          className="border-b border-line border-l-2 border-l-accent bg-surface-muted/40 px-3.5 py-2 text-xs text-muted"
        >
          Аудит выполнен ранее последнего обновления БФО (отчётность обновлена{" "}
          <span className="tabular text-foreground">{formatDateTime(latestFinancialFetchedAt)}</span>
          ).
        </div>
      ) : null}

      {data.is_stale ? (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line border-l-2 border-l-risk-medium bg-risk-medium-bg/35 px-3.5 py-2 text-xs text-risk-medium">
          <span>Сохранённый аудит построен по другому документу — перегенерируйте.</span>
          <button
            type="button"
            disabled={busy}
            onClick={() => onGenerate({ force: true, useLlm: true })}
            className="rounded border border-risk-medium/50 bg-surface px-2 py-1 text-xs font-medium text-risk-medium transition-colors hover:border-risk-medium disabled:cursor-not-allowed disabled:opacity-50"
          >
            Обновить аудит
          </button>
        </div>
      ) : null}

      {report.source === "fallback" ? (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-surface-muted/40 px-3.5 py-2.5 text-xs">
          <div className="min-w-0 flex-1">
            <p className="font-medium text-foreground">
              Алгоритмический аудит без LLM — в кэш он не сохраняется.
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

      <p className="px-3.5 py-3 text-sm leading-relaxed text-foreground">{report.summary}</p>

      <div className="border-t border-line">
        <div className="px-3.5 pt-2.5 pb-1.5">
          <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted">
            Красные флаги ({flags.length})
          </h3>
        </div>
        {flags.length === 0 ? (
          <p className="px-3.5 pb-3 text-xs text-muted">
            Красных флагов по переданным разделам не выявлено.
          </p>
        ) : (
          <ul aria-label="Красные флаги аудита" className="divide-y divide-line border-t border-line">
            {flags.map((flag, index) => (
              <AuditFlag key={`${flag.text}-${index}`} flag={flag} />
            ))}
          </ul>
        )}
      </div>

      {hasNotes ? (
        <div className="grid grid-cols-1 divide-y divide-line border-t border-line lg:grid-cols-3 lg:divide-x lg:divide-y-0">
          <NoteList title="Аудиторское заключение" items={report.audit_opinion_notes} />
          <NoteList title="Связанные стороны" items={report.related_party_notes} />
          <NoteList
            title="Поручительства и обязательства"
            items={report.contingent_liabilities_notes}
          />
        </div>
      ) : null}

      <SourcesStrip sources={data.sources} disclosure={data.disclosure} fragments={report.fragments} />

      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line px-3.5 py-2.5 text-[11px] text-muted">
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
          Обновить аудит
        </button>
      </div>

      <p className="border-t border-line px-3.5 py-2 text-[11px] text-muted">{data.disclaimer}</p>
    </div>
  );
}

const MAX_REPORT_BYTES = 25 * 1024 * 1024;

function UploadReportToolbar({
  issuerId,
  latest,
  hasReport,
  busy,
  uploading,
  error,
  onFile,
  onGenerate,
}: {
  issuerId: number;
  latest: IssuerAuditSourceItem | null;
  hasReport: boolean;
  busy: boolean;
  uploading: boolean;
  error: string | null;
  onFile: (file: File) => void;
  onGenerate: () => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const shownError = localError ?? error;

  const handleFile = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    event.target.value = "";
    if (!file) {
      return;
    }
    const looksPdf = file.type === "application/pdf" || file.name.toLowerCase().endsWith(".pdf");
    if (!looksPdf) {
      setLocalError("Загрузить можно только PDF отчёт (файл .pdf).");
      return;
    }
    if (file.size === 0) {
      setLocalError("Файл пустой — выберите PDF отчёта.");
      return;
    }
    if (file.size > MAX_REPORT_BYTES) {
      setLocalError("Файл больше 25 МБ — загрузите отчёт меньшего размера.");
      return;
    }
    setLocalError(null);
    onFile(file);
  };

  return (
    <div className="flex flex-col gap-1.5 border-b border-line bg-surface-muted/35 px-3.5 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs">
          <h3 className="text-[11px] font-semibold uppercase tracking-wider text-foreground">
            Отчёт для аудита (PDF)
          </h3>
          {latest ? (
            <span className="min-w-0 truncate text-muted" title={latest.name}>
              Прикреплённый отчёт:{" "}
              <span className="font-medium text-foreground">{latest.name}</span>{" "}
              <span className="tabular text-[11px]">
                · {AUDIT_SOURCE_KIND_LABELS[latest.kind] ?? latest.kind} · {latest.period_key}
              </span>
            </span>
          ) : (
            <span className="text-muted">PDF отчёта ещё не прикреплён (РСБУ/МСФО, до 25 МБ)</span>
          )}
        </div>

        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <input
            ref={inputRef}
            id={`audit-report-upload-${issuerId}`}
            type="file"
            accept="application/pdf,.pdf"
            aria-label="Файл PDF отчёта"
            className="sr-only"
            onChange={handleFile}
          />
          <button
            type="button"
            onClick={() => inputRef.current?.click()}
            disabled={uploading || busy}
            aria-busy={uploading}
            title="Прикрепить PDF годового отчёта (РСБУ/МСФО) к ИИ-аудиту"
            className={SECONDARY_BUTTON}
          >
            {uploading ? "Загружаю…" : "Загрузить PDF отчёта"}
          </button>
          {latest ? (
            <button
              type="button"
              onClick={onGenerate}
              disabled={busy || uploading}
              title="Запустить или обновить ИИ-аудит по прикреплённому отчёту (локальная модель, 1–4 минуты)"
              className={PRIMARY_BUTTON}
            >
              {hasReport ? "Обновить аудит по отчёту" : "Запустить аудит по отчёту"}
            </button>
          ) : null}
        </div>
      </div>

      {uploading ? (
        <p role="status" className="text-[11px] text-muted">
          Загружаю PDF и сохраняю документ…
        </p>
      ) : null}

      {shownError ? (
        <p role="alert" className="text-xs text-risk-high">
          {shownError}
        </p>
      ) : null}
    </div>
  );
}

export function IssuerAuditPanel({
  issuerId,
  latestFinancialFetchedAt = null,
}: {
  issuerId: number;
  latestFinancialFetchedAt?: string | null;
}) {
  const queryClient = useQueryClient();
  const queryKey = ["issuer-audit", issuerId] as const;

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey,
    queryFn: () => fetchIssuerAudit(issuerId),
  });

  const mutation = useMutation({
    mutationFn: (options: GenerateIssuerAuditOptions) => generateIssuerAudit(issuerId, options),
    onSuccess: (payload) => {
      queryClient.setQueryData(queryKey, payload);
    },
  });

  const uploadMutation = useMutation({
    mutationFn: (file: File) => uploadIssuerAuditReport(issuerId, file),
    onSuccess: (payload) => {
      queryClient.setQueryData(queryKey, payload);
    },
  });

  const busy = mutation.isPending;
  const uploading = uploadMutation.isPending;
  const report = data?.report ?? null;
  const hasReport = data?.status === "ready" && report !== null;
  const missing = data !== undefined && !hasReport;
  const llmPending = mutation.variables?.useLlm !== false;
  const generate = (options: GenerateIssuerAuditOptions) => mutation.mutate(options);
  const latestSource = data?.sources && data.sources.length > 0 ? data.sources[0] : null;

  return (
    <section aria-label="ИИ-аудит отчётности эмитента" className="flex flex-col gap-2">
      <SectionHeader
        title="ИИ-аудит отчётности эмитента"
        meta="аудиторское заключение, непрерывность, кредиты, связанные стороны, поручительства"
      />

      <div className="panel overflow-hidden">
        <UploadReportToolbar
          issuerId={issuerId}
          latest={latestSource}
          hasReport={hasReport}
          busy={busy}
          uploading={uploading}
          error={uploadMutation.isError ? errorMessage(uploadMutation.error) : null}
          onFile={(file) => uploadMutation.mutate(file)}
          onGenerate={() => generate({ force: true, useLlm: true })}
        />

        {isLoading ? (
          <p className="px-3.5 py-4 text-xs text-muted">Загружаем сохранённый аудит…</p>
        ) : null}

        {isError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-b border-line border-l-2 border-l-risk-high bg-risk-high-bg/50 px-3.5 py-2.5 text-xs text-risk-high"
          >
            <span>
              Не удалось загрузить аудит: {errorMessage(error)}. Остальная карточка эмитента
              работает.
            </span>
            <button type="button" onClick={() => void refetch()} className={SECONDARY_BUTTON}>
              Повторить
            </button>
          </div>
        ) : null}

        {mutation.isError ? (
          <div
            role="alert"
            className="flex flex-wrap items-center justify-between gap-2 border-b border-line border-l-2 border-l-risk-high bg-risk-high-bg/50 px-3.5 py-2.5 text-xs text-risk-high"
          >
            <span>
              Аудит не построен: {errorMessage(mutation.error)}. Остальная карточка эмитента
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
            className="flex flex-wrap items-center gap-2 border-b border-line bg-surface-muted/40 px-3.5 py-2.5 text-xs text-muted"
          >
            <span
              aria-hidden="true"
              className="h-3 w-3 animate-spin rounded-full border-2 border-line border-t-accent"
            />
            <span>
              {llmPending
                ? "Локальная модель анализирует отчёт, обычно 1–4 минуты…"
                : "Готовлю алгоритмический аудит без LLM…"}
            </span>
          </div>
        ) : null}

        {hasReport && data && report ? (
          <AuditBody
            data={data}
            report={report}
            latestFinancialFetchedAt={latestFinancialFetchedAt}
            busy={busy}
            onGenerate={generate}
          />
        ) : missing ? (
          <div className="flex flex-col gap-2.5 px-3.5 py-3.5">
            <p className="text-xs leading-relaxed text-muted">
              Аудит отчётности ещё не строился. Модель анализирует заключение, непрерывность
              деятельности, кредиты и ковенанты, связанные стороны и поручительства; цитаты сверяются
              с текстом отчёта.
            </p>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => generate({ useLlm: true })}
                className={PRIMARY_BUTTON}
              >
                Запустить аудит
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
            <p className="text-[11px] text-muted">
              Локальная модель анализирует отчёт, обычно 1–4 минуты.
            </p>
          </div>
        ) : null}
      </div>
    </section>
  );
}

export default IssuerAuditPanel;
