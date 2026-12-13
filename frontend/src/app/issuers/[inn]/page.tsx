import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { RatingBadge, RiskBadge } from "@/components/badges";
import { IssuesTable } from "@/components/issues-table";
import { IssuerAuditPanel } from "@/components/issuer-audit-panel";
import { DebtSpiralPanel } from "@/components/issuer-debt-spiral";
import { FinancialRatiosGrid, FinancialsTable } from "@/components/issuer-financials";
import { MoexGspreadPanel } from "@/components/issuer-market-gspread";
import { IssuerRatingsPanel } from "@/components/issuer-ratings";
import { RiskAnalysis } from "@/components/issuer-risk";
import { MarketHeader } from "@/components/market-header";
import { fetchIssuer, type IssuerCardResponse } from "@/lib/api";
import {
  LIQUIDITY_LABELS,
  RISK_LEVEL_LABELS,
  financialSourceLabel,
  formatDate,
  formatDateTime,
  formatMoneyCompact,
  formatPercent,
} from "@/lib/format";

export const dynamic = "force-dynamic";

type PageProps = {
  params: Promise<{ inn: string }>;
};

function issuerTitle(issuer: IssuerCardResponse): string {
  return `${issuer.short_name ?? issuer.name} — ЦФА, доходность и риск`;
}

/**
 * Серверная генерация мета-тегов: карточка эмитента должна быть проиндексирована
 * поисковиками и корректно разворачиваться в мессенджерах (OpenGraph).
 */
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

function formatRating(rating: string | null | undefined): string {
  return rating ?? "рейтинг не присвоен";
}

