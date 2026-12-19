/**
 * Финансовые блоки карточки эмитента: коэффициенты последнего раскрытого года
 * (`financial_ratios`) и таблица годовой бухотчётности ГИР БО (`financials[]`).
 *
 * Все значения приходят из API строками. Отсутствующее значение (`null`)
 * показывается как `—` с подсказкой и никогда не подменяется нулём.
 */

import { InlineEmpty, SectionHeader } from "@/components/ui";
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

function RatioCell({
  label,
  value,
  hint,
  toneClassName,
  valueTitle,
}: {
  label: string;
  value: string;
  hint?: string;
  toneClassName?: string;
  valueTitle?: string;
}) {
  return (
    <div className="min-w-0 bg-surface px-3.5 py-2.5">
      <div className="truncate text-[11px] uppercase tracking-wide text-muted">{label}</div>
      <div
        className={`tabular mt-0.5 text-base font-semibold ${toneClassName ?? "text-foreground"}`}
        title={valueTitle}
      >
        {value}
      </div>
      {hint ? <div className="truncate text-[11px] text-muted">{hint}</div> : null}
    </div>
  );
}

function YoyCell({ label, value }: { label: string; value: string | null | undefined }) {
  const parsed = toNumber(value);
  const tone =
    parsed === null || parsed === 0
      ? "text-foreground"
      : parsed > 0
        ? "text-risk-low"
        : "text-risk-high";
  const arrow = parsed === null || parsed === 0 ? "" : parsed > 0 ? "↑ " : "↓ ";

  return (
    <div className="min-w-0 px-3.5 py-2.5">
      <div className="truncate text-[11px] uppercase tracking-wide text-muted">{label}</div>
      <div
        className={`tabular mt-0.5 text-base font-semibold ${tone}`}
        title={parsed === null ? "Недостаточно данных за предыдущий год для расчёта динамики" : undefined}
      >
        {arrow}
        {formatPercent(value, true)}
      </div>
    </div>
  );
}

export function FinancialRatiosGrid({
  ratios,
  hasBankMetrics = false,
  issuerKind,
}: {
  ratios: IssuerFinancialRatios | null | undefined;
  hasBankMetrics?: boolean;
  issuerKind?: string | null;
}) {
  const isBankWithCbr = issuerKind === "bank" || hasBankMetrics;

  if (!ratios) {
    return (
      <section aria-label="Ключевые финансовые показатели" className="flex flex-col gap-2">
        <SectionHeader title="Ключевые финансовые показатели" />
        <div className="panel px-3.5 py-1">
          <InlineEmpty>
            {isBankWithCbr
              ? "Кредитная организация сдаёт отчётность по форме Банка России — корпоративные коэффициенты ГИР БО не применимы (см. блок ЦБ РФ выше)."
              : "Коэффициенты не рассчитаны: годовая бухгалтерская отчётность в ГИР БО не опубликована или не раскрывается для этого типа эмитента."}
          </InlineEmpty>
        </div>
      </section>
    );
  }

  const period = ratios.year ? `за ${ratios.year} год` : "последний раскрытый год";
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
    <section aria-label="Ключевые финансовые показатели" className="flex flex-col gap-2">
      <SectionHeader
        title="Ключевые финансовые показатели"
        meta={
          <span className="tabular">
            {period} · лет в базе: {ratios.years_available}
          </span>
        }
      />

      <div className="panel overflow-hidden">
        {ratios.negative_equity ? (
          <p className="border-b border-line border-l-2 border-l-risk-high bg-risk-high-bg/60 px-3.5 py-2 text-xs font-medium text-risk-high">
            Отрицательный капитал: собственный капитал за последний год меньше или равен нулю —
            коэффициенты долга к капиталу не интерпретируются.
          </p>
        ) : null}

        <div className="grid grid-cols-2 gap-px bg-line sm:grid-cols-4">
          <RatioCell
            label="Долг / капитал"
            value={formatRatio(ratios.debt_to_equity)}
            valueTitle={ratios.debt_to_equity == null ? "Строка отчётности не раскрыта или капитал ≤ 0" : undefined}
          />
          <RatioCell
            label="Долг / выручка"
            value={formatRatio(ratios.debt_to_revenue)}
            valueTitle={ratios.debt_to_revenue == null ? "Строка отчётности не раскрыта" : undefined}
          />
          <RatioCell
            label="Покрытие деньгами"
            value={formatRatio(ratios.cash_to_short_term_debt)}
            valueTitle={ratios.cash_to_short_term_debt == null ? "Нет данных по краткосрочному долгу или деньгам" : undefined}
          />
          <RatioCell
            label="Доля краткоср. долга"
            value={formatShare(ratios.short_term_debt_share)}
            valueTitle={ratios.short_term_debt_share == null ? "Структура долга не раскрыта" : undefined}
          />
          <RatioCell
            label="Покрытие процентов"
            value={formatCoverage(ratios.interest_coverage)}
            hint="EBIT / проценты к уплате"
            toneClassName={coverageTone}
            valueTitle={ratios.interest_coverage == null ? "Проценты к уплате или EBIT не раскрыты" : undefined}
          />
          <RatioCell
            label="Дебиторка / выручка"
            value={formatShare(ratios.receivables_to_revenue)}
            hint="расчёты с покупателями"
            valueTitle={ratios.receivables_to_revenue == null ? "Строка дебиторской задолженности не раскрыта" : undefined}
          />
          <RatioCell
            label="Чистая рентабельность"
            value={formatPercent(ratios.net_margin_percent)}
            valueTitle={ratios.net_margin_percent == null ? "Прибыль или выручка не раскрыты" : undefined}
          />
          <div className="hidden bg-surface sm:block" aria-hidden="true" />
        </div>

        <div className="grid grid-cols-1 divide-y divide-line border-t border-line sm:grid-cols-3 sm:divide-x sm:divide-y-0">
          <YoyCell label="Динамика выручки г/г" value={ratios.revenue_yoy_percent} />
          <YoyCell label="Динамика чистой прибыли г/г" value={ratios.net_profit_yoy_percent} />
          <YoyCell label="Динамика дебиторки г/г" value={ratios.receivables_yoy_percent} />
        </div>

        <p className="border-t border-line bg-surface-muted/25 px-3.5 py-2 text-[11px] text-muted">
          Дебиторская задолженность — расчёты с покупателями (оборачиваемость), а не кредитный долг.
          Покрытие процентов ниже 1,5x — предупреждение, ниже 1,0x — стресс. Прочерк «—» означает,
          что строка не раскрыта в отчётности.
        </p>
      </div>
    </section>
  );
}

