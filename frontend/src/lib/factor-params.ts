/**
 * Человекочитаемые параметры факторов риска (`RiskFactor.params`).
 *
 * Параметры приходят из API как свободный JSON-объект: разрыв между выпусками,
 * число выпусков, ставка «было → стало», G-spread, число сделок и т. п. UI не
 * показывает сырой JSON: каждое значение превращается в аккуратный чип с
 * подписью и единицами измерения. Никакой финансовой математики здесь нет —
 * только форматирование уже готовых значений (допустимое `Number(...)` в
 * presentation-коде, см. `frontend/src/lib/format.ts`).
 */

import type { RiskLevel } from "@/lib/api";
import {
  LIQUIDITY_LABELS,
  RISK_LEVEL_LABELS,
  formatDate,
  formatMoneyCompact,
  formatPercent,
  issuerKindLabel,
} from "@/lib/format";

export interface FactorParamChip {
  /** Исходный ключ (или синтетический для составных параметров). */
  key: string;
  /** Короткая русская подпись. */
  label: string;
  /** Отформатированное значение с единицами. */
  value: string;
}

const NUMBER_FORMATTER = new Intl.NumberFormat("ru-RU", {
  maximumFractionDigits: 0,
});

const PARAM_LABELS: Record<string, string> = {
  gap_days: "разрыв",
  window_days: "окно",
  window_start: "окно с",
  issues_count: "выпусков",
  threshold: "порог",
  threshold_bps: "порог",
  delta_bps: "рост",
  gspread_bps: "G-spread",
  bond_count: "облигаций",
  secid: "бумага",
  secids: "бумаги",
  spread_to_ofz_bps: "спред к ОФЗ",
  median_spread_bps: "медиана",
  liquidity_tier: "ликвидность",
  num_trades: "сделок",
  risk_level: "уровень риска",
  model: "модель",
  active_volume_rub: "активные ЦФА",
  equity_share: "доля капитала",
  revenue_share: "доля выручки",
  metric: "метрика",
  current_placement_date: "размещение",
  previous_maturity_date: "погашение",
  kind: "тип эмитента",
  reason: "основание",
  report_date: "отчётная дата",
  n1_0: "Н1.0",
  n1_1: "Н1.1",
  n1_2: "Н1.2",
  capital_f123: "капитал (ф.123)",
  total_assets_f806: "активы (ф.806)",
  net_profit_f807: "прибыль (ф.807)",
  def_count_90d: "иски 90 дн.",
  def_sum_90d: "сумма 90 дн.",
  def_count_180d: "иски 180 дн.",
  def_sum_180d: "сумма 180 дн.",
  def_active_count: "активные дела",
  def_active_sum: "активная сумма",
  active_sum: "активная сумма",
  sum_90d: "сумма 90 дн.",
  count_90d: "дел 90 дн.",
  accel_90d: "ускорение 90 дн.",
  capital: "капитал",
  cases: "банкротные дела",
  bankruptcy_cases_active: "банкротные дела",
  fedresurs_debtor_intentions_90d: "намерения 90 дн.",
  intentions_90d: "намерения 90 дн.",
  age_days: "давность",
  date: "дата",
  status_code: "код статуса",
  material_threshold_used: "порог существенности",
};