export default async function IssuerPage({ params }: PageProps) {
  const { inn } = await params;
  const issuer = await fetchIssuer(inn);
  if (issuer === null) {
    notFound();
  }

  const latestFinancials = issuer.financials.at(0);
  const riskFactors = issuer.risk_factors ?? [];
  const riskReasons = issuer.risk_reasons ?? issuer.risk_assessment.reasons;
  const ratings = issuer.ratings ?? [];
  // Группа качества для бейджа в шапке: берётся из уже готового `ratings[]`,
  // сравнение кодов — не расчёт, а поиск значения, пришедшего из API.
  const bestRatingItem = issuer.best_rating
    ? ratings.find((item) => !item.is_withdrawn && item.rating === issuer.best_rating)
    : undefined;

  return (
    <article className="flex flex-col gap-6">
      <nav className="text-xs text-muted">
        <Link href="/" className="hover:text-accent">
          Скринер ЦФА
        </Link>
        <span aria-hidden="true"> / </span>
        <span className="text-foreground">{issuer.short_name ?? issuer.name}</span>
      </nav>

      <MarketHeader />

      <header className="flex flex-col gap-3 rounded-lg border border-line bg-surface p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="flex flex-col gap-1">
            <h1 className="text-xl font-semibold tracking-tight">{issuer.name}</h1>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm text-muted">
              <span className="tabular">ИНН {issuer.inn}</span>
              {issuer.ogrn ? <span className="tabular">ОГРН {issuer.ogrn}</span> : null}
              <span>Рейтинг: {formatRating(issuer.best_rating ?? issuer.credit_rating)}</span>
            </div>
          </div>
          <div className="flex flex-col items-end gap-1">
            <div className="flex flex-wrap items-center justify-end gap-1.5">
              <RiskBadge level={issuer.risk_level} />
              {issuer.best_rating ? (
                <RatingBadge
                  rating={issuer.best_rating}
                  quality={bestRatingItem?.quality}
                  title={`Действующий кредитный рейтинг агентств: ${issuer.best_rating}`}
                />
              ) : null}
            </div>
            <span className="text-xs text-muted">
              риск-скоринг: {issuer.risk_assessment.score}/100
            </span>
          </div>
        </div>

        {latestFinancials ? (
          <p className="text-xs text-muted">
            Последняя отчётность: {financialSourceLabel(latestFinancials.source)} за{" "}
            {latestFinancials.year} · загружена {formatDateTime(latestFinancials.fetched_at)}
          </p>
        ) : (
          <p className="text-xs text-muted">
            Годовая бухгалтерская отчётность в ГИР БО не загружена.
          </p>
        )}
      </header>

      <IssuerRatingsPanel ratings={issuer.ratings} />

      <RiskAnalysis
        level={issuer.risk_level}
        score={issuer.risk_assessment.score}
        factors={riskFactors}
        reasons={riskReasons}
      />

      <MoexGspreadPanel
        gspreadBps={issuer.moex_bond_gspread_bps}
        bondCount={issuer.moex_bond_count}
        updatedAt={issuer.moex_bond_updated_at}
      />

      <DebtSpiralPanel debtSpiral={issuer.debt_spiral} />

      <FinancialRatiosGrid ratios={issuer.financial_ratios} />

      <FinancialsTable items={issuer.financials} />

      <IssuerAuditPanel issuerId={issuer.issuer_id} />

      <section className="flex flex-col gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Выпуски ЦФА эмитента ({issuer.issues.length})
        </h2>
        <IssuesTable items={issuer.issues} emptyMessage="У эмитента нет выпусков ЦФА в базе." />
      </section>

      <section className="flex flex-col gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Облигации на Мосбирже — бенчмарк доходности ({issuer.moex_bonds.length})
        </h2>
        {issuer.moex_bonds.length === 0 ? (
          <p className="rounded-lg border border-dashed border-line bg-surface px-4 py-6 text-sm text-muted">
            Биржевых облигаций эмитента в базе нет: премия ЦФА к облигациям не рассчитывается.
          </p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-line bg-surface">
            <table className="w-full min-w-[720px] text-sm">
              <thead className="bg-surface-muted">
                <tr className="text-left text-xs text-muted uppercase">
                  <th className="px-3 py-2 font-semibold">SECID</th>
                  <th className="px-3 py-2 font-semibold">Название</th>
                  <th className="px-3 py-2 font-semibold">YTM</th>
                  <th className="px-3 py-2 font-semibold">Погашение</th>
                  <th className="px-3 py-2 font-semibold">Ликвидность</th>
                  <th className="px-3 py-2 font-semibold">Обновлено</th>
                </tr>
              </thead>
              <tbody>
                {issuer.moex_bonds.map((bond) => {
                  const benchmarkFor = bond.benchmark_for ?? [];
                  const isBenchmark = benchmarkFor.length > 0;
                  return (
                    <tr
                      key={bond.secid}
                      className={`border-t border-line ${isBenchmark ? "bg-risk-low-bg/40" : ""}`}
                    >
                      <td className="px-3 py-2 align-top">
                        <div className="flex flex-col gap-1">
                          <span className="font-mono text-xs">{bond.secid}</span>
                          {isBenchmark ? (
                            <span
                              className="w-fit rounded bg-risk-low-bg px-1.5 py-0.5 text-[11px] font-medium text-risk-low ring-1 ring-inset ring-risk-low/30"
                              title={`Бенчмарк для выпусков: ${benchmarkFor.join(", ")}`}
                            >
                              бенчмарк ЦФА
                            </span>
                          ) : null}
                          {bond.is_traded ? null : (
                            <span className="w-fit rounded bg-surface-muted px-1.5 py-0.5 text-[11px] text-muted ring-1 ring-inset ring-line">
                              не торгуется
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="px-3 py-2 align-top">{bond.short_name}</td>
                      <td className="tabular px-3 py-2 align-top font-semibold">
                        {formatPercent(bond.ytm_percent)}
                      </td>
                      <td className="tabular px-3 py-2 align-top">
                        {formatDate(bond.maturity_date)}
                      </td>
                      <td className="px-3 py-2 align-top text-xs text-muted">
                        <div className="flex flex-col gap-0.5">
                          <span>{LIQUIDITY_LABELS[bond.liquidity_tier] ?? bond.liquidity_tier}</span>
                          <span className="tabular">
                            {formatMoneyCompact(bond.turnover_rub)}
                            {bond.num_trades === null || bond.num_trades === undefined
                              ? ""
                              : ` · ${bond.num_trades} сделок`}
                          </span>
                        </div>
                      </td>
                      <td className="tabular px-3 py-2 align-top text-xs text-muted">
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
    </article>
  );
}
