/**
 * Форматирование значений для отображения.
 *
 * ВАЖНО: здесь нет финансовой математики. Доходность, суммы и спреды приходят
 * из API уже посчитанными (строки с фиксированной точностью). Функции ниже
 * только приводят их к человекочитаемому виду для ru-RU.
 */

import type { CouponType, PremiumClass, RatingQuality, RiskLevel, RiskSeverity } from "@/lib/api";

const moneyFormatter = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 0,
  maximumFractionDigits: 0,
});

const moneyExactFormatter = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

const percentFormatter = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

const compactFormatter = new Intl.NumberFormat("ru-RU", {
  notation: "compact",
  maximumFractionDigits: 1,
});

/**
 * Приведение Decimal-строки API к number — ТОЛЬКО для сортировки/иконографии.
 * Бизнес-расчёты выполняются на backend исключительно в Decimal.
 */
export function toNumber(value: string | null | undefined): number | null {
  if (value === null || value === undefined || value === "") {
    return null;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function formatMoney(value: string | null | undefined, exact = false): string {
  const parsed = toNumber(value);
  if (parsed === null) {
    return "—";
  }
  return exact ? `${moneyExactFormatter.format(parsed)} ₽` : `${moneyFormatter.format(parsed)} ₽`;
}

export function formatMoneyCompact(value: string | null | undefined): string {
  const parsed = toNumber(value);
  if (parsed === null) {
    return "—";
  }
  return `${compactFormatter.format(parsed)} ₽`;
}

export function formatPercent(value: string | null | undefined, withSign = false): string {
  const parsed = toNumber(value);
  if (parsed === null) {
    return "—";
  }
  const sign = withSign && parsed > 0 ? "+" : "";
  return `${sign}${percentFormatter.format(parsed)}%`;
}

/**
 * Множитель («x») — коэффициенты долговой нагрузки и покрытия.
 * Пример: `"13.6902"` → `13,69×`. `null` остаётся `—`, а не `0`.
 */
export function formatRatio(value: string | null | undefined): string {
  const parsed = toNumber(value);
  if (parsed === null) {
    return "—";
  }
  return `${percentFormatter.format(parsed)}×`;
}

/**
 * Доля `0..1` → проценты. Умножение на 100 — только приведение к читаемому
 * виду: сам коэффициент посчитан на backend в `Decimal`.
 */
export function formatShare(value: string | null | undefined): string {
  const parsed = toNumber(value);
  if (parsed === null) {
    return "—";
  }
  return `${percentFormatter.format(parsed * 100)}%`;
}

export function formatBps(value: string | null | undefined): string {
  const parsed = toNumber(value);
  if (parsed === null) {
    return "нет бенчмарка";
  }
  const sign = parsed > 0 ? "+" : "";
  return `${sign}${moneyFormatter.format(parsed)} б.п.`;
}

export function formatDate(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const parsed = new Date(`${value}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    timeZone: "UTC",
  }).format(parsed);
}

/** Дата и время события в московском времени (метки из API приходят в UTC). */
export function formatDateTime(value: string | null | undefined): string {
  if (!value) {
    return "—";
  }
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat("ru-RU", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    timeZone: "Europe/Moscow",
  }).format(parsed);
}

export const COUPON_TYPE_LABELS: Record<CouponType, string> = {
  fixed: "Фикс",
  floater: "Флоатер",
  discount: "Дисконт",
};

export const RISK_LEVEL_LABELS: Record<RiskLevel, string> = {
  low: "Низкий",
  medium: "Средний",
  high: "Высокий",
};

/** Серьёзность одного фактора объяснимого скоринга (не путать с итоговым `risk_level`). */
export const RISK_SEVERITY_LABELS: Record<RiskSeverity, string> = {
  high: "Высокая",
  medium: "Средняя",
  low: "Низкая",
  info: "Инфо",
};

/** Источник годовой отчётности эмитента (`issuer_financials.source`). */
export const FINANCIAL_SOURCE_LABELS: Record<string, string> = {
  girbo: "ГИР БО",
};

/**
 * Подпись источника отчётности: `girbo` — официальная БФО ФНС, `null` — демо-seed.
 * Неизвестный источник показывается как есть, без догадок.
 */
export function financialSourceLabel(source: string | null | undefined): string {
  if (!source) {
    return "Демо";
  }
  return FINANCIAL_SOURCE_LABELS[source] ?? source;
}

/**
 * Группа качества кредитного рейтинга (`RatingQuality` из API). Названия групп
 * приходят с backend уже посчитанными: UI не переводит шкалы `AAA(RU)` и `ruAAA`
 * друг в друга, а только подписывает группу.
 */
export const RATING_QUALITY_LABELS: Record<RatingQuality, string> = {
  investment_prime: "Первоклассный инвестиционный",
  investment_mid: "Инвестиционный",
  speculative: "Спекулятивный",
  distressed: "Преддефолтный",
};

/** Слаги агентств (`issuer_ratings.agency`) → названия реестров. */
export const RATING_AGENCY_LABELS: Record<string, string> = {
  acra: "АКРА",
  raexpert: "Эксперт РА",
};

/**
 * Прогнозы, которые домен считает негативными (`domain/ratings.py::NEGATIVE_OUTLOOKS`).
 * Используется только для акцента в UI: сам уровень риска уже посчитан на backend.
 */
export const NEGATIVE_OUTLOOKS: readonly string[] = [
  "Негативный",
  "Развивающийся",
  "На пересмотре",
];

export function ratingAgencyLabel(agency: string | null | undefined): string {
  if (!agency) {
    return "—";
  }
  return RATING_AGENCY_LABELS[agency] ?? agency;
}

export function isNegativeOutlook(outlook: string | null | undefined): boolean {
  return outlook ? NEGATIVE_OUTLOOKS.includes(outlook) : false;
}

export const PREMIUM_LABELS: Record<PremiumClass, string> = {
  critical_premium: "Критическая премия",
  high_premium: "Высокая премия",
  moderate_premium: "Умеренная премия",
  in_line: "На уровне облигаций",
  negative_premium: "Дешевле облигаций",
};

export const LIQUIDITY_LABELS: Record<string, string> = {
  high: "высокая",
  medium: "средняя",
  low: "низкая",
};

export const SYNC_SOURCE_LABELS: Record<string, string> = {
  cbr: "Ключевая ставка ЦБ",
  moex: "MOEX ISS (облигации, ОФЗ)",
  metrics: "Пересчёт метрик",
  ois_tokeon: "ОИС Токеон",
  ois_cfahub: "ОИС ЦФА Хаб",
  moex_issuer_link: "ИНН эмитентов (MOEX)",
  pdf_extraction: "Разбор PDF решений",
  girbo: "БФО ФНС (ГИР БО)",
  egrul: "ЕГРЮЛ (ИНН по ОГРН)",
  ratings_acra: "Рейтинги АКРА",
  ratings_raexpert: "Рейтинги Эксперт РА",
};

export const EXTRACTION_STATUS_LABELS: Record<string, string> = {
  complete: "параметры разобраны",
  needs_extraction: "ждёт разбора PDF",
  needs_review: "на проверке",
  failed: "ошибка разбора",
};

/** Коды юридических оговорок из PDF «Решение о выпуске». */
export const LEGAL_CLAUSE_LABELS: Record<string, string> = {
  call_option: "Call-опцион",
  put_option: "Put-опцион",
  collateral_or_guarantee: "Обеспечение",
  default_terms: "Ответственность эмитента",
};

export const FLOW_TYPE_LABELS: Record<string, string> = {
  coupon: "купон",
  redemption: "погашение",
};

export const SYNC_STATUS_LABELS: Record<string, string> = {
  running: "выполняется",
  success: "успешно",
  failed: "ошибка",
};

export function couponDescription(item: {
  coupon_type?: CouponType | null;
  coupon_rate?: string | null;
  floater_spread?: string | null;
}): string {
  if (!item.coupon_type) {
    return "параметры в PDF решения";
  }
  if (item.coupon_type === "discount") {
    return "дисконт к номиналу";
  }
  if (item.coupon_type === "floater") {
    return item.floater_spread ? `КС ${formatPercent(item.floater_spread, true)}` : "флоатер";
  }
  return item.coupon_rate ? formatPercent(item.coupon_rate) : "—";
}
