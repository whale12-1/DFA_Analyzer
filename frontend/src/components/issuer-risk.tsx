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
import { formatFactorParams } from "@/lib/factor-params";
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
  low: "border-line bg-surface-muted/50",
  info: "border-line bg-surface-muted/40",
};

function sortedFactors(factors: RiskFactor[]): RiskFactor[] {
  return [...factors].sort(
    (left, right) =>
      SEVERITY_RANK[left.severity ?? "info"] - SEVERITY_RANK[right.severity ?? "info"],
  );
}

/** Читаемые чипы `params`: разрыв дней, ставка «было → стало», спред и т. п. */
function FactorParamChips({ factor }: { factor: RiskFactor }) {
  const chips = formatFactorParams(factor.params);
  if (chips.length === 0) {
    return null;
  }
  return (
    <ul className="mt-2 flex flex-wrap gap-1.5" aria-label="Параметры фактора">
      {chips.map((chip) => (
        <li
          key={`${chip.key}-${chip.value}`}
          className="flex items-baseline gap-1 rounded border border-line bg-surface px-2 py-0.5 text-[11px] text-muted"
        >
          <span>{chip.label}:</span>
          <span className="tabular font-medium text-foreground">{chip.value}</span>
        </li>
      ))}
    </ul>
  );
}

function FactorItem({ factor, muted = false }: { factor: RiskFactor; muted?: boolean }) {
  const severity = factor.severity ?? "info";
  const title = factor.title ?? factor.text;
  return (
    <li className={`rounded-md border p-3 ${muted ? SEVERITY_BOX.info : SEVERITY_BOX[severity]}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex min-w-0 flex-col gap-0.5">
          <span
            className={`text-sm font-medium ${muted ? "text-foreground/80" : "text-foreground"}`}
          >
            {title}
          </span>
          {factor.code ? (
            <span className="font-mono text-[11px] break-all text-muted">{factor.code}</span>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <SeverityBadge severity={factor.severity} />
          {factor.points ? (
            <span className="tabular rounded bg-surface px-1.5 py-0.5 text-[11px] text-muted ring-1 ring-inset ring-line">
              +{factor.points} баллов
            </span>
          ) : null}
        </div>
      </div>
      <p className="mt-1 text-xs leading-relaxed text-muted">{factor.detail ?? factor.text}</p>
      <FactorParamChips factor={factor} />
    </li>
  );
}

/** Коды ожидаемого нераскрытия в ГИР БО (банки/SPV): спокойный нейтральный статус. */
const EXPECTED_NON_DISCLOSURE_CODES = new Set<string>([
  "financials_not_disclosed_bank",
  "financials_not_applicable_bank",
  "financials_not_disclosed_spv",
]);

/** Коды пробелов данных, на которые стоит обратить внимание (янтарный статус). */
const DATA_GAP_WARNING_CODES = new Set<string>([
  "data_gap",
  "financials_missing",
  "financials_not_disclosed_public",
  "credit_rating_missing",
]);

interface DataCompletenessIndicator {
  label: string;
  title: string;
  tone: "neutral" | "warning";
}

/**
 * Компактный презентационный индикатор полноты данных строго по кодам факторов,
 * пришедших из API (`risk_factors`). Не пересчитывает риск-скоринг.
 */
function dataCompletenessFromFactors(factors: RiskFactor[]): DataCompletenessIndicator | null {
  const warningGaps = factors.filter(
    (factor) => factor.code && DATA_GAP_WARNING_CODES.has(factor.code),
  );
  const expectedNonDisclosure = factors.filter(
    (factor) => factor.code && EXPECTED_NON_DISCLOSURE_CODES.has(factor.code),
  );
  if (warningGaps.length > 0) {
    return {
      label: "Неполные данные",
      title: warningGaps.map((factor) => factor.title ?? factor.text).join("; "),
      tone: "warning",
    };
  }
  if (expectedNonDisclosure.length > 0) {
    return {
      label: "Без ГИР БО (норма)",
      title: expectedNonDisclosure
        .map((factor) => factor.detail ?? factor.title ?? factor.text)
        .join("; "),
      tone: "neutral",
    };
  }
  return null;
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
  const completeness = dataCompletenessFromFactors(ordered);
  const riskFactors = ordered.filter((factor) => {
    const severity = factor.severity ?? "info";
    return severity === "high" || severity === "medium";
  });
  const observations = ordered.filter((factor) => {
    const severity = factor.severity ?? "info";
    return severity === "low" || severity === "info";
  });

  return (
    <section
      aria-label="Риск-анализ эмитента"
      className="flex flex-col gap-3 rounded-xl border border-line bg-surface shadow-panel p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex flex-col gap-0.5">
          <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
            Факторы риска и светофор
          </h2>
          <p className="text-xs text-muted">
            Итоговый уровень: {RISK_LEVEL_LABELS[level].toLowerCase()} · риск-скоринг{" "}
            <span className="tabular">{score}/100</span>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {completeness ? (
            <span
              className={`inline-flex items-center whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset ${
                completeness.tone === "warning"
                  ? "bg-risk-medium-bg text-risk-medium ring-risk-medium/30"
                  : "bg-surface-muted text-muted ring-line"
              }`}
              title={completeness.title}
            >
              {completeness.label}
            </span>
          ) : null}
          <RiskBadge level={level} />
        </div>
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
        <>
          <div className="flex flex-col gap-2">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <h3 className="text-xs font-semibold tracking-wide text-muted uppercase">
                Факторы риска: средние и высокие ({riskFactors.length})
              </h3>
              <span className="text-[11px] text-muted">влияют на итоговый уровень</span>
            </div>
            {riskFactors.length === 0 ? (
              <p className="rounded-md border border-dashed border-risk-low/40 bg-risk-low-bg/30 px-3 py-2 text-xs text-risk-low">
                Средних и высоких факторов риска нет — «светофор» держится на справочных
                наблюдениях ниже.
              </p>
            ) : (
              <ul className="flex flex-col gap-2">
                {riskFactors.map((factor, index) => (
                  <FactorItem key={`${factor.code ?? "factor"}-${index}`} factor={factor} />
                ))}
              </ul>
            )}
          </div>

          {observations.length > 0 ? (
            <div className="flex flex-col gap-2 rounded-md border border-dashed border-line bg-surface-muted/30 p-3">
              <div className="flex flex-wrap items-baseline justify-between gap-2">
                <h3 className="text-xs font-semibold tracking-wide text-muted uppercase">
                  Справочные наблюдения ({observations.length})
                </h3>
                <span className="text-[11px] text-muted">
                  не поднимают уровень: регулярное фондирование и рыночный фон
                </span>
              </div>
              <ul className="flex flex-col gap-2">
                {observations.map((factor, index) => (
                  <FactorItem
                    key={`${factor.code ?? "observation"}-${index}`}
                    factor={factor}
                    muted
                  />
                ))}
              </ul>
            </div>
          ) : null}
        </>
      )}

      <p className="text-xs text-muted">
        Пороговые правила и коды факторов описаны в <code>docs/domain-glossary.md</code>.
        Уровень риска пересчитывается на каждый запрос из актуальной отчётности ГИР БО.
      </p>
    </section>
  );
}

export default RiskAnalysis;
