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

/** Базисные пункты для рыночного G-spread: `null` → аккуратный прочерк, не ноль. */
export function formatBpsValue(value: string | null | undefined): string {
  const parsed = toNumber(value);
  if (parsed === null) {
    return "—";
  }
  const sign = parsed > 0 ? "+" : "";
  return `${sign}${moneyFormatter.format(parsed)} б.п.`;
}

/**
 * Покрытие процентов (`interest_coverage = EBIT / проценты к уплате`).
 * Пример: `"2.4500"` → `2,45x`. `null` остаётся `—`.
 */
export function formatCoverage(value: string | null | undefined): string {
  const parsed = toNumber(value);
  if (parsed === null) {
    return "—";
  }
  return `${percentFormatter.format(parsed)}x`;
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
  ois_spbexchange: "ОИС СПБ Биржа",
  ois_vtb: "ОИС ВТБ",
  ois_vtbcapital: "ОИС ВТБ Капитал Трейдинг",
  ois_atomyze: "ОИС Атомайз",
  ois_uralsib: "ОИС Уралсиб",
  ois_lighthouse: "ОИС Лайтхаус",
  ois_mrz: "ОИС МРЦ",
  ois_madrigal: "ОИС Мадригал",
  ois_sber: "ОИС Сбер",
  ois_atoken: "ОИС А-Токен",
  ois_gazprombank: "ОИС Газпромбанк",
  ois_rostatus: "ОИС РО «СТАТУС»",
  ois_masterchain: "ОИС Мастерчейн",
  ois_efbank: "ОИС Еврофинанс Моснарбанк",
  ois_sputnik: "ОИС Спутник ЦФА",
  cfarf: "Сверка с цфа.рф",
  moex_issuer_link: "ИНН эмитентов (MOEX)",
  pdf_extraction: "Разбор PDF решений",
  girbo: "БФО ФНС (ГИР БО)",
  egrul: "ЕГРЮЛ (ИНН по ОГРН)",
  ratings_acra: "Рейтинги АКРА",
  ratings_raexpert: "Рейтинги Эксперт РА",
  "tg:cfa_rf": "Telegram cfa_rf",
  "web:cbonds": "Веб / Cbonds",
};

export const EXTRACTION_STATUS_LABELS: Record<string, string> = {
  complete: "параметры разобраны",
  needs_extraction: "ждёт разбора PDF",
  needs_review: "на проверке",
  failed: "ошибка разбора",
};

/**
 * Статусы выпуска в ОИС (`dfa_issues.status`): понятные русские подписи.
 * `open`/`created` — будущие и открытые размещения, `released` — размещён,
 * `burned`/`matured`/`finished` — погашен, `failed` — не вышел.
 */
export const ISSUE_STATUS_LABELS: Record<string, string> = {
  open: "Открыто размещение",
  created: "Создан, размещение не начато",
  released: "Размещён",
  burned: "Погашен",
  matured: "Погашен",
  finished: "Завершён",
  failed: "Не состоялся",
};

export function issueStatusLabel(status: string | null | undefined): string | null {
  if (!status) {
    return null;
  }
  return ISSUE_STATUS_LABELS[status] ?? status;
}

/**
 * Короткие читаемые названия площадок для фильтра и таблицы.
 * Полное имя ОИС остаётся в value запроса — сокращается только подпись, чтобы
 * бейдж «Сбер (Цифровые активы)» не переносился на три строки.
 */
export const OIS_SHORT_LABELS: Record<string, string> = {
  "Сбер (Цифровые активы)": "Сбер",
  "Сбер ЦФА": "Сбер ЦФА",
  "А-Токен (Альфа-Банк)": "А-Токен",
  "СПБ Биржа": "СПБ Биржа",
  "ЦФА Хаб": "ЦФА Хаб",
  "Токеон": "Токеон",
  "Атомайз": "Атомайз",
  "ВТБ": "ВТБ",
  "ВТБ Капитал Трейдинг": "ВТБ Капитал",
  "Банк Уралсиб": "Уралсиб",
  "Лайтхаус": "Лайтхаус",
  "Мадригал ОИС": "Мадригал",
  "МРЦ": "МРЦ",
  "Мосбиржа": "Мосбиржа",
  // Этапы 7.2–7.3: Газпромбанк, РО «СТАТУС», Мастерчейн, Еврофинанс, Спутник ЦФА.
  "Газпромбанк": "ГПБ",
  "СТАТУС": "СТАТУС",
  "РО «СТАТУС»": "СТАТУС",
  "Мастерчейн": "Мастерчейн",
  "Еврофинанс Моснарбанк": "Еврофинанс",
  "Спутник ЦФА": "Спутник",
  "Спутник": "Спутник",
  "цфа.рф": "ЦФА.РФ",
  "ЦФА.РФ": "ЦФА.РФ",
};

/**
 * Короткие подписи площадок по слагу коннектора (`ois_slug`, `sync_runs`):
 * нужны там, где в карточке нет полного имени ОИС (например, ранний анонс).
 */
