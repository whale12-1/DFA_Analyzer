/**
 * Финансовые блоки карточки эмитента: коэффициенты последнего раскрытого года
 * (`financial_ratios`) и таблица годовой бухотчётности ГИР БО (`financials[]`).
 *
 * Все значения приходят из API строками (Decimal → string). UI только форматирует
 * и раскрашивает: отсутствующее значение (`null`) показывается как `—`, никогда
 * не подменяется нулём или `0%`.
 */

import type { IssuerFinancialItem, IssuerFinancialRatios } from "@/lib/api";
import {
  financialSourceLabel,
  formatCoverage,
  formatDateTime,
  formatMoney,
  formatPercent,
  formatRatio,
  formatShare,
  toNumber,
} from "@/lib/format";

function Kpi({
  label,
  value,
  hint,
  toneClassName,
}: {
  label: string;
  value: string;
  hint?: string;
  toneClassName?: string;
}) {
  return (
    <div className="rounded-md bg-surface-muted p-3">
      <div className="text-xs text-muted">{label}</div>
      <div className={`tabular text-base font-semibold ${toneClassName ?? "text-foreground"}`}>
        {value}
      </div>
      {hint ? <div className="text-[11px] text-muted">{hint}</div> : null}
    </div>
  );
}

/** Динамика год к году: цвет и стрелка — только визуализация знака из API. */
function Yoy({ label, value }: { label: string; value: string | null | undefined }) {
  const parsed = toNumber(value);
  const tone =
    parsed === null || parsed === 0
      ? "text-foreground"
      : parsed > 0
        ? "text-risk-low"
        : "text-risk-high";
  const arrow = parsed === null || parsed === 0 ? "" : parsed > 0 ? "↑ " : "↓ ";

  return (
    <div className="rounded-md bg-surface-muted p-3">
      <div className="text-xs text-muted">{label}</div>
      <div className={`tabular text-base font-semibold ${tone}`}>
        {arrow}
        {formatPercent(value, true)}
      </div>
    </div>
  );
}

export function FinancialRatiosGrid({
  ratios,
}: {
  ratios: IssuerFinancialRatios | null | undefined;
}) {
  if (!ratios) {
    return (
      <section
        aria-label="Ключевые финансовые показатели"
        className="flex flex-col gap-2 rounded-xl border border-line bg-surface shadow-panel p-4"
      >
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Ключевые финансовые показатели
        </h2>
        <p className="rounded-md border border-dashed border-line bg-surface-muted px-4 py-6 text-sm text-muted">
          Коэффициенты не рассчитаны: годовая бухгалтерская отчётность в ГИР БО не
          опубликована или не раскрывается для этого типа эмитента (например, кредитные
          организации сдают отчётность по форме Банка России). Отсутствие БФО само по себе
          не является риском — смотрите факторы риска выше.
        </p>
      </section>
    );
  }

  const period = ratios.year ? `за ${ratios.year} год` : "последний раскрытый год";

  // Подсветка покрытия процентов: < 1.0x — стресс, < 1.5x — предупреждение.
  const coverage = toNumber(ratios.interest_coverage);
  const coverageTone =
    coverage === null
      ? undefined
      : coverage < 1
        ? "text-risk-high"
        : coverage < 1.5
          ? "text-risk-medium"
          : "text-foreground";

  return (
    <section
      aria-label="Ключевые финансовые показатели"
      className="flex flex-col gap-3 rounded-xl border border-line bg-surface shadow-panel p-4"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Ключевые финансовые показатели
        </h2>
        <span className="text-xs text-muted">
          {period} · раскрытых лет в базе: {ratios.years_available}
        </span>
      </div>

      {ratios.negative_equity ? (
        <p className="rounded-md border border-risk-high/40 bg-risk-high-bg px-3 py-2 text-sm font-medium text-risk-high">
          Отрицательный капитал: собственный капитал по последнему раскрытому году меньше
          или равен нулю — коэффициенты долга к капиталу не интерпретируются.
        </p>
      ) : null}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
        <Kpi label="Долг / капитал" value={formatRatio(ratios.debt_to_equity)} />
        <Kpi label="Долг / выручка" value={formatRatio(ratios.debt_to_revenue)} />
        <Kpi label="Покрытие деньгами" value={formatRatio(ratios.cash_to_short_term_debt)} />
        <Kpi label="Доля краткосрочного долга" value={formatShare(ratios.short_term_debt_share)} />
        <Kpi
          label="Покрытие процентов"
          value={formatCoverage(ratios.interest_coverage)}
          hint="EBIT / проценты к уплате"
          toneClassName={coverageTone}
        />
        <Kpi
          label="Дебиторка / выручка"
          value={formatShare(ratios.receivables_to_revenue)}
          hint="расчёты с покупателями"
        />
        <Kpi label="Чистая рентабельность" value={formatPercent(ratios.net_margin_percent)} />
      </div>

      <div className="grid gap-3 sm:grid-cols-3">
        <Yoy label="Динамика выручки, год к году" value={ratios.revenue_yoy_percent} />
        <Yoy label="Динамика чистой прибыли, год к году" value={ratios.net_profit_yoy_percent} />
        <Yoy label="Динамика дебиторки, год к году" value={ratios.receivables_yoy_percent} />
      </div>

      <p className="text-xs text-muted">
        Дебиторская задолженность — расчёты с покупателями (оборачиваемость), а не кредитный
        долг. Покрытие процентов ниже 1.5x — предупреждение, ниже 1.0x — стресс. Все
        коэффициенты считаются на backend в <code>Decimal</code> по последнему раскрытому году
        ГИР БО; <code>—</code> означает, что строка отчётности не раскрыта.
      </p>
    </section>
  );
}