export function FinancialsTable({
  items,
  hasBankMetrics = false,
  issuerKind,
}: {
  items: IssuerFinancialItem[];
  hasBankMetrics?: boolean;
  issuerKind?: string | null;
}) {
  const isBankWithCbr = issuerKind === "bank" || hasBankMetrics;

  return (
    <section
      aria-label="Годовая бухгалтерская отчётность (ГИР БО)"
      className="flex flex-col gap-2"
    >
      <SectionHeader
        title="Годовая бухгалтерская отчётность (ГИР БО)"
        meta={<span className="tabular">отчётных лет: {items.length}</span>}
      />

      {items.length === 0 ? (
        <div className="panel px-3.5 py-1">
          <InlineEmpty>
            {isBankWithCbr
              ? "Бухгалтерская отчётность ГИР БО не применяется к банкам — формы 123, 806 и 807 приведены в блоке Банка России выше."
              : "Годовая бухгалтерская отчётность в ГИР БО не опубликована или ещё не загружена."}
          </InlineEmpty>
        </div>
      ) : (
        <div className="panel overflow-x-auto">
          <table className="w-full min-w-[880px] text-xs">
            <thead className="bg-surface-muted/70">
              <tr className="text-left text-[11px] uppercase tracking-wide text-muted">
                <th className="px-3 py-2 font-medium">Год</th>
                <th className="px-3 py-2 text-right font-medium">Выручка</th>
                <th className="px-3 py-2 text-right font-medium">Чистая прибыль</th>
                <th className="px-3 py-2 text-right font-medium">Совокупный долг</th>
                <th className="px-3 py-2 text-right font-medium">Капитал</th>
                <th className="px-3 py-2 text-right font-medium">Деньги</th>
                <th className="px-3 py-2 text-right font-medium">Активы</th>
                <th className="px-3 py-2 font-medium">Источник</th>
                <th className="px-3 py-2 text-right font-medium">Обновлено</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {items.map((item) => (
                <tr
                  key={item.year}
                  className="align-top transition-colors hover:bg-surface-hover/50"
                >
                  <td className="tabular px-3 py-2 font-semibold text-foreground">{item.year}</td>
                  <td
                    className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                    title={item.revenue == null ? "Строка не раскрыта в БФО" : undefined}
                  >
                    {formatMoney(item.revenue)}
                  </td>
                  <td
                    className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                    title={item.net_profit == null ? "Строка не раскрыта в БФО" : undefined}
                  >
                    {formatMoney(item.net_profit)}
                  </td>
                  <td className="px-3 py-2 text-right">
                    <div
                      className="tabular whitespace-nowrap text-foreground"
                      title={item.total_debt == null ? "Строка не раскрыта в БФО" : undefined}
                    >
                      {formatMoney(item.total_debt)}
                    </div>
                    <div className="tabular whitespace-nowrap text-[11px] text-muted">
                      кратк. {formatMoney(item.short_term_debt)} · долгоср.{" "}
                      {formatMoney(item.long_term_debt)}
                    </div>
                  </td>
                  <td
                    className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                    title={item.equity == null ? "Строка не раскрыта в БФО" : undefined}
                  >
                    {formatMoney(item.equity)}
                  </td>
                  <td
                    className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                    title={item.cash == null ? "Строка не раскрыта в БФО" : undefined}
                  >
                    {formatMoney(item.cash)}
                  </td>
                  <td
                    className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                    title={item.total_assets == null ? "Строка не раскрыта в БФО" : undefined}
                  >
                    {formatMoney(item.total_assets)}
                  </td>
                  <td className="whitespace-nowrap px-3 py-2 text-muted">
                    {financialSourceLabel(item.source)}
                  </td>
                  <td className="tabular whitespace-nowrap px-3 py-2 text-right text-muted">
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
