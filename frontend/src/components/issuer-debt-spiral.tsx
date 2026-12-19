/**
 * Блок «Долговая спираль и нагрузка ЦФА»: объём активных выпусков и сигналы
 * детектора рефинансирования.
 *
 * Компонент презентационный: коды сигналов скрыты визуально и сохраняются в
 * `data-signal-code` и `title`.
 */

import { SeverityBadge } from "@/components/badges";
import { MetricCell, MetricStrip, SectionHeader } from "@/components/ui";
import type { DebtSpiral, RiskSeverity } from "@/lib/api";
import { formatMoney, formatMoneyCompact } from "@/lib/format";

const SEVERITY_BORDER: Record<RiskSeverity, string> = {
  high: "border-l-risk-high",
  medium: "border-l-risk-medium",
  low: "border-l-risk-low",
  info: "border-l-line-strong",
};

export function DebtSpiralPanel({ debtSpiral }: { debtSpiral: DebtSpiral }) {
  const signals = debtSpiral.signals ?? [];

  return (
    <section aria-label="Долговая спираль и нагрузка ЦФА" className="flex flex-col gap-2">
      <SectionHeader
        title="Долговая спираль и нагрузка ЦФА"
        meta={<span className="tabular">сигналов: {signals.length}</span>}
      />

      <div className="panel overflow-hidden">
        <MetricStrip className="grid-cols-1 sm:grid-cols-2">
          <MetricCell
            label="Заявленный объём активных ЦФА"
            value={formatMoneyCompact(debtSpiral.active_dfa_volume)}
            subline={formatMoney(debtSpiral.active_dfa_volume)}
          />
          <MetricCell
            label="Сигналы детектора"
            value={debtSpiral.has_signals ? "Обнаружены" : "Не обнаружены"}
            tone={debtSpiral.has_signals ? "medium" : "default"}
            subline="рефинансирование встык, серия выпусков, рост ставки, нагрузка к капиталу"
          />
        </MetricStrip>

        {debtSpiral.has_signals && signals.length > 0 ? (
          <ul className="divide-y divide-line border-t border-line">
            {signals.map((signal) => (
              <li
                key={signal.code}
                data-signal-code={signal.code}
                title={signal.code}
                className={`border-l-2 px-3.5 py-2.5 ${SEVERITY_BORDER[signal.severity ?? "info"]}`}
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <span className="text-xs font-medium text-foreground" title={signal.code}>
                    {signal.title}
                  </span>
                  <SeverityBadge severity={signal.severity} />
                </div>
                <p className="mt-0.5 text-xs leading-relaxed text-muted">{signal.detail}</p>
              </li>
            ))}
          </ul>
        ) : (
          <p className="border-t border-line border-l-2 border-l-risk-low bg-risk-low-bg/20 px-3.5 py-2.5 text-xs text-risk-low">
            Признаков долговой спирали по выпускам ЦФА не выявлено.
          </p>
        )}

        <p className="border-t border-line bg-surface-muted/25 px-3.5 py-2 text-[11px] text-muted">
          Объём — сумма непогашенных выпусков ЦФА в базе; сигналы сопоставляются с последним
          раскрытым годом отчётности.
        </p>
      </div>
    </section>
  );
}

export default DebtSpiralPanel;
