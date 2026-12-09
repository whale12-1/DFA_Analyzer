/**
 * Презентационные бейджи: уровень риска, тип купона, премия к облигации.
 * Никакой логики расчётов — только визуализация значений из API.
 */

import type { CouponType, ExtractionStatus, PremiumClass, RiskLevel } from "@/lib/api";
import { COUPON_TYPE_LABELS, EXTRACTION_STATUS_LABELS, PREMIUM_LABELS, RISK_LEVEL_LABELS, toNumber } from "@/lib/format";

const RISK_STYLES: Record<RiskLevel, string> = {
  low: "bg-risk-low-bg text-risk-low ring-risk-low/30",
  medium: "bg-risk-medium-bg text-risk-medium ring-risk-medium/30",
  high: "bg-risk-high-bg text-risk-high ring-risk-high/30",
};

export function RiskBadge({ level, compact = false }: { level: RiskLevel; compact?: boolean }) {
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-medium ring-1 ring-inset ${RISK_STYLES[level]}`}
      title={`Уровень риска: ${RISK_LEVEL_LABELS[level].toLowerCase()}`}
    >
      <span aria-hidden="true">●</span>
      {compact ? RISK_LEVEL_LABELS[level].slice(0, 1) : RISK_LEVEL_LABELS[level]}
    </span>
  );
}

const COUPON_STYLES: Record<CouponType, string> = {
  fixed: "bg-surface-muted text-foreground ring-line",
  floater: "bg-surface-muted text-foreground ring-line",
  discount: "bg-surface-muted text-foreground ring-line",
};

export function CouponBadge({ type }: { type: CouponType }) {
  return (
    <span
      className={`inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset ${COUPON_STYLES[type]}`}
    >
      {COUPON_TYPE_LABELS[type]}
    </span>
  );
}

/** Метка демонстрационных данных seed: их можно скрыть переключателем «Живые ОИС». */
export function DemoBadge() {
  return (
    <span
      className="rounded bg-surface-muted px-1.5 py-0.5 text-[11px] text-muted ring-1 ring-inset ring-line"
      title="Демонстрационные данные seed, а не живой выпуск ОИС"
    >
      Демо
    </span>
  );
}

/**
 * Статус разбора «Решения о выпуске»: у живых каталогов ОИС часть параметров
 * (номинал, ставка, график) есть только в PDF — такие выпуски честно помечаются.
 */
export function ExtractionBadge({ status }: { status: ExtractionStatus }) {
  if (status === "complete") {
    return null;
  }
  const label = status === "needs_extraction" ? "Ждёт разбора PDF" : "Ошибка разбора";
  return (
    <span
      className="rounded bg-risk-medium-bg px-1.5 py-0.5 text-[11px] text-risk-medium ring-1 ring-inset ring-risk-medium/30"
      title={`Статус данных: ${EXTRACTION_STATUS_LABELS[status] ?? status}`}
    >
      {label}
    </span>
  );
}

/**
 * Подсветка премии к доходности облигации эмитента на Мосбирже.
 * Положительная премия — зелёный, критическая — красный, отсутствие
 * бенчмарка — нейтральный.
 */
export function PremiumBadge({
  spreadBps,
  premiumClass,
}: {
  spreadBps: string | null | undefined;
  premiumClass: PremiumClass | null | undefined;
}) {
  const spread = toNumber(spreadBps);
  if (spread === null || premiumClass == null) {
    return <span className="text-xs text-muted">нет бенчмарка</span>;
  }

  const palette =
    premiumClass === "critical_premium"
      ? "bg-risk-high-bg text-risk-high ring-risk-high/30"
      : premiumClass === "negative_premium"
        ? "bg-risk-medium-bg text-risk-medium ring-risk-medium/30"
        : premiumClass === "high_premium"
          ? "bg-risk-low-bg text-risk-low ring-risk-low/40 font-semibold"
          : "bg-risk-low-bg text-risk-low ring-risk-low/20";

  const sign = spread > 0 ? "+" : "";
  return (
    <span
      className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-xs ring-1 ring-inset ${palette}`}
      title={PREMIUM_LABELS[premiumClass]}
    >
      {sign}
      {new Intl.NumberFormat("ru-RU").format(spread)} б.п.
    </span>
  );
}
