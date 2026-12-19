/**
 * Презентационные бейджи: уровень риска, тип купона, премия к облигации.
 * Никакой логики расчётов — только визуализация значений из API.
 */

import type {
  CouponType,
  DocumentUnavailableReason,
  ExtractionStatus,
  InstrumentKind,
  KeyRateSource,
  MetricsSkipReason,
  PremiumClass,
  RatingQuality,
  RiskLevel,
  RiskSeverity,
} from "@/lib/api";
import {
  COUPON_TYPE_LABELS,
  EXTRACTION_STATUS_LABELS,
  PREMIUM_LABELS,
  RATING_QUALITY_LABELS,
  RISK_LEVEL_LABELS,
  RISK_SEVERITY_LABELS,
  documentUnavailableReasonHint,
  documentUnavailableReasonLabel,
  instrumentKindHint,
  instrumentKindLabel,
  issuerKindLabel,
  keyRateSourceHint,
  keyRateSourceLabel,
  metricsSkipReasonHint,
  metricsSkipReasonLabel,
  oisShortLabel,
  riskDataStatusHint,
  riskDataStatusLabel,
  toNumber,
} from "@/lib/format";

const RISK_STYLES: Record<RiskLevel, string> = {
  low: "bg-risk-low-bg text-risk-low ring-risk-low/30",
  medium: "bg-risk-medium-bg text-risk-medium ring-risk-medium/30",
  high: "bg-risk-high-bg text-risk-high ring-risk-high/30",
};

export function RiskBadge({ level, compact = false }: { level: RiskLevel; compact?: boolean }) {
  return (
    <span
      className={`inline-flex whitespace-nowrap items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium ${RISK_STYLES[level]}`}
      title={`Уровень риска: ${RISK_LEVEL_LABELS[level].toLowerCase()}`}
    >
      <span aria-hidden="true" className="text-[9px] leading-none">●</span>
      {compact ? RISK_LEVEL_LABELS[level].slice(0, 1) : RISK_LEVEL_LABELS[level]}
    </span>
  );
}

/** Палитра бейджа рейтинга по группе качества (`quality` из API). */
const RATING_QUALITY_STYLES: Record<RatingQuality, string> = {
  investment_prime: "bg-risk-low-bg text-risk-low ring-risk-low/40",
  investment_mid: "bg-surface-muted text-accent ring-accent/30",
  speculative: "bg-risk-medium-bg text-risk-medium ring-risk-medium/40",
  distressed: "bg-risk-high-bg text-risk-high ring-risk-high/40",
};

/** Нейтральная палитра: группа качества неизвестна (например, `quality = null`). */
const RATING_NEUTRAL_STYLES = "bg-surface-muted text-foreground ring-line";

/** Отозванный рейтинг — приглушённый и зачёркнутый: он не действующий. */
const RATING_WITHDRAWN_STYLES = "bg-surface-muted text-muted ring-line";

/**
 * Компактный бейдж кредитного рейтинга агентства (`AAA(RU)`, `ruAAA`).
 *
 * Раскраска — по группе качества из API (`investment_prime` — зелёный,
 * `investment_mid` — нейтрально-синий, `speculative` — янтарный,
 * `distressed` — красный). Код рейтинга выводится как есть: шкалы АКРА и
 * Эксперт РА не переводятся друг в друга, а сравнение — только по грейду
 * (`domain/ratings.py`). `withdrawn` показывает отозванный рейтинг приглушённо.
 */
export function RatingBadge({
  rating,
  quality,
  withdrawn = false,
  title,
}: {
  rating: string | null | undefined;
  quality?: RatingQuality | null;
  withdrawn?: boolean;
  title?: string;
}) {
  if (!rating) {
    return null;
  }

  const palette = withdrawn
    ? RATING_WITHDRAWN_STYLES
    : quality
      ? RATING_QUALITY_STYLES[quality]
      : RATING_NEUTRAL_STYLES;
  const hint =
    title ??
    (withdrawn
      ? `Кредитный рейтинг ${rating} отозван — не является действующим`
      : quality
        ? `Кредитный рейтинг: ${rating} · ${RATING_QUALITY_LABELS[quality].toLowerCase()}`
        : `Кредитный рейтинг: ${rating}`);

  return (
    <span
      className={`inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset ${palette}`}
      title={hint}
    >
      <span className={withdrawn ? "line-through decoration-1" : undefined}>{rating}</span>
      {withdrawn && rating.trim().toLowerCase() !== "отозван" ? (
        <span className="text-[10px]">Отозван</span>
      ) : null}
    </span>
  );
}

