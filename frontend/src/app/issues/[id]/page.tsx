import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import type { ReactNode } from "react";
import { AnalystReportPanel } from "@/components/analyst-report-panel";
import {
  CouponBadge,
  DocumentUnavailableBadge,
  ExtractionBadge,
  InstrumentKindBadge,
  KeyRateSourceBadge,
  LegalFlags,
  MaturedBadge,
  MetricsSkipBadge,
  OfzClampedBadge,
  RiskBadge,
} from "@/components/badges";
import { CompanyProfilePanel } from "@/components/issuer-company-profile";
import { LegalClauses } from "@/components/legal-clauses";
import { MarketHeader } from "@/components/market-header";
import { MonteCarloPanel } from "@/components/monte-carlo-panel";
import { fetchIssueCard, fetchIssuerDossier, issueDocumentUrl, type IssueCardResponse } from "@/lib/api";
import {
  COUPON_TYPE_LABELS,
  EXTRACTION_STATUS_LABELS,
  FLOW_TYPE_LABELS,
  couponDescription,
  documentUnavailableReasonHint,
  formatBpsValue,
  formatDate,
  formatDateTime,
  formatMoney,
  formatMoneyCompact,
  formatPercent,
  instrumentKindHint,
  instrumentKindLabel,
  metricsSkipReasonHint,
} from "@/lib/format";

export const dynamic = "force-dynamic";

type PageProps = {
  params: Promise<{ id: string }>;
};

function parseIssueId(raw: string): number | null {
  const parsed = Number(raw);
  return Number.isInteger(parsed) && parsed > 0 ? parsed : null;
}

function issueTitle(issue: IssueCardResponse): string {
  return `${issue.external_id} — ${issue.issuer_name}: ЦФА, доходность и оговорки`;
}

/**
 * Серверная генерация мета-тегов карточки выпуска: поисковики и мессенджеры
 * должны видеть эмитента, доходность и ключевые юридические оговорки.
 */
export async function generateMetadata({ params }: PageProps): Promise<Metadata> {
  const { id } = await params;
  const issueId = parseIssueId(id);
  const issue = issueId === null ? null : await fetchIssueCard(issueId);
  if (issue === null) {
    return {
      title: "Выпуск не найден",
      description: "Выпуск ЦФА с указанным идентификатором отсутствует в базе DFA Analyzer.",
      robots: { index: false, follow: false },
    };
  }

  const title = issueTitle(issue);
  const yields =
    issue.metrics?.gross_xirr !== null && issue.metrics?.gross_xirr !== undefined
      ? `Доходность (XIRR): ${formatPercent(issue.metrics.gross_xirr)} до НДФЛ. `
      : "";
  const spread =
    issue.metrics?.spread_to_ofz_bps !== null && issue.metrics?.spread_to_ofz_bps !== undefined
      ? `Спред к ОФЗ: ${issue.metrics.spread_to_ofz_bps} б.п. `
      : "";
  const clauses = (issue.legal_terms ?? [])
    .filter((clause) => clause.detected === true)
    .map((clause) => clause.title)
    .join("; ");
  const description =
    `${issue.ois_name}, эмитент ${issue.issuer_name}. ${yields}${spread}` +
    (clauses
      ? `Оговорки из решения о выпуске: ${clauses}.`
      : "Юридические оговорки в PDF не обнаружены.");

  return {
    title,
    description,
    alternates: { canonical: `/issues/${issue.id}` },
    robots:
      issue.extraction_status === "complete"
        ? { index: true, follow: true }
        : { index: false, follow: true },
    openGraph: {
      type: "article",
      title,
      description,
      siteName: "DFA Analyzer",
      locale: "ru_RU",
      url: `/issues/${issue.id}`,
    },
    twitter: { card: "summary", title, description },
  };
}

function Parameter({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-md bg-surface-muted p-3">
      <div className="text-xs text-muted">{label}</div>
      <div className="tabular text-base font-semibold text-foreground">{value}</div>
      {hint ? <div className="text-xs text-muted">{hint}</div> : null}
    </div>
  );
}

function Metric({
  label,
  value,
  hint,
  badge,
}: {
  label: string;
  value: string;
  hint?: string;
  badge?: ReactNode;
}) {
  return (
    <div className="rounded-md border border-line p-3">
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <div className="text-xs text-muted">{label}</div>
        {badge}
      </div>
      <div className="tabular text-lg font-semibold text-foreground">{value}</div>
      {hint ? <div className="text-xs text-muted">{hint}</div> : null}
    </div>
  );
}

