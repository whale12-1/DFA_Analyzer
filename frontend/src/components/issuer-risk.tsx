/**
 * Блок «Риск-анализ» карточки эмитента: итоговый «светофор» и плоский список
 * факторов объяснимого скоринга.
 *
 * Компонент презентационный: уровень риска, статус достаточности данных и
 * факторы приходят из API. Машинные коды факторов скрыты визуально и
 * сохраняются в `data-factor-code` и `title`.
 */

import { RiskBadge, RiskDataStatusBadge, SeverityBadge } from "@/components/badges";
import { InlineEmpty, SectionHeader } from "@/components/ui";
import type { RiskFactor, RiskLevel, RiskSeverity } from "@/lib/api";
import { formatFactorParams } from "@/lib/factor-params";
import { RISK_LEVEL_LABELS } from "@/lib/format";

const SEVERITY_RANK: Record<RiskSeverity, number> = {
  high: 0,
  medium: 1,
  low: 2,
  info: 3,
};

const SEVERITY_BORDER: Record<RiskSeverity, string> = {
  high: "border-l-risk-high",
  medium: "border-l-risk-medium",
  low: "border-l-risk-low",
  info: "border-l-line-strong",
};

function sortedFactors(factors: RiskFactor[]): RiskFactor[] {
  return [...factors].sort(
    (left, right) =>
      SEVERITY_RANK[left.severity ?? "info"] - SEVERITY_RANK[right.severity ?? "info"],
  );
}

function FactorParamList({ factor }: { factor: RiskFactor }) {
  const chips = formatFactorParams(factor.params);
  if (chips.length === 0) {
    return null;
  }
  return (
    <ul className="mt-1.5 flex flex-wrap gap-x-3 gap-y-0.5 text-[11px]" aria-label="Параметры фактора">
      {chips.map((chip) => (
        <li key={`${chip.key}-${chip.value}`} className="flex items-baseline gap-1 text-muted">
          <span>{chip.label}:</span>
          <span className="tabular font-medium text-foreground/90">{chip.value}</span>
        </li>
      ))}
    </ul>
  );
}

const SPIRAL_TOKEN_LABELS: Record<string, string> = {
  dfa_volume: "объём ЦФА",
  funding_cost: "стоимость фондирования",
  refinancing_pattern: "график рефинансирования",
};

function sanitizeFactorDetail(raw: string): string {
  return raw
    .replaceAll("dfa_volume", SPIRAL_TOKEN_LABELS.dfa_volume)
    .replaceAll("funding_cost", SPIRAL_TOKEN_LABELS.funding_cost)
    .replaceAll("refinancing_pattern", SPIRAL_TOKEN_LABELS.refinancing_pattern);
}

function FactorRow({ factor, muted = false }: { factor: RiskFactor; muted?: boolean }) {
  const severity = factor.severity ?? "info";
  const title = factor.title ?? factor.text;
  const accentBorder = muted ? "border-l-line" : SEVERITY_BORDER[severity];
  const detail = sanitizeFactorDetail(factor.detail ?? factor.text);

  return (
    <li
      data-factor-code={factor.code ?? undefined}
      title={factor.code ?? undefined}
      className={`border-l-2 px-3.5 py-2.5 ${accentBorder}`}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <span
          className={`min-w-0 text-xs font-medium ${muted ? "text-foreground/85" : "text-foreground"}`}
          title={factor.code ?? undefined}
        >
          {title}
        </span>
        <div className="flex shrink-0 items-center gap-1.5">
          <SeverityBadge severity={factor.severity} />
          {factor.points ? (
            <span className="tabular rounded bg-surface-muted px-1.5 py-0.5 text-[11px] text-muted ring-1 ring-inset ring-line">
              +{factor.points}
            </span>
          ) : null}
        </div>
      </div>
      <p className="mt-0.5 text-xs leading-relaxed text-muted">{detail}</p>
      <FactorParamList factor={factor} />
    </li>
  );
}

export function RiskAnalysis({
  level,
  score,
  factors,
  reasons,
  riskDataStatus,
}: {
  level: RiskLevel;
  score: number;
  factors: RiskFactor[];
  reasons: string[];
  riskDataStatus?: string | null;
}) {
  const ordered = sortedFactors(factors);
  const riskFactors = ordered.filter((factor) => {
    const severity = factor.severity ?? "info";
    return severity === "high" || severity === "medium";
  });
  const observations = ordered.filter((factor) => {
    const severity = factor.severity ?? "info";
    return severity === "low" || severity === "info";
  });

  return (
    <section aria-label="Риск-анализ эмитента" className="flex flex-col gap-2">
      <SectionHeader
        title="Факторы риска и светофор"
        meta={
          <div className="flex flex-wrap items-center gap-2">
            <span className="tabular">
              {RISK_LEVEL_LABELS[level]} · {score}/100
            </span>
            <RiskDataStatusBadge status={riskDataStatus} />
            <RiskBadge level={level} />
          </div>
        }
      />

      <div className="panel overflow-hidden">
        {ordered.length === 0 ? (
          reasons.length === 0 ? (
            <div className="px-3.5 py-1">
              <InlineEmpty>Существенных факторов риска по правилам скоринга не выявлено.</InlineEmpty>
            </div>
          ) : (
            <ul className="divide-y divide-line text-xs">
              {reasons.map((reason) => (
                <li key={reason} className="px-3.5 py-2.5 text-foreground">
                  {reason}
                </li>
              ))}
            </ul>
          )
        ) : (
          <>
            {riskFactors.length === 0 ? (
              <p className="border-l-2 border-l-risk-low bg-risk-low-bg/20 px-3.5 py-2.5 text-xs text-risk-low">
                Средних и высоких факторов риска нет — оценка опирается на справочные наблюдения.
              </p>
            ) : (
              <ul className="divide-y divide-line">
                {riskFactors.map((factor, index) => (
                  <FactorRow key={`${factor.code ?? "factor"}-${index}`} factor={factor} />
                ))}
              </ul>
            )}

            {observations.length > 0 ? (
              <details className="group border-t border-line">
                <summary className="flex cursor-pointer list-none items-center justify-between gap-2 bg-surface-muted/35 px-3.5 py-2 text-xs text-muted transition-colors hover:bg-surface-hover/50 hover:text-foreground">
                  <span className="flex items-center gap-1.5 font-medium">
                    <span className="text-[10px] transition-transform group-open:rotate-90">▸</span>
                    Справочные наблюдения ({observations.length})
                  </span>
                  <span className="hidden text-[11px] sm:inline">
                    регулярное фондирование и рыночный фон
                  </span>
                </summary>
                <ul className="divide-y divide-line border-t border-line">
                  {observations.map((factor, index) => (
                    <FactorRow
                      key={`${factor.code ?? "observation"}-${index}`}
                      factor={factor}
                      muted
                    />
                  ))}
                </ul>
              </details>
            ) : null}
          </>
        )}

        <p className="border-t border-line bg-surface-muted/25 px-3.5 py-2 text-[11px] text-muted">
          Уровень риска пересчитывается на сервере на основе отчётности, рейтингов, рыночных спредов
          и судебных сигналов.
        </p>
      </div>
    </section>
  );
}

export default RiskAnalysis;