export function FinancialsTable({ items }: { items: IssuerFinancialItem[] }) {
  return (
    <section
      aria-label="Годовая бухгалтерская отчётность (ГИР БО)"
      className="flex flex-col gap-2"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Годовая бухгалтерская отчётность (ГИР БО)
        </h2>
        <span className="text-xs text-muted">отчётных лет: {items.length}</span>
      </div>

      {items.length === 0 ? (
        <p className="rounded-xl border border-dashed border-line bg-surface px-4 py-6 text-sm text-muted">
          Отчётность не загружена: для этого эмитента в ГИР БО нет опубликованной БФО, либо
          синхронизация ещё не выполнялась (
          <code className="font-mono">./scripts/dev.ps1 sync-issuers</code>).
        </p>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-line bg-surface shadow-panel">
          <table className="w-full min-w-[980px] text-sm">
            <thead className="bg-surface-muted">
              <tr className="text-left text-xs text-muted uppercase">
                <th className="px-3 py-2 font-semibold">Год</th>
                <th className="px-3 py-2 text-right font-semibold">Выручка</th>
                <th className="px-3 py-2 text-right font-semibold">Чистая прибыль</th>
                <th className="px-3 py-2 text-right font-semibold">Совокупный долг</th>
                <th className="px-3 py-2 text-right font-semibold">Собственный капитал</th>
                <th className="px-3 py-2 text-right font-semibold">Денежные средства</th>
                <th className="px-3 py-2 text-right font-semibold">Активы</th>
                <th className="px-3 py-2 font-semibold">Источник</th>
                <th className="px-3 py-2 font-semibold">Обновлено</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.year} className="border-t border-line align-top transition-colors duration-150 hover:bg-surface-muted/40">
                  <td className="tabular px-3 py-2 font-semibold">{item.year}</td>
                  <td className="tabular whitespace-nowrap px-3 py-2 text-right">{formatMoney(item.revenue)}</td>
                  <td className="tabular whitespace-nowrap px-3 py-2 text-right">{formatMoney(item.net_profit)}</td>
                  <td className="px-3 py-2 text-right">
                    <div className="tabular whitespace-nowrap">{formatMoney(item.total_debt)}</div>
                    <div className="tabular whitespace-nowrap text-[11px] text-muted">
                      кратк. {formatMoney(item.short_term_debt)} · долгоср.{" "}
                      {formatMoney(item.long_term_debt)}
                    </div>
                  </td>
                  <td className="tabular whitespace-nowrap px-3 py-2 text-right">{formatMoney(item.equity)}</td>
                  <td className="tabular whitespace-nowrap px-3 py-2 text-right">{formatMoney(item.cash)}</td>
                  <td className="tabular whitespace-nowrap px-3 py-2 text-right">{formatMoney(item.total_assets)}</td>
                  <td className="px-3 py-2 text-xs text-muted">
                    {financialSourceLabel(item.source)}
                  </td>
                  <td className="tabular whitespace-nowrap px-3 py-2 text-xs text-muted">
                    {formatDateTime(item.fetched_at)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