export default async function IssuePage({ params }: PageProps) {
  const { id } = await params;
  const issueId = parseIssueId(id);
  if (issueId === null) {
    notFound();
  }
  const issue = await fetchIssueCard(issueId);
  if (issue === null) {
    notFound();
  }
  // Компактная справка о компании — из кэша/БД, без сетевого запроса к источнику.
  const dossier = issue.issuer_inn
    ? await fetchIssuerDossier(issue.issuer_inn, { allowPublicFetch: false }).catch(() => null)
    : null;

  const metrics = issue.metrics;
  const hasCalculatedYield = Boolean(
    metrics &&
      (metrics.gross_xirr !== null ||
        metrics.net_xirr_13 !== null ||
        metrics.net_xirr_15 !== null),
  );
  const simulationUnavailable =
    issue.extraction_status !== "complete"
      ? {
          code: "extraction_incomplete",
          message: `Выпуск не разобран: параметров недостаточно для симуляции (extraction_status = ${issue.extraction_status}).`,
        }
      : issue.is_matured
        ? {
            code: "issue_matured",
            message: "Выпуск уже погашен — симуляция будущих денежных потоков не применима.",
          }
        : !hasCalculatedYield
          ? {
              code: metrics?.metrics_skip_reason ?? "metrics_unavailable",
              message:
                (metrics?.metrics_skip_reason
                  ? metricsSkipReasonHint(metrics.metrics_skip_reason)
                  : undefined) ?? "Доходность выпуска не рассчитана — симуляция недоступна.",
            }
          : null;
  const documentUrl = issue.has_document ? issueDocumentUrl(issue.id) : null;
  const issuerHref = issue.issuer_inn ? `/issuers/${issue.issuer_inn}` : null;
  const needsReview = issue.extraction_status === "needs_review";
  const legalTerms = issue.legal_terms ?? [];
  const cashflows = issue.cashflows ?? [];
  const extractionNotes = issue.extraction_notes ?? [];

  return (
    <article className="flex flex-col gap-6">
      <nav className="text-xs text-muted">
        <Link href="/" className="hover:text-accent">
          Скринер ЦФА
        </Link>
        <span aria-hidden="true"> / </span>
        <span className="text-foreground">
          {issue.external_id} · {issue.ois_name}
        </span>
      </nav>

      <MarketHeader />

      <header className="flex flex-col gap-3 rounded-xl border border-line bg-surface shadow-panel p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex flex-col gap-1">
            <h1 className="text-2xl font-semibold tracking-tight text-foreground">{issue.title}</h1>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted">
              <span className="font-mono">{issue.external_id}</span>
              <span>{issue.ois_name}</span>
              {issuerHref ? (
                <Link
                  href={issuerHref}
                  className="font-medium text-foreground underline-offset-2 hover:text-accent hover:underline"
                >
                  {issue.issuer_name}
                </Link>
              ) : (
                <span>{issue.issuer_name}</span>
              )}
              {issue.issuer_inn ? <span className="tabular">ИНН {issue.issuer_inn}</span> : null}
            </div>
            <div className="flex flex-wrap items-center gap-1">
              {issue.risk_level ? <RiskBadge level={issue.risk_level} /> : null}
              {issue.coupon_type ? <CouponBadge type={issue.coupon_type} /> : null}
              <InstrumentKindBadge kind={issue.instrument_kind} />
              <ExtractionBadge status={issue.extraction_status} />
              {issue.is_matured ? <MaturedBadge /> : null}
              <LegalFlags
                hasCallOption={issue.has_call_option}
                hasPutOption={issue.has_put_option}
                hasCollateral={issue.has_collateral}
              />
            </div>
          </div>
          <div className="flex flex-col items-end gap-1 text-sm">
            <div className="flex flex-wrap items-center justify-end gap-1.5">
              {documentUrl ? (
                <a
                  href={documentUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="rounded border border-line px-2 py-1 font-semibold text-accent transition-colors hover:border-accent hover:bg-surface-muted"
                  title="Открыть PDF «Решение о выпуске»"
                >
                  Решение о выпуске (PDF)
                </a>
              ) : !issue.document_unavailable_reason ? (
                <span className="text-xs text-muted">PDF решения не сохранён</span>
              ) : null}
              <DocumentUnavailableBadge reason={issue.document_unavailable_reason} />
            </div>
            {issue.document_unavailable_reason ? (
              <span className="max-w-xs text-right text-[11px] text-muted">
                {documentUnavailableReasonHint(issue.document_unavailable_reason)}
              </span>
            ) : null}
            {issue.source_url ? (
              <a
                href={issue.source_url}
                target="_blank"
                rel="noopener noreferrer"
                className="text-xs text-muted underline-offset-2 hover:text-accent hover:underline"
                title="Страница выпуска на сайте ОИС"
              >
                страница ОИС ↗
              </a>
            ) : null}
            {issue.extracted_at ? (
              <span className="tabular text-xs text-muted">
                PDF разобран {formatDateTime(issue.extracted_at)}
              </span>
            ) : null}
          </div>
        </div>

        {needsReview ? (
          <div className="rounded-md border border-risk-medium/40 bg-risk-medium-bg px-3 py-2 text-xs text-risk-medium">
            Валидатор нашёл противоречия в параметрах выпуска — доходность не
            рассчитывается до ручной проверки. Причины перечислены ниже.
          </div>
        ) : null}
      </header>

      {issue.issuer_inn ? (
        <CompanyProfilePanel
          profile={dossier?.company_profile}
          notes={dossier?.notes}
          compact
        />
      ) : null}

      <section className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
            Доходность и сравнение с бенчмарками
          </h2>
          {metrics?.metrics_skip_reason ? (
            <MetricsSkipBadge reason={metrics.metrics_skip_reason} />
          ) : null}
        </div>
        {metrics && hasCalculatedYield ? (
          <>
            {metrics.metrics_skip_reason ? (
              <div className="rounded-md border border-line bg-surface-muted/50 px-3 py-2 text-xs text-muted">
                {metricsSkipReasonHint(metrics.metrics_skip_reason)}
              </div>
            ) : null}
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
              <Metric
                label="XIRR до НДФЛ"
                value={formatPercent(metrics.gross_xirr)}
                hint={
                  metrics.days_to_maturity !== null && metrics.days_to_maturity !== undefined
                    ? `${metrics.days_to_maturity} дн. до погашения`
                    : undefined
                }
              />
              <Metric label="XIRR после НДФЛ 13%" value={formatPercent(metrics.net_xirr_13)} />
              <Metric label="XIRR после НДФЛ 15%" value={formatPercent(metrics.net_xirr_15)} />
              <Metric
                label="Спред к ОФЗ (G-spread)"
                badge={<OfzClampedBadge clamped={metrics.ofz_curve_clamped} />}
                value={
                  metrics.spread_to_ofz_bps === null || metrics.spread_to_ofz_bps === undefined
                    ? "нет кривой"
                    : formatBpsValue(metrics.spread_to_ofz_bps)
                }
                hint={
                  metrics.ofz_benchmark_ytm
                    ? `ОФЗ сопоставимого срока: ${formatPercent(metrics.ofz_benchmark_ytm)}${
                        metrics.ofz_curve_date ? ` · на ${formatDate(metrics.ofz_curve_date)}` : ""
                      }`
                    : undefined
                }
              />
              <Metric
                label="Премия к облигации MOEX"
                value={
                  metrics.spread_to_moex_bps === null || metrics.spread_to_moex_bps === undefined
                    ? "нет бенчмарка"
                    : formatBpsValue(metrics.spread_to_moex_bps)
                }
                hint={
                  metrics.benchmark_secid
                    ? `${metrics.benchmark_secid} · YTM ${formatPercent(metrics.benchmark_ytm)}`
                    : "у эмитента нет торгуемых облигаций"
                }
              />
              <Metric
                label="Ключевая ставка в расчёте"
                badge={<KeyRateSourceBadge source={metrics.key_rate_source} />}
                value={
                  metrics.cbr_key_rate_used ? formatPercent(metrics.cbr_key_rate_used) : "не флоатер"
                }
                hint={
                  [
                    metrics.rates_as_of ? `ставки на ${formatDate(metrics.rates_as_of)}` : null,
                    metrics.computed_at ? `расчёт ${formatDateTime(metrics.computed_at)}` : null,
                  ]
                    .filter(Boolean)
                    .join(" · ") || undefined
                }
              />
            </div>
          </>
        ) : (
          <div className="flex flex-col gap-1.5 rounded-xl border border-dashed border-line bg-surface px-4 py-5 text-sm text-muted">
            <div className="flex flex-wrap items-center gap-2">
              <span>
                Метрики не рассчитаны (статус «
                {EXTRACTION_STATUS_LABELS[issue.extraction_status] ?? issue.extraction_status}»).
              </span>
              <DocumentUnavailableBadge reason={issue.document_unavailable_reason} />
            </div>
            {metrics?.metrics_skip_reason ? (
              <span className="text-xs">{metricsSkipReasonHint(metrics.metrics_skip_reason)}</span>
            ) : null}
            {issue.document_unavailable_reason ? (
              <span className="text-xs">
                {documentUnavailableReasonHint(issue.document_unavailable_reason)}
              </span>
            ) : null}
          </div>
        )}
      </section>

      <section className="flex flex-col gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Параметры выпуска
        </h2>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          <Parameter label="Номинал" value={formatMoney(issue.nominal, true)} />
          <Parameter label="Объём выпуска" value={formatMoneyCompact(issue.issue_volume)} />
          <Parameter
            label="Цена размещения"
            value={formatPercent(issue.placement_price_percent)}
            hint="в % от номинала"
          />
          <Parameter
            label="Купон"
            value={issue.coupon_type ? COUPON_TYPE_LABELS[issue.coupon_type] : "не определён"}
            hint={couponDescription(issue)}
          />
          <Parameter label="Дата размещения" value={formatDate(issue.placement_date)} />
          <Parameter label="Дата погашения" value={formatDate(issue.maturity_date)} />
          <Parameter
            label="Круг инвесторов"
            value={issue.is_qualified_only ? "только квалифицированные" : "доступен неквалам"}
          />
          <Parameter
            label="Тип инструмента"
            value={instrumentKindLabel(issue.instrument_kind)}
            hint={instrumentKindHint(issue.instrument_kind)}
          />
          <Parameter
            label="Тип данных"
            value={issue.is_demo ? "демо (seed)" : "живой выпуск ОИС"}
          />
        </div>
      </section>

      <section className="flex flex-col gap-2">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
            Условия и подводные камни из PDF
          </h2>
          <span className="text-xs text-muted">
            цитаты приведены дословно с номером страницы решения о выпуске
          </span>
        </div>
        <LegalClauses clauses={legalTerms} documentUrl={documentUrl} />
      </section>

      <section className="flex flex-col gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          График выплат ({cashflows.length})
        </h2>
        {cashflows.length === 0 ? (
          <p className="rounded-xl border border-dashed border-line bg-surface px-4 py-6 text-sm text-muted">
            График выплат не построен: в решении о выпуске не найден купонный
            календарь.
          </p>
        ) : (
          <div className="overflow-x-auto rounded-xl border border-line bg-surface shadow-panel">
            <table className="w-full min-w-[420px] text-sm">
              <thead className="bg-surface-muted">
                <tr className="text-left text-xs text-muted uppercase">
                  <th className="px-3 py-2 font-semibold">Дата выплаты</th>
                  <th className="px-3 py-2 font-semibold">Тип</th>
                  <th className="px-3 py-2 text-right font-semibold">Сумма на 1 ЦФА</th>
                </tr>
              </thead>
              <tbody>
                {cashflows.map((flow) => (
                  <tr
                    key={`${flow.payment_date}-${flow.flow_type}`}
                    className="border-t border-line"
                  >
                    <td className="tabular px-3 py-2">{formatDate(flow.payment_date)}</td>
                    <td className="px-3 py-2 text-muted">
                      {FLOW_TYPE_LABELS[flow.flow_type] ?? flow.flow_type}
                    </td>
                    <td className="tabular px-3 py-2 text-right font-medium">
                      {formatMoney(flow.amount, true)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      <MonteCarloPanel issueId={issue.id} initialUnavailable={simulationUnavailable} />

      <AnalystReportPanel issueId={issue.id} />

      {extractionNotes.length > 0 ? (
        <section className="flex flex-col gap-2">
          <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
            Замечания валидатора
          </h2>
          <ul className="flex flex-col gap-1.5 rounded-xl border border-line bg-surface shadow-panel p-4 text-sm">
            {extractionNotes.map((note) => (
              <li key={note.code} className="flex gap-2">
                <span aria-hidden="true" className="text-muted">
                  •
                </span>
                <span>
                  {note.message} <code className="text-xs text-muted">{note.code}</code>
                </span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <p className="text-xs text-muted">
        Доходность и спреды рассчитаны на backend в Decimal и материализованы в{" "}
        <code>issue_metrics</code>: UI только отображает значения. Юридические
        оговорки извлечены локальным детерминированным экстрактором (PyMuPDF) — см.
        <code className="mx-1">
          docs/adr/0006-deterministic-pdf-extraction-and-legal-clauses.md
        </code>
        .
      </p>
    </article>
  );
}



