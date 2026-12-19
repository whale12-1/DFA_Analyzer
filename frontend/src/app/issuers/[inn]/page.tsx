import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import {
  IssuerKindBadge,
  OfzClampedBadge,
  RatingBadge,
  RiskBadge,
  RiskDataStatusBadge,
} from "@/components/badges";
import { IssuesTable } from "@/components/issues-table";
import { IssuerAuditPanel } from "@/components/issuer-audit-panel";
import { IssuerBankNormativesPanel } from "@/components/issuer-bank-normatives";
import { CompanyProfilePanel } from "@/components/issuer-company-profile";
import { DebtSpiralPanel } from "@/components/issuer-debt-spiral";
import { FinancialRatiosGrid, FinancialsTable } from "@/components/issuer-financials";
import { IssuerLitigationPanel } from "@/components/issuer-litigation";
import { MoexGspreadPanel } from "@/components/issuer-market-gspread";
import { IssuerRatingsPanel } from "@/components/issuer-ratings";
import { RiskAnalysis } from "@/components/issuer-risk";
import { InlineEmpty, MetricCell, MetricStrip, SectionHeader } from "@/components/ui";
import {
  fetchIssuer,
  fetchIssuerDossier,
  type DossierFactItem,
  type IssuerCardResponse,
} from "@/lib/api";
import {
  LIQUIDITY_LABELS,
  RISK_LEVEL_LABELS,
  financialSourceLabel,
  formatBpsValue,
  formatCoverage,
  formatDate,
  formatDateTime,
  formatMoneyCompact,
  formatPercent,
  formatRatio,
} from "@/lib/format";

export const dynamic = "force-dynamic";

type PageProps = {
  params: Promise<{ inn: string }>;
};

function issuerTitle(issuer: IssuerCardResponse): string {
  return `${issuer.short_name ?? issuer.name} — ЦФА, доходность и риск`;
}

export async function generateMetadata({ params }: PageProps): Promise<Metadata> {
  const { inn } = await params;
  const issuer = await fetchIssuer(inn);
  if (issuer === null) {
    return {
      title: "Эмитент не найден",
      description: "Эмитент с указанным ИНН отсутствует в базе DFA Analyzer.",
      robots: { index: false, follow: false },
    };
  }

  const title = `${issuerTitle(issuer)} (ИНН ${issuer.inn})`;
  const description =
    `Уровень риска: ${RISK_LEVEL_LABELS[issuer.risk_level].toLowerCase()} ` +
    `(оценка ${issuer.risk_assessment.score}/100). ` +
    `Кредитный рейтинг: ${issuer.best_rating ?? issuer.credit_rating ?? "нет"}. ` +
    `Выпусков ЦФА: ${issuer.issues.length}. ` +
    `Облигации Мосбиржи для сравнения: ${issuer.moex_bonds.length}.`;

  return {
    title,
    description,
    alternates: { canonical: `/issuers/${issuer.inn}` },
    openGraph: {
      type: "article",
      title,
      description,
      siteName: "DFA Analyzer",
      locale: "ru_RU",
      url: `/issuers/${issuer.inn}`,
    },
    twitter: { card: "summary", title, description },
  };
}

function factSecids(facts: DossierFactItem[] | undefined, code: string): Set<string> {
  const result = new Set<string>();
  for (const fact of facts ?? []) {
    if (fact.code !== code) {
      continue;
    }
    const secid = fact.params?.["secid"];
    if (typeof secid === "string" && secid) {
      result.add(secid);
    }
  }
  return result;
}

