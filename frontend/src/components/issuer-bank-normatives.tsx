/**
 * Блок «Нормативы и отчётность Банка России» карточки эмитента.
 *
 * Показывает официальные срезы ЦБ РФ (формы 123 / 806 / 807 и нормативы
 * достаточности капитала Н1.0, Н1.1, Н1.2). Компонент строго презентационный:
 * значения приходят из API уже посчитанными, никаких оценок «проходит / не
 * проходит» в браузере не вычисляется.
 */

import { InlineEmpty, MetricCell, MetricStrip, SectionHeader } from "@/components/ui";
import type { IssuerBankMetrics } from "@/lib/api";
import {
  formatDate,
  formatDateTime,
  formatMoney,
  formatMoneyCompact,
  formatPercent,
  toNumber,
} from "@/lib/format";

/** Нейтральная визуальная шкала для отображения величины норматива (без оценки порогов). */
const NORMATIVE_BAR_MAX_PCT = 25;

const NORMATIVES_META: {
  key: "n1_0" | "n1_1" | "n1_2";
  label: string;
  hint: string;
}[] = [
  { key: "n1_0", label: "Н1.0", hint: "Достаточность собственных средств" },
  { key: "n1_1", label: "Н1.1", hint: "Достаточность базового капитала" },
  { key: "n1_2", label: "Н1.2", hint: "Достаточность основного капитала" },
];

function moneyTitle(value: string | null | undefined, emptyHint: string): string {
  return value === null || value === undefined ? emptyHint : formatMoney(value, true);
}

function NormativeCell({
  label,
  hint,
  value,
}: {
  label: string;
  hint: string;
  value: string | null | undefined;
}) {
  const numeric = toNumber(value);
  const widthPct =
    numeric === null ? 0 : Math.min(100, Math.max(0, (numeric / NORMATIVE_BAR_MAX_PCT) * 100));

  return (
    <div className="min-w-0 px-3.5 py-2.5">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-[11px] font-medium uppercase tracking-wide text-muted">{label}</span>
        <span
          className="tabular text-base font-semibold text-foreground"
          title={numeric === null ? `${hint}: значение не раскрыто в срезе Банка России` : hint}
        >
          {formatPercent(value)}
        </span>
      </div>
      <div
        className="mt-2 h-1 w-full overflow-hidden rounded-full bg-surface-muted"
        title={`Визуальная шкала 0–${NORMATIVE_BAR_MAX_PCT}% без оценки соответствия порогам`}
      >
        {numeric !== null ? (
          <div className="h-full rounded-full bg-muted/70" style={{ width: `${widthPct}%` }} />
        ) : null}
      </div>
      <div className="mt-1 truncate text-[11px] text-muted">{hint}</div>
    </div>
  );
}

