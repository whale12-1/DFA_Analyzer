/**
 * Блок «Долговая спираль и нагрузка ЦФА»: объём активных выпусков ЦФА и
 * сигналы доменного детектора рефинансирования (`debt_spiral`).
 *
 * Компонент презентационный: `active_dfa_volume`, `signals` и `has_signals`
 * приходят из API. UI не считает ни объём, ни пороги.
 */

import { SeverityBadge } from "@/components/badges";
import type { DebtSpiral, RiskSeverity } from "@/lib/api";
import { formatMoney, formatMoneyCompact } from "@/lib/format";

const SEVERITY_BOX: Record<RiskSeverity, string> = {
  high: "border-risk-high/40 bg-risk-high-bg/40",
  medium: "border-risk-medium/40 bg-risk-medium-bg/40",
  low: "border-risk-low/40 bg-risk-low-bg/40",
  info: "border-line bg-surface-muted/60",
};

export function DebtSpiralPanel({ debtSpiral }: { debtSpiral: DebtSpiral }) {
  const signals = debtSpiral.signals ?? [];

  return (
    <section
      aria-label="Долговая спираль и нагрузка ЦФА"
      className="flex flex-col gap-3 rounded-xl border border-line bg-surface shadow-panel p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Долговая спираль и нагрузка ЦФА
        </h2>
        <span className="text-xs text-muted">
          сигналов: {signals.length} · заявленный объём активных ЦФА
        </span>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <div className="rounded-md bg-surface-muted p-3">
          <div className="text-xs text-muted">Заявленный объём активных ЦФА</div>
          <div className="tabular text-base font-semibold text-foreground">
            {formatMoneyCompact(debtSpiral.active_dfa_volume)}
          </div>
          <div className="tabular text-xs text-muted">
            {formatMoney(debtSpiral.active_dfa_volume)}
          </div>
        </div>
        <div className="rounded-md bg-surface-muted p-3">
          <div className="text-xs text-muted">Сигналы детектора</div>
          <div className="text-base font-semibold text-foreground">
            {debtSpiral.has_signals ? "обнаружены" : "не обнаружены"}
          </div>
          <div className="text-xs text-muted">
            рефинансирование встык, серия выпусков, рост ставки, объём ЦФА к капиталу и выручке
          </div>
        </div>
      </div>

      {debtSpiral.has_signals && signals.length > 0 ? (
        <ul className="flex flex-col gap-2">
          {signals.map((signal) => (
            <li
              key={signal.code}
              className={`rounded-md border p-3 ${SEVERITY_BOX[signal.severity ?? "info"]}`}
            >
              <div className="flex flex-wrap items-start justify-between gap-2">
                <span className="text-sm font-medium text-foreground">{signal.title}</span>
                <SeverityBadge severity={signal.severity} />
              </div>
              <p className="mt-1 text-xs leading-relaxed text-muted">{signal.detail}</p>
              <span className="mt-1 block font-mono text-[11px] break-all text-muted">
                {signal.code}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="rounded-md border border-line bg-risk-low-bg/40 px-3 py-3 text-sm text-risk-low">
          Признаков долговой спирали по выпускам ЦФА не выявлено.
        </p>
      )}

      <p className="text-xs text-muted">
        Детектор работает только по выпускам ЦФА в базе: объём — сумма непогашенных
        выпусков, сигналы сравниваются с последним раскрытым годом отчётности.
      </p>
    </section>
  );
}

export default DebtSpiralPanel;
