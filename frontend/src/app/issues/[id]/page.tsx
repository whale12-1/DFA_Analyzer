import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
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
  RiskDataStatusBadge,
} from "@/components/badges";
import { CompanyProfilePanel } from "@/components/issuer-company-profile";
import { LegalClauses } from "@/components/legal-clauses";
import { MonteCarloPanel } from "@/components/monte-carlo-panel";
import { DataRow, InlineEmpty, MetricCell, MetricStrip, SectionHeader } from "@/components/ui";
import {
  fetchIssueCard,
  fetchIssuerDossier,
  issueDocumentUrl,
  type IssueCardResponse,
} from "@/lib/api";
import {
  COUPON_TYPE_LABELS,
  EXTRACTION_STATUS_LABELS,
  FLOW_TYPE_LABELS,
  couponDescription,
  documentUnavailableReasonHint,
  extractionNoteLabel,
  formatBpsValue,
  formatDate,
  formatDateTime,
  formatMoney,
  formatMoneyCompact,
  formatPercent,
  instrumentKindHint,
  instrumentKindLabel,
  metricsSkipReasonHint,
  metricsSkipReasonLabel,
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
      ? `Спред к ОФЗ: ${formatBpsValue(issue.metrics.spread_to_ofz_bps)}. `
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
  const isNonDebt =
    issue.instrument_kind === "charity_or_non_debt" ||
    metrics?.metrics_skip_reason === "non_debt_instrument";
  const hasUnavailableReason = Boolean(issue.document_unavailable_reason);
  const isScannedWithDoc =
    issue.document_unavailable_reason === "scanned_document" && issue.has_document;

  // Избегаем противоречивых бейджей: для недоступного PDF / флипбука / недолгового ЦФА
  // не показываем жёлтый «Ждёт разбора PDF».
  const showExtractionBadge =
    issue.extraction_status === "needs_review" ||
    issue.extraction_status === "failed" ||
    (issue.extraction_status === "needs_extraction" && !hasUnavailableReason && !isNonDebt);

  const showMetricsSkipBadge =
    Boolean(metrics?.metrics_skip_reason) &&
    !(metrics?.metrics_skip_reason === "document_unavailable" && hasUnavailableReason) &&
    !(metrics?.metrics_skip_reason === "non_debt_instrument" && Boolean(issue.instrument_kind)) &&
    !(metrics?.metrics_skip_reason === "matured" && issue.is_matured) &&
    !(metrics?.metrics_skip_reason === "needs_extraction" && !showExtractionBadge) &&
    !(metrics?.metrics_skip_reason === "needs_review" && issue.extraction_status === "needs_review") &&
    metrics?.metrics_skip_reason !== "missing_benchmark";

  const simulationUnavailable =
    issue.extraction_status !== "complete"
      ? {
          code: "extraction_incomplete",
          message:
            (issue.document_unavailable_reason
              ? documentUnavailableReasonHint(issue.document_unavailable_reason)
              : undefined) ??
            "Параметры выпуска ещё не полностью разобраны — данных недостаточно для симуляции.",
        }
      : issue.is_matured
        ? {
            code: "issue_matured",
            message: "Выпуск уже погашен — симуляция будущих денежных потоков не применима.",
          }
        : isNonDebt
          ? {
              code: "non_debt_instrument",
              message: "Недолговой или структурный инструмент — симуляция XIRR не применима.",
            }
          : !hasCalculatedYield
            ? {
                code: metrics?.metrics_skip_reason ?? "promised_yield_missing",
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

  const yieldLabel = issue.is_matured
    ? hasCalculatedYield
      ? "XIRR на размещении (13%)"
      : "XIRR после НДФЛ 13%"
    : "XIRR после НДФЛ 13%";

  const yieldHint = issue.is_matured
    ? hasCalculatedYield
      ? "Историческая доходность при размещении (погашенный выпуск)"
      : "Выпуск погашен — текущая доходность к погашению не рассчитывается"
    : metrics?.metrics_skip_reason
      ? metricsSkipReasonHint(metrics.metrics_skip_reason)
      : "Доходность выпуска ещё не рассчитана";

  const yieldSubline = hasCalculatedYield
    ? `до НДФЛ ${formatPercent(metrics?.gross_xirr)} · 15%: ${formatPercent(metrics?.net_xirr_15)}`
    : issue.is_matured
      ? "выпуск погашен"
      : isScannedWithDoc
        ? "скан (нужен OCR)"
        : metrics?.metrics_skip_reason
          ? metricsSkipReasonLabel(metrics.metrics_skip_reason)
          : "не рассчитано";

  const isFloater = issue.coupon_type === "floater";
  const keyRateValue = metrics?.cbr_key_rate_used ? formatPercent(metrics.cbr_key_rate_used) : "—";
  const keyRateTitle = metrics?.cbr_key_rate_used
    ? "Ключевая ставка, использованная в расчёте плавающего купона"
    : isFloater
      ? "Ключевая ставка ЦБ РФ для расчёта флоатера не загружена"
      : "Фиксированный или дисконтный выпуск: ключевая ставка в формуле купона не используется";

  return (
    <article className="flex min-w-0 flex-col gap-4 overflow-x-hidden">
      <nav aria-label="Навигация" className="flex flex-wrap items-center gap-1 text-xs text-muted">
        <Link href="/" className="hover:text-accent">
          Скринер
        </Link>
        <span aria-hidden="true">/</span>
        {issuerHref ? (
          <Link href={issuerHref} className="hover:text-accent">
            {issue.issuer_name}
          </Link>
        ) : (
          <span>{issue.issuer_name}</span>
        )}
        <span aria-hidden="true">/</span>
        <span className="font-mono text-foreground">{issue.external_id}</span>
      </nav>

      <header className="panel overflow-hidden">
        <div className="flex flex-wrap items-start justify-between gap-4 px-4 py-3.5">
          <div className="flex min-w-0 flex-1 flex-col gap-1.5">
            <h1 className="text-xl font-semibold leading-snug tracking-tight text-foreground">
              {issue.title}
            </h1>
            <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-muted">
              <span className="font-mono text-foreground/85">{issue.external_id}</span>
              <span aria-hidden="true">·</span>
              <span>{issue.ois_name}</span>
              <span aria-hidden="true">·</span>
              {issuerHref ? (
                <Link
                  href={issuerHref}
                  className="font-medium text-foreground underline-offset-2 hover:text-accent hover:underline"
                >
                  {issue.issuer_name}
                </Link>
              ) : (
                <span className="text-foreground">{issue.issuer_name}</span>
              )}
              {issue.issuer_inn ? (
                <>
                  <span aria-hidden="true">·</span>
                  <span className="font-mono tabular">ИНН {issue.issuer_inn}</span>
                </>
              ) : null}
            </div>
            <div className="mt-0.5 flex flex-wrap items-center gap-1.5">
              {issue.risk_level ? <RiskBadge level={issue.risk_level} /> : null}
              <RiskDataStatusBadge status={issue.risk_data_status} />
              {issue.coupon_type ? <CouponBadge type={issue.coupon_type} /> : null}
              <InstrumentKindBadge kind={issue.instrument_kind} />
              {issue.is_matured ? <MaturedBadge /> : null}
              {showExtractionBadge ? <ExtractionBadge status={issue.extraction_status} /> : null}
              <DocumentUnavailableBadge reason={issue.document_unavailable_reason} />
              {showMetricsSkipBadge ? (
                <MetricsSkipBadge reason={metrics?.metrics_skip_reason} />
              ) : null}
              <LegalFlags
                hasCallOption={issue.has_call_option}
                hasPutOption={issue.has_put_option}
                hasCollateral={issue.has_collateral}
              />
            </div>
          </div>

          <div className="flex shrink-0 flex-col items-end gap-1.5">
            <div className="flex flex-wrap items-center justify-end gap-1.5">
              {documentUrl ? (
                <a
                  href={documentUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="rounded border border-accent/50 bg-surface-muted px-2.5 py-1.5 text-xs font-medium text-accent transition-colors hover:border-accent hover:bg-surface-hover"
                  title="Открыть PDF «Решение о выпуске»"
                >
                  PDF Решение ↗
                </a>
              ) : null}
              {issue.source_url ? (
                <a
                  href={issue.source_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="rounded border border-line bg-surface px-2.5 py-1.5 text-xs font-medium text-foreground transition-colors hover:border-accent hover:text-accent"
                  title="Страница выпуска на сайте ОИС"
                >
                  Сайт ОИС ↗
                </a>
              ) : null}
            </div>
            {isScannedWithDoc ? (
              <span className="max-w-xs text-right text-[11px] text-muted">
                PDF сохранён, но это скан без текстового слоя (требуется OCR).
              </span>
            ) : issue.document_unavailable_reason ? (
              <span className="max-w-xs text-right text-[11px] text-muted">
                {documentUnavailableReasonHint(issue.document_unavailable_reason)}
              </span>
            ) : null}
            {issue.extracted_at && !isScannedWithDoc && !isNonDebt ? (
              <span className="tabular text-[11px] text-muted">
                PDF разобран {formatDateTime(issue.extracted_at)}
              </span>
            ) : null}
          </div>
        </div>

        {needsReview ? (
          <div className="border-t border-line border-l-2 border-l-risk-medium bg-risk-medium-bg/35 px-4 py-2 text-xs text-risk-medium">
            {isScannedWithDoc
              ? "Документ представляет собой скан без текстового слоя — автоматический разбор параметров невозможен (требуется OCR или ручная проверка)."
              : "Валидатор нашёл противоречия в параметрах выпуска — доходность не рассчитывается до проверки. Причины указаны в блоке «Замечания валидатора»."}
          </div>
        ) : null}

        <MetricStrip className="grid-cols-2 border-t border-line sm:grid-cols-3 xl:grid-cols-6">
          <MetricCell
            label={yieldLabel}
            value={formatPercent(metrics?.net_xirr_13)}
            valueTitle={hasCalculatedYield ? undefined : yieldHint}
            subline={yieldSubline}
          />
          <MetricCell
            label="G-spread к ОФЗ"
            value={
              metrics?.spread_to_ofz_bps === null || metrics?.spread_to_ofz_bps === undefined
                ? "—"
                : formatBpsValue(metrics.spread_to_ofz_bps)
            }
            valueTitle={
              metrics?.spread_to_ofz_bps == null
                ? "Кривая ОФЗ на дату расчёта отсутствует или доходность выпуска не рассчитана"
                : undefined
            }
            badge={<OfzClampedBadge clamped={metrics?.ofz_curve_clamped} compact />}
            subline={
              metrics?.ofz_benchmark_ytm
                ? `ОФЗ ${formatPercent(metrics.ofz_benchmark_ytm)}${
                    metrics.ofz_curve_date ? ` · ${formatDate(metrics.ofz_curve_date)}` : ""
                  }`
                : "—"
            }
          />
          <MetricCell
            label="Премия к MOEX"
            value={
              metrics?.spread_to_moex_bps === null || metrics?.spread_to_moex_bps === undefined
                ? "—"
                : formatBpsValue(metrics.spread_to_moex_bps)
            }
            valueTitle={
              metrics?.spread_to_moex_bps == null
                ? "У эмитента нет сопоставимых торгуемых облигаций на Мосбирже для сравнения"
                : undefined
            }
            subline={
              metrics?.benchmark_secid
                ? `${metrics.benchmark_secid} · ${formatPercent(metrics.benchmark_ytm)}`
                : "—"
            }
          />
          <MetricCell
            label="Купон"
            value={couponDescription(issue)}
            valueTitle={
              issue.coupon_type
                ? `Тип купона: ${COUPON_TYPE_LABELS[issue.coupon_type]}`
                : "Тип купона не определён"
            }
            badge={isFloater ? <KeyRateSourceBadge source={metrics?.key_rate_source} /> : undefined}
            subline={
              isFloater ? (
                <span title={keyRateTitle}>КС ЦБ: {keyRateValue}</span>
              ) : (
                <span>{issue.coupon_type ? COUPON_TYPE_LABELS[issue.coupon_type] : "—"}</span>
              )
            }
          />
          <MetricCell
            label="Погашение"
            value={formatDate(issue.maturity_date)}
            valueTitle={issue.maturity_date ? undefined : "Дата погашения не указана в источнике"}
            subline={
              issue.is_matured
                ? "выпуск погашен"
                : metrics?.days_to_maturity !== null && metrics?.days_to_maturity !== undefined
                  ? `${metrics.days_to_maturity} дн. до погашения`
                  : `разм. ${formatDate(issue.placement_date)}`
            }
          />
          <MetricCell
            label="Объём / Номинал"
            value={formatMoneyCompact(issue.issue_volume)}
            valueTitle={issue.issue_volume ? formatMoney(issue.issue_volume, true) : "Объём выпуска не указан"}
            subline={`номинал ${formatMoney(issue.nominal, true)}`}
          />
        </MetricStrip>
      </header>

      <nav
        aria-label="Разделы карточки выпуска"
        className="sticky top-12 z-10 flex items-center gap-4 overflow-x-auto border-b border-line bg-background py-2 text-xs text-muted"
      >
        <a href="#params" className="shrink-0 transition-colors hover:text-foreground">
          Параметры
        </a>
        <a href="#clauses" className="shrink-0 transition-colors hover:text-foreground">
          Оговорки PDF
        </a>
        <a href="#simulation" className="shrink-0 transition-colors hover:text-foreground">
          Монте-Карло
        </a>
        <a href="#report" className="shrink-0 transition-colors hover:text-foreground">
          ИИ-отчёт
        </a>
        <a href="#cashflows" className="shrink-0 transition-colors hover:text-foreground">
          График выплат
        </a>
      </nav>

      <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[1fr_320px]">
        <div className="flex min-w-0 flex-col gap-5">
          <section id="clauses" className="scroll-mt-24 flex flex-col gap-2">
            <SectionHeader
              title="Условия и подводные камни из PDF"
              meta="дословные цитаты со страницей решения"
            />
            <LegalClauses clauses={legalTerms} documentUrl={documentUrl} />
          </section>

          <div id="simulation" className="scroll-mt-24">
            <MonteCarloPanel issueId={issue.id} initialUnavailable={simulationUnavailable} />
          </div>

          <div id="report" className="scroll-mt-24">
            <AnalystReportPanel issueId={issue.id} />
          </div>

          <section id="cashflows" className="scroll-mt-24 flex flex-col gap-2">
            <SectionHeader title={`График выплат (${cashflows.length})`} />
            {cashflows.length === 0 ? (
              <div className="panel px-3.5 py-1">
                <InlineEmpty>
                  График выплат не построен: в решении о выпуске не найден купонный календарь.
                </InlineEmpty>
              </div>
            ) : (
              <div className="panel overflow-x-auto">
                <table className="w-full min-w-[380px] text-xs">
                  <thead className="bg-surface-muted/70">
                    <tr className="text-left text-[11px] uppercase tracking-wide text-muted">
                      <th className="px-3 py-2 font-medium">Дата выплаты</th>
                      <th className="px-3 py-2 font-medium">Тип</th>
                      <th className="px-3 py-2 text-right font-medium">Сумма на 1 ЦФА</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-line">
                    {cashflows.map((flow) => (
                      <tr
                        key={`${flow.payment_date}-${flow.flow_type}`}
                        className="transition-colors hover:bg-surface-hover/50"
                      >
                        <td className="tabular px-3 py-2 text-foreground">
                          {formatDate(flow.payment_date)}
                        </td>
                        <td className="px-3 py-2 text-muted">
                          {FLOW_TYPE_LABELS[flow.flow_type] ?? flow.flow_type}
                        </td>
                        <td className="tabular px-3 py-2 text-right font-medium text-foreground">
                          {formatMoney(flow.amount, true)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>

        <aside className="flex min-w-0 flex-col gap-5">
          <section id="params" className="scroll-mt-24 flex flex-col gap-2">
            <SectionHeader title="Параметры выпуска" />
            <dl className="panel px-3.5 py-0.5">
              <DataRow
                label="Номинал"
                value={formatMoney(issue.nominal, true)}
                hint={issue.nominal ? undefined : "Номинал не указан в источнике"}
              />
              <DataRow
                label="Объём выпуска"
                value={formatMoneyCompact(issue.issue_volume)}
                hint={issue.issue_volume ? formatMoney(issue.issue_volume, true) : "Объём выпуска не указан"}
              />
              <DataRow
                label="Цена размещения"
                value={formatPercent(issue.placement_price_percent)}
                hint="В % от номинала"
              />
              <DataRow
                label="Тип купона"
                value={issue.coupon_type ? COUPON_TYPE_LABELS[issue.coupon_type] : "—"}
                hint={issue.coupon_type ? undefined : "Тип купона не определён"}
              />
              <DataRow label="Ставка / формула" value={couponDescription(issue)} />
              <DataRow
                label="Ключевая ставка"
                value={
                  <span className="inline-flex items-center gap-1.5">
                    <span>{keyRateValue}</span>
                    {isFloater ? <KeyRateSourceBadge source={metrics?.key_rate_source} /> : null}
                  </span>
                }
                hint={keyRateTitle}
              />
              <DataRow
                label="XIRR до НДФЛ"
                value={formatPercent(metrics?.gross_xirr)}
                hint={hasCalculatedYield ? undefined : yieldHint}
              />
              <DataRow
                label="XIRR после НДФЛ 15%"
                value={formatPercent(metrics?.net_xirr_15)}
                hint={hasCalculatedYield ? undefined : yieldHint}
              />
              <DataRow
                label="Дата размещения"
                value={formatDate(issue.placement_date)}
                hint={issue.placement_date ? undefined : "Дата размещения не указана"}
              />
              <DataRow
                label="Дата погашения"
                value={formatDate(issue.maturity_date)}
                hint={issue.maturity_date ? undefined : "Дата погашения не указана"}
              />
              <DataRow
                label="Инвесторы"
                value={issue.is_qualified_only ? "Только квалифицированные" : "Доступен неквалам"}
              />
              <DataRow
                label="Тип инструмента"
                value={instrumentKindLabel(issue.instrument_kind)}
                hint={instrumentKindHint(issue.instrument_kind)}
              />
              <DataRow
                label="Статус разбора"
                value={
                  isNonDebt
                    ? "недолговой инструмент"
                    : isScannedWithDoc
                      ? "скан (нужен OCR)"
                      : (EXTRACTION_STATUS_LABELS[issue.extraction_status] ?? "Уточняется")
                }
              />
              <DataRow
                label="Источник данных"
                value={issue.is_demo ? "Демо (seed)" : "Живой выпуск ОИС"}
              />
            </dl>
          </section>

          {issue.issuer_inn ? (
            <CompanyProfilePanel
              profile={dossier?.company_profile}
              notes={dossier?.notes}
              compact
            />
          ) : null}

          {extractionNotes.length > 0 ? (
            <section aria-label="Замечания валидатора" className="flex flex-col gap-2">
              <SectionHeader title={`Замечания валидатора (${extractionNotes.length})`} />
              <ul className="panel divide-y divide-line overflow-hidden">
                {extractionNotes.map((note) => {
                  const title = extractionNoteLabel(note.code);
                  const cleanMsg = note.message.replace(/\.$/, "").trim();
                  const duplicate = cleanMsg.toLowerCase() === title.toLowerCase();
                  return (
                    <li
                      key={note.code}
                      data-note-code={note.code}
                      className="flex flex-col gap-0.5 px-3.5 py-2.5 text-xs"
                    >
                      <span className="font-medium text-foreground">{title}</span>
                      {!duplicate && note.message ? (
                        <span className="leading-relaxed text-muted">{note.message}</span>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </section>
          ) : null}
        </aside>
      </div>

      <p className="border-t border-line pt-3 text-[11px] text-muted">
        Расчёты доходности, спредов и рисков выполнены на сервере. Юридические оговорки извлечены
        детерминированно из PDF решения о выпуске.
        {metrics?.computed_at ? ` Последний расчёт метрик: ${formatDateTime(metrics.computed_at)}.` : ""}
      </p>
    </article>
  );
}