const SEVERITY_STYLES: Record<RiskSeverity, string> = {
  high: "bg-risk-high-bg text-risk-high ring-risk-high/30",
  medium: "bg-risk-medium-bg text-risk-medium ring-risk-medium/30",
  low: "bg-risk-low-bg text-risk-low ring-risk-low/30",
  info: "bg-surface-muted text-muted ring-line",
};

/**
 * Серьёзность отдельного фактора риска: `high` — красный, `medium` — янтарный,
 * `low` — зелёный, `info` — нейтральный. Это подпись фактора, а не итоговый
 * уровень эмитента (для него — `RiskBadge`).
 */
export function SeverityBadge({ severity }: { severity: RiskSeverity | null | undefined }) {
  if (!severity) {
    return null;
  }
  return (
    <span
      className={`inline-flex items-center rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset ${SEVERITY_STYLES[severity]}`}
      title={`Серьёзность фактора: ${RISK_SEVERITY_LABELS[severity].toLowerCase()}`}
    >
      {RISK_SEVERITY_LABELS[severity]}
    </span>
  );
}

export function CouponBadge({ type }: { type: CouponType }) {
  return (
    <span className="inline-flex whitespace-nowrap items-center text-[11px] font-normal text-muted">
      {COUPON_TYPE_LABELS[type]}
    </span>
  );
}

/** Метка демонстрационных данных seed: их можно скрыть переключателем «Живые ОИС». */
export function DemoBadge() {
  return (
    <span
      className="inline-flex whitespace-nowrap rounded bg-surface-muted px-1.5 py-0.5 text-[11px] text-muted ring-1 ring-inset ring-line"
      title="Демонстрационные данные seed, а не живой выпуск ОИС"
    >
      Демо
    </span>
  );
}

/**
 * Спокойный серый бейдж погашенного выпуска: дата погашения уже прошла.
 * `is_matured` считается на backend — UI даты не сравнивает.
 */
export function MaturedBadge() {
  return (
    <span
      className="inline-flex whitespace-nowrap rounded bg-surface-muted px-1.5 py-0.5 text-[11px] text-muted ring-1 ring-inset ring-line"
      title="Выпуск погашен: дата погашения в прошлом"
    >
      Погашен
    </span>
  );
}

/**
 * Статус разбора «Решения о выпуске»: у живых каталогов ОИС часть параметров
 * (номинал, ставка, график) есть только в PDF — такие выпуски честно помечаются.
 * `needs_review` — параметры извлечены, но валидатор нашёл противоречия.
 */
export function ExtractionBadge({ status }: { status: ExtractionStatus }) {
  if (status === "complete") {
    return null;
  }
  const label =
    status === "needs_extraction"
      ? "Ждёт разбора PDF"
      : status === "needs_review"
        ? "На проверке"
        : "Ошибка разбора";
  return (
    <span
      className="inline-flex whitespace-nowrap rounded bg-risk-medium-bg px-1.5 py-0.5 text-[11px] text-risk-medium ring-1 ring-inset ring-risk-medium/30"
      title={`Статус данных: ${EXTRACTION_STATUS_LABELS[status] ?? status}`}
    >
      {label}
    </span>
  );
}

/**
 * Компактные индикаторы юридических оговорок для скринера.
 * `has_*` приходит из API (`has_call_option` / `has_put_option` / `has_collateral`):
 * `null` означает «в решении о выпуске не упомянуто» и не показывается.
 */
