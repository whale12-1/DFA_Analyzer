import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { RiskBadge } from "@/components/badges";
import { IssuesTable } from "@/components/issues-table";
import { MarketHeader } from "@/components/market-header";
import { fetchIssuer, type IssuerCardResponse } from "@/lib/api";
import {
  LIQUIDITY_LABELS,
  RISK_LEVEL_LABELS,
  formatDate,
  formatDateTime,
  formatMoney,
  formatMoneyCompact,
  formatPercent,
  formatoRatio,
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
    `Кредитный рейтинг: ${issuer.credit_rating ?? "нет"}. ` +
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

function formatRating(rating: string | null): string {
  return rating ?? "рейтинг не присвоен";
}

export default async function IssuerPage({ params }: PageProps) {
  const { inn } = await params;
  const issuer = await fetchIssuer(inn);
  if (issuer === null) {
    notFound();
  }

  const latestFinancials = issuer.financials.at(0);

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
              <span>Рейтинг: {formatRating(issuer.credit_rating)}</span>
            </div>
          </div>
          <div className="flex flex-col items-end gap-1">
            <RiskBadge level={issuer.risk_level} />
            <span className="text-xs text-muted">
              риск-скоринг: {issuer.risk_assessment.score}/100
            </span>
          </div>
        </div>

        {latestFinancials ? (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <div className="rounded-md bg-surface-muted p-3">
              <div className="text-xs text-muted">Выручка ({latestFinancials.year})</div>
              <div className="tabular text-base font-semibold">
                {formatMoneyCompact(latestFinancials.revenue)}
              </div>
            </div>
            <div className="rounded-md bg-surface-muted p-3">
              <div className="text-xs text-muted">Чистая прибыль</div>
              <div className="tabular text-base font-semibold">
                {formatMoneyCompact(latestFinancials.net_profit)}
              </div>
            </div>
            <div className="rounded-md bg-surface-muted p-3">
              <div className="text-xs text-muted">Долг / капитал</div>
              <div className="tabular text-base font-semibold">
                {formatoRatio(latestFinancials.debt_to_equity)}
              </div>
            </div>
            <div className="rounded-md bg-surface-muted p-3">
              <div className="text-xs text-muted">Рентабельность по ЧП</div>
              <div className="tabular text-base font-semibold">
                {formatoRatio(latestFinancials.net_margin_percent)}
              </div>
            </div>
          </div>
        ) : null}
      </header>

      <section className="grid gap-4 lg:grid-cols-2">
        <div className="rounded-lg border border-line bg-surface p-4">
          <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
            Факторы риска
          </h2>
          {issuer.risk_assessment.reasons.length === 0 ? (
            <p className="mt-2 text-sm text-muted">
              Существенных факторов риска по правилам скоринга не выявлено.
            </p>
          ) : (
            <ul className="mt-2 flex flex-col gap-1.5 text-sm">
              {issuer.risk_assessment.reasons.map((reason) => (
                <li key={reason} className="flex gap-2">
                  <span aria-hidden="true" className="text-muted">
                    •
                  </span>
                  <span>{reason}</span>
                </li>
              ))}
            </ul>
          )}
          <p className="mt-3 text-xs text-muted">
            Правила и пороги описаны в <code>docs/domain-glossary.md</code>. Уровень риска
            пересчитывается на каждый запрос из актуальных финансовых данных.
          </p>
        </div>

        <div className="rounded-lg border border-line bg-surface p-4">
          <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
            Финансовые показатели (ГИР БО)
          </h2>
          <div className="mt-2 overflow-x-auto">
            <table className="w-full min-w-[460px] text-sm">
              <thead>
                <tr className="text-left text-xs text-muted uppercase">
                  <th className="py-1 pr-3 font-semibold">Год</th>
                  <th className="py-1 pr-3 font-semibold">Выручка</th>
                  <th className="py-1 pr-3 font-semibold">ЧП</th>
                  <th className="py-1 pr-3 font-semibold">Долг</th>
                  <th className="py-1 pr-3 font-semibold">Капитал</th>
                  <th className="py-1 font-semibold">Иски</th>
                </tr>
              </thead>
              <tbody>
                {issuer.financials.map((item) => (
                  <tr key={item.year} className="border-t border-line">
                    <td className="tabular py-1.5 pr-3">{item.year}</td>
                    <td className="tabular py-1.5 pr-3">{formatMoney(item.revenue)}</td>
                    <td className="tabular py-1.5 pr-3">{formatMoney(item.net_profit)}</td>
                    <td className="tabular py-1.5 pr-3">{formatMoney(item.total_debt)}</td>
                    <td className="tabular py-1.5 pr-3">{formatMoney(item.equity)}</td>
                    <td className="tabular py-1.5">{formatMoney(item.active_lawsuits_sum)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </section>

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
