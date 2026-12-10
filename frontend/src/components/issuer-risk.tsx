/**
 * Блок «Риск-анализ» карточки эмитента: итоговый «светофор» и структурированные
 * факторы объяснимого скоринга (`code` / `severity` / `title` / `detail`).
 *
 * Компонент презентационный: уровень риска и сами факторы приходят из API
 * (результат доменного скоринга на БФО). UI только сортирует факторы по
 * серьёзности для читаемости и ничего не досчитывает.
 */

import { RiskBadge, SeverityBadge } from "@/components/badges";
import type { RiskFactor, RiskLevel, RiskSeverity } from "@/lib/api";
import { RISK_LEVEL_LABELS } from "@/lib/format";

/** Порядок вывода факторов: сначала самое серьёзное. */
const SEVERITY_RANK: Record<RiskSeverity, number> = {
  high: 0,
  medium: 1,
  low: 2,
  info: 3,
};

/** Рамка и фон карточки фактора по серьёзности. */
const SEVERITY_BOX: Record<RiskSeverity, string> = {
  high: "border-risk-high/40 bg-risk-high-bg/40",
  medium: "border-risk-medium/40 bg-risk-medium-bg/40",
  low: "border-risk-low/40 bg-risk-low-bg/40",
  info: "border-line bg-surface-muted/60",
};

function sortedFactors(factors: RiskFactor[]): RiskFactor[] {
  return [...factors].sort(
    (left, right) =>
      SEVERITY_RANK[left.severity ?? "info"] - SEVERITY_RANK[right.severity ?? "info"],
  );
}

export function RiskAnalysis({
  level,
  score,
  factors,
  reasons,
}: {
  level: RiskLevel;
  score: number;
  factors: RiskFactor[];
  reasons: string[];
}) {
  const ordered = sortedFactors(factors);

  return (
    <section
      aria-label="Риск-анализ эмитента"
      className="flex flex-col gap-3 rounded-lg border border-line bg-surface p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex flex-col gap-0.5">
          <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
            Факторы риска и светофор
          </h2>
          <p className="text-xs text-muted">
            Итоговый уровень: {RISK_LEVEL_LABELS[level].toLowerCase()} · риск-скоринг {score}/100
          </p>
        </div>
        <RiskBadge level={level} />
      </div>

      {ordered.length === 0 ? (
        reasons.length === 0 ? (
          <p className="text-sm text-muted">
            Существенных факторов риска по правилам скоринга не выявлено.
          </p>
        ) : (
          <ul className="flex flex-col gap-1.5 text-sm">
            {reasons.map((reason) => (
              <li key={reason} className="flex gap-2">
                <span aria-hidden="true" className="text-muted">
                  •
                </span>
                <span>{reason}</span>
              </li>
            ))}
          </ul>
        )
      ) : (
        <ul className="flex flex-col gap-2">
          {ordered.map((factor, index) => {
            const severity = factor.severity ?? "info";
            const title = factor.title ?? factor.text;
            return (
              <li
                key={`${factor.code ?? "factor"}-${index}`}
                className={`rounded-md border p-3 ${SEVERITY_BOX[severity]}`}
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="flex min-w-0 flex-col gap-0.5">
                    <span className="text-sm font-medium text-foreground">{title}</span>
                    {factor.code ? (
                      <span className="font-mono text-[11px] break-all text-muted">
                        {factor.code}
                      </span>
                    ) : null}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <SeverityBadge severity={factor.severity} />
                    {factor.points ? (
                      <span className="rounded bg-surface px-1.5 py-0.5 text-[11px] text-muted ring-1 ring-inset ring-line">
                        +{factor.points} баллов
                      </span>
                    ) : null}
                  </div>
                </div>
                {factor.detail ? (
                  <p className="mt-1 text-xs leading-relaxed text-muted">{factor.detail}</p>
                ) : (
                  <p className="mt-1 text-xs leading-relaxed text-muted">{factor.text}</p>
                )}
              </li>
            );
          })}
        </ul>
      )}

      <p className="text-xs text-muted">
        Пороговые правила и коды факторов описаны в <code>docs/domain-glossary.md</code>.
        Уровень риска пересчитывается на каждый запрос из актуальной отчётности ГИР БО.
      </p>
    </section>
  );
}

export default RiskAnalysis;