export function LegalFlags({
  hasCallOption,
  hasPutOption,
  hasCollateral,
}: {
  hasCallOption: boolean;
  hasPutOption: boolean | null | undefined;
  hasCollateral: boolean | null | undefined;
}) {
  const flags: { key: string; label: string; title: string; className: string }[] = [];
  if (hasCallOption) {
    flags.push({
      key: "call",
      label: "Call",
      title: "Досрочный выкуп/погашение по инициативе эмитента",
      className: "bg-risk-medium-bg text-risk-medium ring-risk-medium/30",
    });
  }
  if (hasPutOption) {
    flags.push({
      key: "put",
      label: "Put",
      title: "Досрочное погашение по требованию владельца",
      className: "bg-surface-muted text-foreground ring-line",
    });
  }
  if (hasCollateral) {
    flags.push({
      key: "collateral",
      label: "Обеспечение",
      title: "Выпуск обеспечен залогом или поручительством",
      className: "bg-risk-low-bg text-risk-low ring-risk-low/30",
    });
  }
  if (flags.length === 0) {
    return null;
  }
  return (
    <span className="flex flex-wrap items-center gap-1">
      {flags.map((flag) => (
        <span
          key={flag.key}
          title={flag.title}
          className={`inline-flex whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] ring-1 ring-inset ${flag.className}`}
        >
          {flag.label}
        </span>
      ))}
    </span>
  );
}

/**
 * Компактный бейдж площадки ОИС с коротким читаемым названием
 * (`«Сбер (Цифровые активы)»` → `«Сбер»`). Полное имя — в `title`.
 * `whitespace-nowrap` не даёт длинному названию переноситься на три строки.
 */
export function OisBadge({ name }: { name: string | null | undefined }) {
  const label = oisShortLabel(name);
  return (
    <span
      className="inline-flex items-center whitespace-nowrap text-[11px] text-muted"
      title={name ?? undefined}
    >
      {label}
    </span>
  );
}

/**
 * Подсветка премии к доходности облигации эмитента на Мосбирже.
 * Положительная премия — зелёный текст, критическая — красный, отсутствие
 * бенчмарка — чистый «—» с подсказкой в `title`.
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
    return (
      <span
        className="tabular text-xs text-muted"
        title="У эмитента нет торгуемых облигаций на Мосбирже для сравнения"
      >
        —
      </span>
    );
  }

  const palette =
    premiumClass === "critical_premium"
      ? "text-risk-high font-medium"
      : premiumClass === "negative_premium"
        ? "text-risk-medium font-medium"
        : premiumClass === "high_premium"
          ? "text-risk-low font-semibold"
          : "text-risk-low font-medium";

  const sign = spread > 0 ? "+" : "";
  return (
    <span
      className={`tabular inline-flex whitespace-nowrap items-center text-xs ${palette}`}
      title={PREMIUM_LABELS[premiumClass]}
    >
      {sign}
      {new Intl.NumberFormat("ru-RU").format(spread)} б.п.
    </span>
  );
}

/** Причины пропуска метрик, требующие внимания (янтарный/warning); остальные — спокойный нейтральный тон. */
const WARNING_METRICS_SKIP_REASONS = new Set<string>([
  "needs_extraction",
  "needs_review",
  "incomplete_data",
  "failed",
  "calculation_error",
]);

/**
 * Компактный бейдж причины отсутствия или неполноты метрик (`metrics_skip_reason`).
 * Объективные причины (`matured`, `document_unavailable`, `non_debt_instrument`,
 * `missing_ofz_curve`, `missing_benchmark`) — спокойный нейтральный тон, без красной паники.
 */
export function MetricsSkipBadge({
  reason,
}: {
  reason: MetricsSkipReason | string | null | undefined;
}) {
  if (!reason) {
    return null;
  }
  const isWarning = WARNING_METRICS_SKIP_REASONS.has(reason);
  const palette = isWarning
    ? "bg-risk-medium-bg text-risk-medium ring-risk-medium/30"
    : "bg-surface-muted text-muted ring-line";
  return (
    <span
      className={`inline-flex items-center whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset ${palette}`}
      title={metricsSkipReasonHint(reason)}
    >
      {metricsSkipReasonLabel(reason)}
    </span>
  );
}