export default async function IssuerPage({ params }: PageProps) {
  const { inn } = await params;
  const [issuer, dossier] = await Promise.all([
    fetchIssuer(inn),
    fetchIssuerDossier(inn).catch(() => null),
  ]);
  if (issuer === null) {
    notFound();
  }

  const issuerKind = issuer.issuer_kind ?? null;
  const isBank = issuerKind === "bank";
  const bankMetrics = issuer.bank_metrics ?? [];
  const latestBank = bankMetrics.at(0) ?? null;
  const latestFinancials = issuer.financials.at(0);
  const lit = issuer.litigation_snapshot ?? null;
  const riskFactors = issuer.risk_factors ?? [];
  const riskReasons = issuer.risk_reasons ?? issuer.risk_assessment.reasons;
  const ratings = issuer.ratings ?? [];
  const outlierSecids = factSecids(dossier?.facts, "moex_bond_spread_outlier");
  const illiquidSecids = factSecids(dossier?.facts, "moex_bond_low_liquidity");

  const bestRatingItem = issuer.best_rating
    ? ratings.find((item) => !item.is_withdrawn && item.rating === issuer.best_rating)
    : undefined;

  const activeIssuesCount = issuer.issues.filter((item) => !item.is_matured).length;

  const hasBankruptcy = lit ? lit.fedresurs_is_bankrupt || (lit.bankruptcy_cases_active ?? 0) > 0 : false;
  const intentions90d = lit?.fedresurs_debtor_intentions_90d ?? 0;
  const bankruptcyText = lit === null ? "—" : hasBankruptcy ? "Да" : "Нет";
  const def90Text = lit === null || lit.def_count_90d == null ? "—" : String(lit.def_count_90d);
  const litigationTone = hasBankruptcy ? "high" : intentions90d > 0 ? "medium" : "default";
  const litigationTitle =
    lit === null
      ? "Данные Федресурса и арбитража не загружены"
      : `Банкротство: ${bankruptcyText}, активных банкротных дел: ${lit.bankruptcy_cases_active ?? "—"}, намерений за 90 дн.: ${intentions90d}, исков за 90 дн.: ${lit.def_count_90d ?? "—"}`;

  const riskTone =
    issuer.risk_level === "high"
      ? "high"
      : issuer.risk_level === "medium"
        ? "medium"
        : "low";

  return (
    <article className="flex min-w-0 flex-col gap-5 overflow-x-hidden">
      <nav aria-label="Навигация" className="flex flex-wrap items-center gap-1 text-xs text-muted">
        <Link href="/" className="hover:text-accent">
          Скринер
        </Link>
        <span aria-hidden="true">/</span>
        <span className="text-foreground">{issuer.short_name ?? issuer.name}</span>
      </nav>

      <header className="panel overflow-hidden">
        <div className="flex flex-wrap items-start justify-between gap-3 px-4 py-3.5">
          <div className="flex min-w-0 flex-1 flex-col gap-1">
            <h1 className="text-xl font-semibold leading-snug tracking-tight text-foreground">
              {issuer.name}
            </h1>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-0.5 font-mono text-xs text-muted">
              <span className="tabular">ИНН {issuer.inn}</span>
              <span
                className="tabular"
                title={issuer.ogrn ? undefined : "ОГРН не указан в карточке эмитента"}
              >
                ОГРН {issuer.ogrn ?? "—"}
              </span>
            </div>
          </div>

          <div className="flex shrink-0 flex-col items-end gap-1">
            <div className="flex flex-wrap items-center justify-end gap-1.5">
              <IssuerKindBadge kind={issuerKind} />
              <RiskDataStatusBadge status={issuer.risk_data_status} />
              <RiskBadge level={issuer.risk_level} />
              {issuer.best_rating ? (
                <RatingBadge
                  rating={issuer.best_rating}
                  quality={bestRatingItem?.quality}
                  title={`Действующий кредитный рейтинг агентств: ${issuer.best_rating}`}
                />
              ) : (
                <span
                  className="inline-flex items-center rounded bg-surface-muted px-1.5 py-0.5 text-[11px] text-muted ring-1 ring-inset ring-line"
                  title="Действующего кредитного рейтинга АКРА или Эксперт РА нет"
                >
                  —
                </span>
              )}
            </div>
            <span className="tabular text-[11px] text-muted">
              риск-скоринг: {issuer.risk_assessment.score}/100
              {latestFinancials
                ? ` · ${financialSourceLabel(latestFinancials.source)} ${latestFinancials.year}`
                : latestBank
                  ? ` · ЦБ РФ ${formatDate(latestBank.report_date)}`
                  : ""}
            </span>
          </div>
        </div>

        {isBank ? (
          <MetricStrip className="grid-cols-2 border-t border-line sm:grid-cols-3 xl:grid-cols-6">
            <MetricCell
              label="Риск-скор"
              value={`${issuer.risk_assessment.score}/100`}
              tone={riskTone}
              subline={RISK_LEVEL_LABELS[issuer.risk_level]}
            />
            <MetricCell
              label="Н1.0"
              value={formatPercent(latestBank?.n1_0)}
              valueTitle={latestBank?.n1_0 == null ? "Норматив Н1.0 не раскрыт в срезе ЦБ РФ" : undefined}
              subline={latestBank ? `на ${formatDate(latestBank.report_date)}` : "нет среза ЦБ РФ"}
            />
            <MetricCell
              label="Капитал ф.123"
              value={formatMoneyCompact(latestBank?.capital_f123)}
              valueTitle={
                latestBank?.capital_f123 == null
                  ? "Капитал (ф.123) не раскрыт в срезе ЦБ РФ"
                  : undefined
              }
              subline={
                latestBank
                  ? `ф.807: ${formatMoneyCompact(latestBank.net_profit_f807)}`
                  : "нет среза ЦБ РФ"
              }
            />
            <MetricCell
              label="G-spread MOEX"
              value={formatBpsValue(issuer.moex_bond_gspread_bps)}
              valueTitle={
                issuer.moex_bond_gspread_bps == null
                  ? "Нет сопоставимых торгуемых облигаций на Мосбирже"
                  : undefined
              }
              badge={<OfzClampedBadge clamped={issuer.moex_bond_gspread_clamped} compact />}
              subline={
                issuer.moex_bond_count != null
                  ? `${issuer.moex_bond_count} торг. облиг.`
                  : "нет облигаций"
              }
            />
            <MetricCell
              label="Активные ЦФА"
              value={String(activeIssuesCount)}
              subline={`всего в базе: ${issuer.issues.length}`}
            />
            <MetricCell
              label="Банкротство / Иски 90д"
              value={`${bankruptcyText} / ${def90Text}`}
              tone={litigationTone}
              valueTitle={litigationTitle}
              subline={
                intentions90d > 0
                  ? `намерений: ${intentions90d}`
                  : lit
                    ? `срез ${formatDate(lit.as_of_date)}`
                    : "нет данных"
              }
            />
          </MetricStrip>
        ) : (
          <MetricStrip className="grid-cols-2 border-t border-line sm:grid-cols-3 xl:grid-cols-6">
            <MetricCell
              label="Риск-скор"
              value={`${issuer.risk_assessment.score}/100`}
              tone={riskTone}
              subline={RISK_LEVEL_LABELS[issuer.risk_level]}
            />
            <MetricCell
              label="Долг / Капитал"
              value={formatRatio(issuer.financial_ratios?.debt_to_equity)}
              valueTitle={
                issuer.financial_ratios?.debt_to_equity == null
                  ? "Строка отчётности не раскрыта или капитал ≤ 0"
                  : undefined
              }
              subline={
                issuer.financial_ratios?.year
                  ? `БФО ${issuer.financial_ratios.year}`
                  : "нет БФО"
              }
            />
            <MetricCell
              label="Покрытие %"
              value={formatCoverage(issuer.financial_ratios?.interest_coverage)}
              valueTitle={
                issuer.financial_ratios?.interest_coverage == null
                  ? "Проценты к уплате или EBIT не раскрыты"
                  : "Покрытие процентов (EBIT / проценты к уплате)"
              }
              subline="EBIT / проценты"
            />
            <MetricCell
              label="G-spread MOEX"
              value={formatBpsValue(issuer.moex_bond_gspread_bps)}
              valueTitle={
                issuer.moex_bond_gspread_bps == null
                  ? "Нет сопоставимых торгуемых облигаций на Мосбирже"
                  : undefined
              }
              badge={<OfzClampedBadge clamped={issuer.moex_bond_gspread_clamped} compact />}
              subline={
                issuer.moex_bond_count != null
                  ? `${issuer.moex_bond_count} торг. облиг.`
                  : "нет облигаций"
              }
            />
            <MetricCell
              label="Активные ЦФА"
              value={String(activeIssuesCount)}
              subline={`всего в базе: ${issuer.issues.length}`}
            />
            <MetricCell
              label="Банкротство / Иски 90д"
              value={`${bankruptcyText} / ${def90Text}`}
              tone={litigationTone}
              valueTitle={litigationTitle}
              subline={
                intentions90d > 0
                  ? `намерений: ${intentions90d}`
                  : lit
                    ? `срез ${formatDate(lit.as_of_date)}`
                    : "нет данных"
              }
            />
          </MetricStrip>
        )}
      </header>

      <nav
        aria-label="Разделы карточки эмитента"
        className="sticky top-12 z-10 flex items-center gap-4 overflow-x-auto border-b border-line bg-background py-2 text-xs text-muted"
      >
        <a href="#overview" className="shrink-0 transition-colors hover:text-foreground">
          Обзор
        </a>
        <a href="#financials" className="shrink-0 transition-colors hover:text-foreground">
          Отчётность
        </a>
        <a href="#litigation" className="shrink-0 transition-colors hover:text-foreground">
          Суды и Федресурс
        </a>
        <a href="#ratings" className="shrink-0 transition-colors hover:text-foreground">
          Рейтинги
        </a>
        <a href="#issues" className="shrink-0 transition-colors hover:text-foreground">
          Выпуски ЦФА
        </a>
        <a href="#moex" className="shrink-0 transition-colors hover:text-foreground">
          MOEX
        </a>
        <a href="#audit" className="shrink-0 transition-colors hover:text-foreground">
          ИИ-аудит
        </a>
      </nav>

      <div id="overview" className="scroll-mt-24 flex flex-col gap-5">
        <RiskAnalysis
          level={issuer.risk_level}
          score={issuer.risk_assessment.score}
          factors={riskFactors}
          reasons={riskReasons}
          riskDataStatus={issuer.risk_data_status}
        />

        <DebtSpiralPanel debtSpiral={issuer.debt_spiral} />

        <CompanyProfilePanel profile={dossier?.company_profile} notes={dossier?.notes} />
      </div>

      <div id="financials" className="scroll-mt-24 flex flex-col gap-5">
        <IssuerBankNormativesPanel issuerKind={issuerKind} bankMetrics={bankMetrics} />

        <FinancialRatiosGrid
          ratios={issuer.financial_ratios}
          hasBankMetrics={bankMetrics.length > 0}
          issuerKind={issuerKind}
        />

        <FinancialsTable
          items={issuer.financials}
          hasBankMetrics={bankMetrics.length > 0}
          issuerKind={issuerKind}
        />
      </div>

      <div id="litigation" className="scroll-mt-24">
        <IssuerLitigationPanel snapshot={lit} />
      </div>

      <div id="ratings" className="scroll-mt-24">
        <IssuerRatingsPanel ratings={issuer.ratings} />
      </div>

      <section
        id="issues"
        aria-label="Выпуски ЦФА эмитента"
        className="scroll-mt-24 flex flex-col gap-2"
      >
        <SectionHeader title={`Выпуски ЦФА эмитента (${issuer.issues.length})`} />
        <IssuesTable
          items={issuer.issues}
          pageSize={15}
          hideIssuerColumn
          density="compact"
          emptyMessage="У эмитента нет выпусков ЦФА в базе."
        />
      </section>

      <div id="moex" className="scroll-mt-24 flex flex-col gap-5">
        <MoexGspreadPanel
          gspreadBps={issuer.moex_bond_gspread_bps}
          bondCount={issuer.moex_bond_count}
          clamped={issuer.moex_bond_gspread_clamped}
          updatedAt={issuer.moex_bond_updated_at}
          facts={dossier?.facts}
        />

        <section className="flex flex-col gap-2">
          <SectionHeader
            title={`Облигации на Мосбирже — бенчмарк доходности (${issuer.moex_bonds.length})`}
          />
          {issuer.moex_bonds.length === 0 ? (
            <div className="panel px-3.5 py-1">
              <InlineEmpty>
                Биржевых облигаций эмитента в базе нет: премия ЦФА к облигациям не рассчитывается.
              </InlineEmpty>
            </div>
          ) : (
            <div className="panel overflow-x-auto">
              <table className="w-full min-w-[640px] text-xs">
                <thead className="bg-surface-muted/70">
                  <tr className="text-left text-[11px] uppercase tracking-wide text-muted">
                    <th className="px-3 py-2 font-medium">SECID</th>
                    <th className="px-3 py-2 font-medium">Название</th>
                    <th className="px-3 py-2 text-right font-medium">YTM</th>
                    <th className="px-3 py-2 text-right font-medium">Погашение</th>
                    <th className="px-3 py-2 text-right font-medium">Ликвидность</th>
                    <th className="px-3 py-2 text-right font-medium">Обновлено</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {issuer.moex_bonds.map((bond) => {
                    const benchmarkFor = bond.benchmark_for ?? [];
                    const isBenchmark = benchmarkFor.length > 0;
                    const isOutlier = outlierSecids.has(bond.secid);
                    const isIlliquid = illiquidSecids.has(bond.secid);
                    return (
                      <tr
                        key={bond.secid}
                        className={`align-top transition-colors hover:bg-surface-hover/50 ${
                          isBenchmark
                            ? "border-l-2 border-l-risk-low bg-risk-low-bg/20"
                            : isOutlier
                              ? "border-l-2 border-l-risk-medium bg-risk-medium-bg/15"
                              : ""
                        }`}
                      >
                        <td className="px-3 py-2">
                          <div className="flex flex-col gap-1">
                            <span className="font-mono text-foreground">{bond.secid}</span>
                            {isBenchmark ? (
                              <span
                                className="w-fit rounded bg-risk-low-bg px-1.5 py-0.5 text-[10px] font-medium text-risk-low ring-1 ring-inset ring-risk-low/30"
                                title={`Бенчмарк для выпусков: ${benchmarkFor.join(", ")}`}
                              >
                                бенчмарк ЦФА
                              </span>
                            ) : null}
                            {isOutlier ? (
                              <span
                                className="w-fit rounded bg-risk-medium-bg px-1.5 py-0.5 text-[10px] font-medium text-risk-medium ring-1 ring-inset ring-risk-medium/30"
                                title="G-spread бумаги заметно выше медианы"
                              >
                                выброс спреда
                              </span>
                            ) : null}
                            {isIlliquid ? (
                              <span
                                className="w-fit rounded bg-surface-muted px-1.5 py-0.5 text-[10px] text-muted ring-1 ring-inset ring-line"
                                title="Мало сделок: доходность бумаги является ориентиром"
                              >
                                малоликвидна
                              </span>
                            ) : null}
                            {bond.is_traded ? null : (
                              <span className="w-fit rounded bg-surface-muted px-1.5 py-0.5 text-[10px] text-muted ring-1 ring-inset ring-line">
                                не торгуется
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="px-3 py-2 text-foreground">{bond.short_name}</td>
                        <td
                          className="tabular whitespace-nowrap px-3 py-2 text-right font-semibold text-foreground"
                          title={bond.ytm_percent == null ? "Доходность к погашению недоступна" : undefined}
                        >
                          {formatPercent(bond.ytm_percent)}
                        </td>
                        <td className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground">
                          {formatDate(bond.maturity_date)}
                        </td>
                        <td className="px-3 py-2 text-right text-[11px] text-muted">
                          <div className="flex flex-col items-end gap-0.5">
                            <span>{LIQUIDITY_LABELS[bond.liquidity_tier] ?? "—"}</span>
                            <span className="tabular whitespace-nowrap">
                              {formatMoneyCompact(bond.turnover_rub)}
                              {bond.num_trades === null || bond.num_trades === undefined
                                ? ""
                                : ` · ${bond.num_trades} сд.`}
                            </span>
                          </div>
                        </td>
                        <td className="tabular whitespace-nowrap px-3 py-2 text-right text-[11px] text-muted">
                          {formatDateTime(bond.updated_at)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>

      <div id="audit" className="scroll-mt-24">
        <IssuerAuditPanel
          issuerId={issuer.issuer_id}
          latestFinancialFetchedAt={latestFinancials?.fetched_at ?? null}
        />
      </div>
    </article>
  );
}