export const OIS_SLUG_LABELS: Record<string, string> = {
  tokeon: "Токеон",
  cfahub: "ЦФА Хаб",
  spbexchange: "СПБ Биржа",
  vtb: "ВТБ",
  vtbcapital: "ВТБ Капитал",
  atomyze: "Атомайз",
  uralsib: "Уралсиб",
  lighthouse: "Лайтхаус",
  mrz: "МРЦ",
  madrigal: "Мадригал",
  sber: "Сбер",
  atoken: "А-Токен",
  gazprombank: "ГПБ",
  rostatus: "СТАТУС",
  masterchain: "Мастерчейн",
  efbank: "Еврофинанс",
  sputnik: "Спутник",
  cfarf: "ЦФА.РФ",
};

/**
 * Короткое имя ОИС: явный словарь, иначе название без уточнения в скобках
 * (`«Площадка (организатор)»` → `«Площадка»`).
 */
export function oisShortLabel(name: string | null | undefined): string {
  if (!name) {
    return "—";
  }
  return OIS_SHORT_LABELS[name] ?? (name.replace(/\s*\(.*\)\s*$/, "").trim() || name);
}

/** Короткая подпись площадки по слагу (`gazprombank` → `ГПБ`); неизвестный слаг — как есть. */
export function oisSlugLabel(slug: string | null | undefined): string {
  if (!slug) {
    return "—";
  }
  return OIS_SLUG_LABELS[slug] ?? slug;
}

/** Уровень риска ИИ-аудита отчётности (`low` / `medium` / `high` / `unknown`). */
export const AUDIT_RISK_LABELS: Record<string, string> = {
  low: "Низкий",
  medium: "Средний",
  high: "Высокий",
  unknown: "Не определён",
};

/** Тип сохранённого источника аудита (`issuer_audits.sources[].kind`). */
export const AUDIT_SOURCE_KIND_LABELS: Record<string, string> = {
  local_pdf: "PDF отчёта",
  local_text: "Текст отчёта",
  girbo_excerpt: "Выписка ГИР БО",
  disclosure_pdf: "PDF e-disclosure",
};

/** Раздел отчёта, из которого взята цитата красного флага аудита. */
export const AUDIT_SECTION_LABELS: Record<string, string> = {
  audit_opinion: "Аудиторское заключение",
  going_concern: "Непрерывность деятельности",
  debt: "Кредиты и ковенанты",
  related_parties: "Связанные стороны",
  contingent_liabilities: "Поручительства и обязательства",
  subsequent_events: "События после отчётной даты",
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

/** Стадии радара скорых размещений (`AnnouncementStage` из API). */
export const ANNOUNCEMENT_STAGE_LABELS: Record<string, string> = {
  open_book: "Идёт сбор заявок",
  scheduled: "Скоро старт",
  early_announcement: "Ранние анонсы",
  confirmed_by_ois: "Подтверждён ОИС",
  expired: "Сбор завершён",
};

/** Тип источника карточки радара (`source_kind` из API). */
export const UPCOMING_SOURCE_KIND_LABELS: Record<string, string> = {
  ois: "ОИС",
  telegram: "Telegram",
  rss: "RSS",
  web: "Веб / Cbonds",
};

/**
 * Статус источника анонсов (`sources_status[].status` из API).
 *
 * Backend отдаёт либо `ok`, либо статус последнего прогона `sync_runs`
 * (`success`/`failed`/`running`); `missing` — источник ещё ни разу не собирался.
 */
export const UPCOMING_SOURCE_STATUS_LABELS: Record<string, string> = {
  ok: "доступен",
  success: "доступен",
  running: "выполняется",
  failed: "ошибка",
  missing: "не собирался",
};

/** Источник анонсов доступен: `ok` из схемы или `success` из `sync_runs`. */
export function isUpcomingSourceAvailable(status: string): boolean {
  return status === "ok" || status === "success";
}

/**
 * Тип купона, распознанный в тексте анонса (`AnnouncementCouponKind`).
 * `unknown` — валидное состояние: ставка в тексте анонса не указана.
 */
export const ANNOUNCEMENT_COUPON_KIND_LABELS: Record<string, string> = {
  fixed: "Фикс",
  floater: "Флоатер",
  discount: "Дисконт",
  unknown: "Тип не указан",
};

/** Подпись обратного отсчёта радара: текст и признак срочности (< 24 ч). */
export interface UpcomingCountdown {
  /** Готовая подпись: «Осталось 3 ч», «До старта 8 дн». */
  label: string;
  /** Осталось меньше суток — нужен акцентный бейдж срочности. */
  urgent: boolean;
}

/**
 * Обратный отсчёт до конца сбора заявок (`open_book`) или до его старта
 * (`scheduled`). `days_left`/`hours_left` приходят из API уже посчитанными:
 * UI только складывает их в подпись и помечает срочность (< 24 ч).
 */
export function upcomingCountdown(item: {
  stage: string;
  days_left?: number | null;
  hours_left?: number | null;
}): UpcomingCountdown | null {
  const days = item.days_left ?? null;
  const hours = item.hours_left ?? null;
  if (days === null && hours === null) {
    return null;
  }
  const totalHours = (days ?? 0) * 24 + (hours ?? 0);
  const prefix = item.stage === "open_book" ? "Осталось" : "До старта";
  if (totalHours <= 0) {
    return {
      label: item.stage === "open_book" ? "Сбор закрывается" : "Старт сегодня",
      urgent: true,
    };
  }
  if (totalHours < 24) {
    return { label: `${prefix} ${hours ?? 0} ч`, urgent: true };
  }
  return { label: `${prefix} ${days ?? 0} дн`, urgent: false };
}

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
