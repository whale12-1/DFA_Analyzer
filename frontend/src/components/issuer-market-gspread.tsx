/**
 * Блок «Рыночный G-spread облигаций (MOEX)» карточки эмитента.
 *
 * Медианный G-spread торгуемых биржевых облигаций эмитента к кривой ОФЗ.
 * Пороги подсветки: `< 600 б.п.` — нейтрально, `600–999` — предупреждение,
 * `≥ 1 000` — стресс.
 */

import { OfzClampedBadge } from "@/components/badges";
import { SectionHeader } from "@/components/ui";
import type { DossierFactItem } from "@/lib/api";
import { formatBpsValue, formatDateTime, toNumber } from "@/lib/format";

type Tone = "neutral" | "warning" | "stress" | "empty";

const TONE_BORDER: Record<Tone, string> = {
  neutral: "border-l-line-strong",
  warning: "border-l-risk-medium bg-risk-medium-bg/20",
  stress: "border-l-risk-high bg-risk-high-bg/20",
  empty: "border-l-line",
};

const TONE_VALUE: Record<Tone, string> = {
  neutral: "text-foreground",
  warning: "text-risk-medium",
  stress: "text-risk-high",
  empty: "text-muted",
};

export function gspreadTone(value: string | null | undefined): Tone {
  const parsed = toNumber(value);
  if (parsed === null) {
    return "empty";
  }
  if (parsed >= 1000) {
    return "stress";
  }
  if (parsed >= 600) {
    return "warning";
  }
  return "neutral";
}

export function MoexGspreadPanel({
  gspreadBps,
  bondCount,
  clamped,
  updatedAt,
  facts,
}: {
  gspreadBps: string | null | undefined;
  bondCount: number | null | undefined;
  clamped?: boolean | null;
  updatedAt: string | null | undefined;
  facts?: DossierFactItem[];
}) {
  const tone = gspreadTone(gspreadBps);
  const hasValue = toNumber(gspreadBps) !== null;
  const outliers = (facts ?? []).filter((fact) => fact.code === "moex_bond_spread_outlier");
  const illiquid = (facts ?? []).filter((fact) => fact.code === "moex_bond_low_liquidity");

  return (
    <section aria-label="Рыночный G-spread облигаций (MOEX)" className="flex flex-col gap-2">
      <SectionHeader
        title="Рыночный G-spread облигаций (MOEX)"
        meta={
          <span className="tabular">
            {hasValue && bondCount !== null && bondCount !== undefined
              ? `медиана по ${bondCount} торг. облигациям`
              : "сопоставимых облигаций нет"}
          </span>
        }
      />

      <div className="panel overflow-hidden">
        <div
          className={`flex flex-wrap items-end justify-between gap-3 border-l-2 px-3.5 py-3 ${TONE_BORDER[tone]}`}
        >
          <div className="flex flex-col gap-0.5">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-[11px] uppercase tracking-wide text-muted">
                G-spread к кривой ОФЗ
              </span>
              <OfzClampedBadge clamped={clamped} />
            </div>
            <span
              className={`tabular text-2xl font-semibold leading-tight ${TONE_VALUE[tone]}`}
              title={
                hasValue
                  ? "Медианный G-spread торгуемых биржевых облигаций эмитента к ОФЗ"
                  : "У эмитента нет торгуемых облигаций на Мосбирже для расчёта спреда"
              }
            >
              {formatBpsValue(gspreadBps)}
            </span>
          </div>
          <div className="flex flex-col items-end gap-0.5 text-[11px] text-muted">
            <span className="tabular">обновлено {formatDateTime(updatedAt)}</span>
            <span>пороги: 600 / 1 000 б.п.</span>
          </div>
        </div>

        {outliers.length > 0 || illiquid.length > 0 ? (
          <ul className="flex flex-col gap-1 border-t border-line px-3.5 py-2.5 text-[11px]">
            {outliers.map((fact) => (
              <li key={`out-${fact.code}-${fact.detail}`} className="flex gap-1.5 text-risk-medium">
                <span aria-hidden="true">▲</span>
                <span>
                  <span className="font-medium">выброс спреда:</span> {fact.detail}
                </span>
              </li>
            ))}
            {illiquid.map((fact) => (
              <li key={`ill-${fact.code}-${fact.detail}`} className="flex gap-1.5 text-muted">
                <span aria-hidden="true">·</span>
                <span>
                  <span className="font-medium">малоликвидная бумага:</span> {fact.detail}
                </span>
              </li>
            ))}
          </ul>
        ) : null}

        <p className="border-t border-line bg-surface-muted/25 px-3.5 py-2 text-[11px] text-muted">
          Медианный спред биржевых облигаций эмитента к ОФЗ: до 600 б.п. — нейтрально, 600–999 б.п. —
          предупреждение, от 1 000 б.п. — стресс.
        </p>
      </div>
    </section>
  );
}

export default MoexGspreadPanel;