export function IssuerBankNormativesPanel({
  issuerKind,
  bankMetrics,
}: {
  issuerKind: string | null | undefined;
  bankMetrics: IssuerBankMetrics[] | null | undefined;
}) {
  const items = bankMetrics ?? [];
  if (issuerKind !== "bank" && items.length === 0) {
    return null;
  }

  const latest = items[0] ?? null;

  return (
    <section
      aria-label="Нормативы и отчётность Банка России"
      className="flex flex-col gap-2"
    >
      <SectionHeader
        title="Нормативы и отчётность Банка России"
        meta={
          latest ? (
            <span className="tabular">
              Рег. № {latest.reg_number} · на {formatDate(latest.report_date)} · источник: ЦБ РФ
              {latest.fetched_at ? ` · ${formatDateTime(latest.fetched_at)}` : ""}
            </span>
          ) : (
            "источник: ЦБ РФ"
          )
        }
      />

      {!latest ? (
        <div className="panel px-3.5 py-1">
          <InlineEmpty>
            Срезы банковской отчётности Банка России (формы 123, 806, 807) и нормативы Н1.0–Н1.2
            для этого банка пока не загружены.
          </InlineEmpty>
        </div>
      ) : (
        <div className="panel overflow-hidden">
          <div className="grid grid-cols-1 divide-y divide-line sm:grid-cols-3 sm:divide-x sm:divide-y-0">
            {NORMATIVES_META.map((item) => (
              <NormativeCell
                key={item.key}
                label={item.label}
                hint={item.hint}
                value={latest[item.key]}
              />
            ))}
          </div>

          <MetricStrip className="grid-cols-2 border-t border-line sm:grid-cols-3 lg:grid-cols-5">
            <MetricCell
              label="Капитал (ф.123)"
              value={formatMoneyCompact(latest.capital_f123)}
              valueTitle={moneyTitle(latest.capital_f123, "Капитал (ф.123) не раскрыт в срезе ЦБ РФ")}
            />
            <MetricCell
              label="Активы (ф.806)"
              value={formatMoneyCompact(latest.total_assets_f806)}
              valueTitle={moneyTitle(
                latest.total_assets_f806,
                "Всего активов (ф.806) не раскрыто в срезе ЦБ РФ",
              )}
            />
            <MetricCell
              label="Обязательства (ф.806)"
              value={formatMoneyCompact(latest.total_liabilities_f806)}
              valueTitle={moneyTitle(
                latest.total_liabilities_f806,
                "Всего обязательств (ф.806) не раскрыто в срезе ЦБ РФ",
              )}
            />
            <MetricCell
              label="Собств. средства (ф.806)"
              value={formatMoneyCompact(latest.equity_f806)}
              valueTitle={moneyTitle(
                latest.equity_f806,
                "Источники собственных средств (ф.806) не раскрыты в срезе ЦБ РФ",
              )}
            />
            <MetricCell
              label="Прибыль (ф.807)"
              value={formatMoneyCompact(latest.net_profit_f807)}
              valueTitle={moneyTitle(
                latest.net_profit_f807,
                "Прибыль (убыток) за период (ф.807) не раскрыта в срезе ЦБ РФ",
              )}
            />
          </MetricStrip>

          {items.length > 1 ? (
            <div className="overflow-x-auto border-t border-line">
              <table className="w-full min-w-[720px] text-xs">
                <thead className="bg-surface-muted/70">
                  <tr className="text-left text-[11px] uppercase tracking-wide text-muted">
                    <th className="px-3 py-2 font-medium">Дата</th>
                    <th className="px-3 py-2 text-right font-medium">Н1.0</th>
                    <th className="px-3 py-2 text-right font-medium">Н1.1</th>
                    <th className="px-3 py-2 text-right font-medium">Н1.2</th>
                    <th className="px-3 py-2 text-right font-medium">Капитал ф.123</th>
                    <th className="px-3 py-2 text-right font-medium">Активы ф.806</th>
                    <th className="px-3 py-2 text-right font-medium">Обязательства ф.806</th>
                    <th className="px-3 py-2 text-right font-medium">Прибыль ф.807</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {items.map((row) => (
                    <tr
                      key={`${row.reg_number}-${row.report_date}`}
                      className="transition-colors hover:bg-surface-hover/50"
                    >
                      <td className="tabular whitespace-nowrap px-3 py-2 font-medium text-foreground">
                        {formatDate(row.report_date)}
                      </td>
                      <td
                        className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                        title={row.n1_0 == null ? "Не раскрыто в срезе ЦБ РФ" : undefined}
                      >
                        {formatPercent(row.n1_0)}
                      </td>
                      <td
                        className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                        title={row.n1_1 == null ? "Не раскрыто в срезе ЦБ РФ" : undefined}
                      >
                        {formatPercent(row.n1_1)}
                      </td>
                      <td
                        className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                        title={row.n1_2 == null ? "Не раскрыто в срезе ЦБ РФ" : undefined}
                      >
                        {formatPercent(row.n1_2)}
                      </td>
                      <td
                        className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                        title={moneyTitle(row.capital_f123, "Не раскрыто в срезе ЦБ РФ")}
                      >
                        {formatMoneyCompact(row.capital_f123)}
                      </td>
                      <td
                        className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                        title={moneyTitle(row.total_assets_f806, "Не раскрыто в срезе ЦБ РФ")}
                      >
                        {formatMoneyCompact(row.total_assets_f806)}
                      </td>
                      <td
                        className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                        title={moneyTitle(row.total_liabilities_f806, "Не раскрыто в срезе ЦБ РФ")}
                      >
                        {formatMoneyCompact(row.total_liabilities_f806)}
                      </td>
                      <td
                        className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground"
                        title={moneyTitle(row.net_profit_f807, "Не раскрыто в срезе ЦБ РФ")}
                      >
                        {formatMoneyCompact(row.net_profit_f807)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </div>
      )}
    </section>
  );
}

export default IssuerBankNormativesPanel;