/**
 * Спокойный нейтральный бейдж причины недоступности текста «Решения о выпуске»
 * (`document_unavailable_reason`). Показывается всегда, когда причина заполнена —
 * в том числе рядом со ссылкой на файл, если сам скан/файл сохранён (`has_document === true`).
 */
export function DocumentUnavailableBadge({
  reason,
}: {
  reason: DocumentUnavailableReason | string | null | undefined;
}) {
  if (!reason) {
    return null;
  }
  return (
    <span
      className="inline-flex items-center whitespace-nowrap rounded bg-surface-muted px-1.5 py-0.5 text-[11px] font-medium text-muted ring-1 ring-inset ring-line"
      title={documentUnavailableReasonHint(reason)}
    >
      {documentUnavailableReasonLabel(reason)}
    </span>
  );
}

/** Компактный нейтральный бейдж экономического типа инструмента ЦФА (`instrument_kind`). */
export function InstrumentKindBadge({
  kind,
}: {
  kind: InstrumentKind | string | null | undefined;
}) {
  if (!kind) {
    return null;
  }
  return (
    <span
      className="inline-flex items-center whitespace-nowrap rounded bg-surface-muted px-1.5 py-0.5 text-[11px] font-medium text-muted ring-1 ring-inset ring-line"
      title={instrumentKindHint(kind)}
    >
      {instrumentKindLabel(kind)}
    </span>
  );
}

/**
 * Янтарный индикатор приблизительного G-spread: срок бумаги вышел за диапазон
 * теноров кривой ОФЗ, доходность взята по краю кривой (`ofz_curve_clamped` /
 * `moex_bond_gspread_clamped`).
 */
export function OfzClampedBadge({
  clamped,
  compact = false,
}: {
  clamped: boolean | null | undefined;
  compact?: boolean;
}) {
  if (!clamped) {
    return null;
  }
  return (
    <span
      className="inline-flex items-center whitespace-nowrap rounded bg-risk-medium-bg px-1.5 py-0.5 text-[11px] font-medium text-risk-medium ring-1 ring-inset ring-risk-medium/30"
      title="Срок вне диапазона теноров кривой ОФЗ: доходность взята по краю кривой, G-spread приблизительный"
    >
      {compact ? "≈ край ОФЗ" : "Прибл. (край кривой ОФЗ)"}
    </span>
  );
}

/**
 * Бейдж источника ключевой ставки для флоатера (`key_rate_source`):
 * `cbr` — нейтральный, `assumed` / `missing` — янтарный.
 */
export function KeyRateSourceBadge({
  source,
}: {
  source: KeyRateSource | string | null | undefined;
}) {
  if (!source) {
    return null;
  }
  const palette =
    source === "cbr"
      ? "bg-surface-muted text-muted ring-line"
      : "bg-risk-medium-bg text-risk-medium ring-risk-medium/30";
  return (
    <span
      className={`inline-flex items-center whitespace-nowrap rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset ${palette}`}
      title={keyRateSourceHint(source)}
    >
      {keyRateSourceLabel(source)}
    </span>
  );
}

export function RiskDataStatusBadge({
  status,
}: {
  status: string | null | undefined;
}) {
  if (!status || status === "assessed") {
    return null;
  }
  return (
    <span
      className="inline-flex items-center whitespace-nowrap rounded bg-surface-muted px-1.5 py-0.5 text-[11px] font-medium text-muted ring-1 ring-inset ring-line"
      title={riskDataStatusHint(status)}
    >
      {riskDataStatusLabel(status)}
    </span>
  );
}

/** Спокойный нейтральный бейдж типа эмитента (`Банк` / `SPV` / `Лизинг` / `Корпоративный`). */
export function IssuerKindBadge({
  kind,
  reason,
}: {
  kind: string | null | undefined;
  reason?: string;
}) {
  if (!kind) {
    return null;
  }
  const label = issuerKindLabel(kind);
  return (
    <span
      className="inline-flex items-center whitespace-nowrap rounded bg-surface-muted px-1.5 py-0.5 text-[11px] font-medium text-foreground ring-1 ring-inset ring-line"
      title={reason ? `Тип эмитента: ${label} (${reason})` : `Тип эмитента: ${label}`}
    >
      {label}
    </span>
  );
}