/** Число из значения параметра (строка Decimal или number), иначе `null`. */
function numeric(raw: unknown): number | null {
  if (typeof raw === "number") {
    return Number.isFinite(raw) ? raw : null;
  }
  if (typeof raw === "string" && raw.trim() !== "") {
    const parsed = Number(raw);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function primitiveValue(raw: unknown): string | null {
  if (typeof raw === "boolean") {
    return raw ? "да" : "нет";
  }
  const parsed = numeric(raw);
  if (parsed !== null) {
    return NUMBER_FORMATTER.format(parsed);
  }
  if (typeof raw === "string") {
    const trimmed = raw.trim();
    if (!trimmed) {
      return null;
    }
    return trimmed.length > 80 ? `${trimmed.slice(0, 77)}…` : trimmed;
  }
  return null;
}

function formatParamValue(key: string, raw: unknown): string | null {
  if (raw === null || raw === undefined) {
    return null;
  }
  if (key === "liquidity_tier") {
    const text = String(raw);
    return LIQUIDITY_LABELS[text] ?? text;
  }
  if (key === "risk_level") {
    const text = String(raw);
    return RISK_LEVEL_LABELS[text as RiskLevel] ?? text;
  }
  if (key === "kind") {
    return issuerKindLabel(String(raw));
  }
  if (key === "window_start" || key.endsWith("_date")) {
    return formatDate(String(raw));
  }
  if (key.endsWith("_bps")) {
    const parsed = numeric(raw);
    return parsed === null ? null : `${NUMBER_FORMATTER.format(parsed)} б.п.`;
  }
  if (key.endsWith("_percent")) {
    return formatPercent(String(raw));
  }
  if (key === "n1_0" || key === "n1_1" || key === "n1_2") {
    return formatPercent(String(raw));
  }
  if (
    key === "capital_f123" ||
    key === "total_assets_f806" ||
    key === "net_profit_f807" ||
    key === "capital" ||
    key === "active_sum" ||
    key === "sum_90d" ||
    key === "def_sum_90d" ||
    key === "def_sum_180d" ||
    key === "def_active_sum" ||
    key === "material_threshold_used" ||
    key.endsWith("_rub")
  ) {
    return formatMoneyCompact(String(raw));
  }
  if (key === "equity_share" || key === "revenue_share") {
    const parsed = numeric(raw);
    return parsed === null ? null : formatPercent(String(parsed * 100));
  }
  if (key === "gap_days" || key === "window_days" || key === "age_days") {
    const parsed = numeric(raw);
    return parsed === null ? null : `${NUMBER_FORMATTER.format(parsed)} дн.`;
  }
  if (Array.isArray(raw)) {
    const parts = raw.map((item) => primitiveValue(item)).filter((item): item is string => !!item);
    return parts.length > 0 ? parts.join(", ") : null;
  }
  return primitiveValue(raw);
}

/**
 * Превратить `params` фактора в читаемые чипы.
 *
 * Составные параметры склеиваются, чтобы не показывать «сырые» пары ключей:
 * ставка «было → стало» и пара выпусков «предыдущий → текущий».
 */
export function formatFactorParams(
  params: { [key: string]: unknown } | null | undefined,
): FactorParamChip[] {
  if (!params) {
    return [];
  }
  const chips: FactorParamChip[] = [];
  const consumed = new Set<string>();

  const previousRate = params["previous_value_percent"];
  const currentRate = params["current_value_percent"];
  if (previousRate !== undefined && currentRate !== undefined) {
    const previous = formatParamValue("previous_value_percent", previousRate);
    const current = formatParamValue("current_value_percent", currentRate);
    if (previous !== null && current !== null) {
      const metric = typeof params["metric"] === "string" ? params["metric"] : "ставка";
      chips.push({ key: "rate_change", label: metric, value: `${previous} → ${current}` });
      consumed.add("previous_value_percent");
      consumed.add("current_value_percent");
      consumed.add("metric");
    }
  }

  const previousIssue = params["previous_issue"];
  const currentIssue = params["current_issue"];
  if (previousIssue !== undefined && currentIssue !== undefined) {
    const previous = primitiveValue(previousIssue);
    const current = primitiveValue(currentIssue);
    if (previous !== null && current !== null) {
      chips.push({ key: "issue_pair", label: "выпуски", value: `${previous} → ${current}` });
      consumed.add("previous_issue");
      consumed.add("current_issue");
    }
  }

  for (const [key, raw] of Object.entries(params)) {
    if (consumed.has(key)) {
      continue;
    }
    const value = formatParamValue(key, raw);
    if (value === null || value === "") {
      continue;
    }
    const label = PARAM_LABELS[key];
    if (!label) {
      continue;
    }
    chips.push({ key, label, value });
  }
  return chips;
}
