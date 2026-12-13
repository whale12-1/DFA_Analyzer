/**
 * Блок «Рыночный G-spread облигаций (MOEX)» карточки эмитента.
 *
 * Медианный G-spread торгуемых биржевых облигаций эмитента к интерполированной
 * кривой ОФЗ — рыночный барометр риска, рассчитанный на backend
 * (`issuers.moex_bond_gspread_bps`). Компонент только раскрашивает значение по
 * порогам: `< 600 б.п.` — нейтрально, `600–999` — предупреждение,
 * `≥ 1000` — стресс. Отсутствие данных (`null`) — аккуратный прочерк, не ноль.
 */

import { formatBpsValue, formatDateTime, toNumber } from "@/lib/format";

type Tone = "neutral" | "warning" | "stress" | "empty";

const TONE_BOX: Record<Tone, string> = {
  neutral: "border-line bg-surface-muted/40",
  warning: "border-risk-medium/40 bg-risk-medium-bg/40",
  stress: "border-risk-high/40 bg-risk-high-bg/40",
  empty: "border-dashed border-line bg-surface-muted/30",
};

const TONE_VALUE: Record<Tone, string> = {
  neutral: "text-foreground",
  warning: "text-risk-medium",
  stress: "text-risk-high",
  empty: "text-muted",
};

/** Порог подсветки рыночного G-spread по значению в базисных пунктах. */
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
  updatedAt,
}: {
  gspreadBps: string | null | undefined;
  bondCount: number | null | undefined;
  updatedAt: string | null | undefined;
}) {
  const tone = gspreadTone(gspreadBps);
  const hasValue = toNumber(gspreadBps) !== null;

  return (
    <section
      aria-label="Рыночный G-spread облигаций (MOEX)"
      className="flex flex-col gap-3 rounded-lg border border-line bg-surface p-4"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Рыночный G-spread облигаций (MOEX)
        </h2>
        <span className="text-xs text-muted">
          {hasValue && bondCount !== null && bondCount !== undefined
            ? `медиана по ${bondCount} торгуемым облигациям`
            : "сопоставимых торгуемых облигаций нет"}
        </span>
      </div>

      <div className={`flex flex-wrap items-end justify-between gap-3 rounded-md border p-3 ${TONE_BOX[tone]}`}>
        <div className="flex flex-col gap-0.5">
          <span className="text-xs text-muted">G-spread к кривой ОФЗ</span>
          <span className={`tabular text-2xl font-semibold ${TONE_VALUE[tone]}`}>
            {formatBpsValue(gspreadBps)}
          </span>
        </div>
        <div className="flex flex-col items-end gap-0.5 text-xs text-muted">
          <span>обновлено {formatDateTime(updatedAt)}</span>
          <span>порог: 600 / 1000 б.п.</span>
        </div>
      </div>

      <p className="text-xs text-muted">
        Медианный спред биржевых облигаций эмитента к ОФЗ. {"<"} 600 б.п. — нейтрально,
        600–999 б.п. — предупреждение, ≥ 1000 б.п. — стресс. Значение считается на
        backend; UI только подсвечивает порог.
      </p>
    </section>
  );
}

export default MoexGspreadPanel;
