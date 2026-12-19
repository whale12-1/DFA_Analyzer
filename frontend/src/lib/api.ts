/**
 * Тонкий клиент FastAPI. Next.js не обращается к БД: единственный источник
 * данных — HTTP API. Типы берутся из сгенерированного контракта OpenAPI
 * (`src/api/generated/openapi.d.ts`), который нельзя редактировать вручную.
 */

import type { components, paths } from "@/api/generated/openapi";

export type IssueListItem = components["schemas"]["IssueListItem"];
export type IssueListResponse = components["schemas"]["IssueListResponse"];
export type IssueCardResponse = components["schemas"]["IssueCardResponse"];
export type IssueMetrics = components["schemas"]["IssueMetricsSchema"];
export type IssueCashFlowItem = components["schemas"]["IssueCashFlowItem"];
export type LegalClauseItem = components["schemas"]["LegalClauseItem"];
export type ExtractionNoteItem = components["schemas"]["ExtractionNoteItem"];
export type IssueFiltersResponse = components["schemas"]["IssueFiltersResponse"];
export type IssuerCardResponse = components["schemas"]["IssuerCardResponse"];
export type IssuerOption = components["schemas"]["IssuerOption"];
/** Полное досье эмитента (`GET /api/v1/issuers/{inn}/dossier`). */
export type IssuerDossierResponse = components["schemas"]["IssuerDossierResponse"];
export type DossierCompanyProfileItem = components["schemas"]["DossierCompanyProfileItem"];
export type DossierFactItem = components["schemas"]["DossierFactItem"];
export type DossierIssueItem = components["schemas"]["DossierIssueItem"];
export type DossierMoexBondItem = components["schemas"]["DossierMoexBondItem"];
export type DossierRatingItem = components["schemas"]["DossierRatingItem"];
export type IssuerFinancialItem = components["schemas"]["IssuerFinancialItem"];
export type IssuerBankMetrics = components["schemas"]["IssuerBankMetricsSchema"];
export type IssuerLitigationSnapshot = components["schemas"]["IssuerLitigationSnapshotSchema"];
export type IssuerKind = components["schemas"]["IssuerKind"];
/** Кредитный рейтинг одного агентства (`issuer_ratings`): код, прогноз, отзыв. */
export type IssuerRatingItem = components["schemas"]["IssuerRatingItem"];
/** Группа качества рейтинга на единой шкале (АКРА и Эксперт РА не переводятся). */
export type RatingQuality = components["schemas"]["RatingQuality"];
export type MoexBondItem = components["schemas"]["MoexBondItem"];
export type RiskFactor = components["schemas"]["RiskFactor"];
export type RiskAssessment = components["schemas"]["RiskAssessmentSchema"];
export type RiskSeverity = components["schemas"]["RiskSeverity"];
export type DebtSpiral = components["schemas"]["DebtSpiralSchema"];
export type DebtSpiralSignal = components["schemas"]["DebtSpiralSignalSchema"];
export type IssuerFinancialRatios = components["schemas"]["IssuerFinancialRatiosSchema"];
export type CouponType = components["schemas"]["CouponType"];
export type RiskLevel = components["schemas"]["RiskLevel"];
export type PremiumClass = components["schemas"]["PremiumClass"];
export type ValidationStatus = components["schemas"]["ValidationStatus"];
export type ExtractionStatus = components["schemas"]["ExtractionStatus"];
export type DocumentUnavailableReason = components["schemas"]["DocumentUnavailableReason"];
export type InstrumentKind = components["schemas"]["InstrumentKind"];
export type KeyRateSource = components["schemas"]["KeyRateSource"];
export type MetricsSkipReason = components["schemas"]["MetricsSkipReason"];
export type MarketMetaResponse = components["schemas"]["MarketMetaResponse"];
export type KeyRateInfo = components["schemas"]["KeyRateSchema"];
export type SyncRunInfo = components["schemas"]["SyncRunSchema"];
/** Результат Монте-Карло симуляции выпуска (риск-скорректированная доходность). */
export type IssueSimulation = components["schemas"]["IssueSimulationResponse"];
/** Фактор, сдвинувший базовую вероятность дефолта в симуляции. */
export type SimulationDriver = components["schemas"]["SimulationDriverItem"];
/** Корзина гистограммы распределения доходности. */
export type SimulationHistogramBin = components["schemas"]["SimulationHistogramBinItem"];
/** Источник якоря PD: рейтинг агентства / отчётность ГИР БО / база МСБ. */
export type PdAnchorSource = IssueSimulation["pd_anchor_source"];

/** Состояние кэша аналитического отчёта (`issue_reports`) и сам отчёт. */
export type IssueReportResponse = components["schemas"]["IssueReportResponse"];
/** Содержимое отчёта: вердикт, резюме, сильные стороны, риски, чек-лист. */
export type IssueReportDetails = components["schemas"]["IssueReportDetails"];
export type IssueReportVerdict = IssueReportDetails["verdict"];
/** Источник отчёта: `ollama` — локальная LLM, `fallback` — детерминированные правила. */
export type IssueReportSource = IssueReportDetails["source"];

/** Состояние кэша ИИ-аудита отчётности эмитента (`issuer_audits`) и сам аудит. */
export type IssuerAuditResponse = components["schemas"]["IssuerAuditResponse"];
export type IssuerAuditDetails = components["schemas"]["IssuerAuditDetails"];
/** Красный флаг аудита с цитатой и отметкой её проверки (`quote_verified`). */
export type IssuerAuditFlagItem = components["schemas"]["IssuerAuditFlagItem"];
export type IssuerAuditFragmentItem = components["schemas"]["IssuerAuditFragmentItem"];
export type IssuerAuditSourceItem = components["schemas"]["IssuerAuditSourceItem"];
export type IssuerDisclosureStatusItem = components["schemas"]["IssuerDisclosureStatusItem"];
/** Уровень риска аудита: low / medium / high / unknown. */
export type AuditRiskLevel = IssuerAuditDetails["risk_level"];
/** Источник аудита: `ollama` — локальная LLM, `fallback` — детерминированные правила. */
export type AuditSourceKind = IssuerAuditDetails["source"];

/** Радар скорых размещений (`GET /api/v1/upcoming`): единая лента, счётчики, статусы источников. */
export type UpcomingResponse = components["schemas"]["UpcomingResponse"];
/** Карточка ленты: выпуск ОИС или ранний анонс из Telegram/RSS. */
export type UpcomingItem = components["schemas"]["UpcomingItem"];
/** Счётчики стадий по фильтрованной выборке (без пагинации). */
export type UpcomingCounts = components["schemas"]["UpcomingCountsSchema"];
/** Обогащение карточки радара данными эмитента из нашей БД. */
export type UpcomingIssuer = components["schemas"]["UpcomingIssuerSchema"];
/** Свежесть и доступность источника анонсов. */
export type UpcomingSourceStatus = components["schemas"]["UpcomingSourceStatusSchema"];
/** Ссылка на ранний анонс, прикреплённая к подтверждённому выпуску ОИС. */
export type UpcomingAnnouncementLink = components["schemas"]["UpcomingAnnouncementLink"];
/** Итог ручного обновления радара (`POST /api/v1/upcoming/sync`). */
export type UpcomingSyncResponse = components["schemas"]["UpcomingSyncResponse"];
/** Итог сбора одного источника анонсов. */
export type UpcomingSyncSourceResult = components["schemas"]["UpcomingSyncSourceResult"];
/** Стадия анонса в радаре скорых выпусков. */
export type AnnouncementStage = components["schemas"]["AnnouncementStage"];
/** Тип купона, распознанный в тексте анонса (`unknown` — ставка не указана). */
export type AnnouncementCouponKind = components["schemas"]["AnnouncementCouponKind"];

type UpcomingQueryParamsGenerated = NonNullable<
  paths["/api/v1/upcoming"]["get"]["parameters"]["query"]
>;
/** Фильтр стадии радара: all / open_book / scheduled / early_announcement. */
export type UpcomingStageFilter = NonNullable<UpcomingQueryParamsGenerated["stage"]>;
/** Фильтр источника: all / ois (каталог ОИС) / telegram / rss. */
export type UpcomingSourceKindFilter = NonNullable<UpcomingQueryParamsGenerated["source_kind"]>;

type IssueQueryParamsGenerated = NonNullable<
  paths["/api/v1/issues"]["get"]["parameters"]["query"]
>;
export type SortField = NonNullable<IssueQueryParamsGenerated["sort_by"]>;
export type SortOrder = NonNullable<IssueQueryParamsGenerated["sort_dir"]>;
/** Источник данных скринера: всё / только живые ОИС / только демо-seed. */
export type DataScope = NonNullable<IssueQueryParamsGenerated["data_scope"]>;
/** Жизненный цикл выпуска: будущие/открытые, действующие, погашенные, все. */
export type Lifecycle = NonNullable<IssueQueryParamsGenerated["lifecycle"]>;

/** Единый размер страницы скринера для SSR и клиентской пагинации. */
export const SCREENER_PAGE_SIZE = 20;

/** Адрес API для браузера (публичный) и для SSR (может быть внутренним в Docker). */
const PUBLIC_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";
const SERVER_BASE_URL = process.env.API_BASE_URL ?? PUBLIC_BASE_URL;

export function apiBaseUrl(): string {
  return typeof window === "undefined" ? SERVER_BASE_URL : PUBLIC_BASE_URL;
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBaseUrl()}${path}`, {
    // Скринер всегда показывает актуальные данные: кэш отключён.
    cache: "no-store",
    headers: { Accept: "application/json" },
    ...init,
  });
  if (!response.ok) {
    throw new ApiError(response.status, `Запрос ${path} завершился с кодом ${response.status}`);
  }
  return (await response.json()) as T;
}

export interface IssuesQuery {
  oisName?: string;
  couponType?: CouponType;
  riskLevel?: RiskLevel;
  availableToNonQualified?: boolean;
  search?: string;
  dataScope?: DataScope;
  extractionStatus?: ExtractionStatus;
  /** Жизненный цикл: upcoming / active / matured / all (приоритетнее `onlyActive`). */
  lifecycle?: Lifecycle;
  /** Дата размещения не раньше (YYYY-MM-DD). */
  placementFrom?: string;
  /** Дата размещения не позже (YYYY-MM-DD). */
  placementTo?: string;
  /** Дата погашения не раньше (YYYY-MM-DD). */
  maturityFrom?: string;
  /** Дата погашения не позже (YYYY-MM-DD). */
  maturityTo?: string;
  /** `false` — показать погашенные выпуски (по умолчанию только действующие). */
  onlyActive?: boolean;
  sortBy?: SortField;
  sortDir?: SortOrder;
  limit?: number;
  offset?: number;
}

/** Собрать query string из человекочитаемых параметров. */
export function buildIssuesQuery(query: IssuesQuery): string {
  const search = new URLSearchParams();
  if (query.oisName) {
    search.set("ois_name", query.oisName);
  }
  if (query.couponType) {
    search.set("coupon_type", query.couponType);
  }
  if (query.riskLevel) {
    search.set("risk_level", query.riskLevel);
  }
  if (query.availableToNonQualified !== undefined) {
    search.set("available_to_non_qualified", String(query.availableToNonQualified));
  }
  if (query.search) {
    search.set("search", query.search);
  }
  if (query.dataScope && query.dataScope !== "all") {
    search.set("data_scope", query.dataScope);
  }
  if (query.extractionStatus) {
    search.set("extraction_status", query.extractionStatus);
  }
  // Жизненный цикл задаёт даты сам: `only_active` при нём игнорируется backend-ом.
  if (query.lifecycle) {
    search.set("lifecycle", query.lifecycle);
  } else if (query.onlyActive === false) {
    // По умолчанию API отдаёт только действующие выпуски: параметр нужен лишь
    // для показа погашенных (`?only_active=false`).
    search.set("only_active", "false");
  }
  if (query.placementFrom) {
    search.set("placement_from", query.placementFrom);
  }
  if (query.placementTo) {
    search.set("placement_to", query.placementTo);
  }
  if (query.maturityFrom) {
    search.set("maturity_from", query.maturityFrom);
  }
  if (query.maturityTo) {
    search.set("maturity_to", query.maturityTo);
  }
  if (query.sortBy) {
    search.set("sort_by", query.sortBy);
  }
  if (query.sortDir) {
    search.set("sort_dir", query.sortDir);
  }
  if (query.limit !== undefined) {
    search.set("limit", String(query.limit));
  }
  if (query.offset !== undefined) {
    search.set("offset", String(query.offset));
  }
  const asString = search.toString();
  return asString ? `?${asString}` : "";
}

export async function fetchIssues(query: IssuesQuery = {}): Promise<IssueListResponse> {
  return requestJson<IssueListResponse>(`/api/v1/issues${buildIssuesQuery(query)}`);
}

export async function fetchFilters(): Promise<IssueFiltersResponse> {
  return requestJson<IssueFiltersResponse>("/api/v1/meta/filters");
}

/** Рыночная сводка: ключевая ставка ЦБ, кривая ОФЗ, статусы синхронизаций. */
export async function fetchMarketMeta(): Promise<MarketMetaResponse> {
  return requestJson<MarketMetaResponse>("/api/v1/meta/market");
}

/**
 * Карточка выпуска ЦФА. `null` — выпуск не найден (404): страница отдаст 404
 * через `notFound()`.
 */
export async function fetchIssueCard(issueId: number): Promise<IssueCardResponse | null> {
  try {
    return await requestJson<IssueCardResponse>(`/api/v1/issues/${issueId}`);
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      return null;
    }
    throw error;
  }
}

/**
 * Параметры стресс-теста Монте-Карло. Оба сдвига приходят из UI и передаются
 * как есть: финансовая модель пересчитывается на backend в Decimal, фронтенд
 * только показывает результат и ничего не досчитывает.
 */
export interface IssueSimulationQuery {
  /** Сдвиг траектории ключевой ставки ЦБ, б.п. (`-1000..1000`). */
  keyRateShiftBps?: number;
  /** Дополнительный шок выручки эмитента, % (`-80..50`). */
  revenueShockPct?: number;
}

/**
 * Честный ответ «симуляция недоступна» (HTTP 422): выпуск погашен, не разобран
 * из PDF или у него нет даты погашения. Это не ошибка страницы — UI показывает
 * компактную плашку с причиной из API и не рисует выдуманные цифры.
 */
export interface SimulationUnavailable {
  unavailable: true;
  /** Машинный код причины (`issue_matured`, `needs_extraction`, ...). */
  code: string;
  /** Человекочитаемая причина из API. */
  message: string;
}

export type IssueSimulationResult = IssueSimulation | SimulationUnavailable;

/**
 * Монте-Карло симуляция выпуска (`GET /api/v1/issues/{id}/simulation`).
 *
 * `422` возвращается как `{ unavailable: true, code, message }` — страница
 * карточки не падает на погашенных и неразобранных выпусках. Остальные
 * не-2xx коды (404, 5xx, сеть) пробрасываются как {@link ApiError}.
 */
export async function fetchIssueSimulation(
  issueId: number,
  query: IssueSimulationQuery = {},
): Promise<IssueSimulationResult> {
  const search = new URLSearchParams();
  if (query.keyRateShiftBps !== undefined) {
    search.set("key_rate_shift_bps", String(query.keyRateShiftBps));
  }
  if (query.revenueShockPct !== undefined) {
    search.set("revenue_shock_pct", String(query.revenueShockPct));
  }
  const queryString = search.toString();
  const path = `/api/v1/issues/${issueId}/simulation${queryString ? `?${queryString}` : ""}`;

  const response = await fetch(`${apiBaseUrl()}${path}`, {
    cache: "no-store",
    headers: { Accept: "application/json" },
  });

  if (response.ok) {
    return (await response.json()) as IssueSimulation;
  }

  if (response.status === 422) {
    // FastAPI кладёт причину в `detail`: {code, message}. Неизвестный формат
    // не должен ломать карточку — подставляем нейтральный текст.
    const payload = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    const detail = payload?.detail;
    const record =
      typeof detail === "object" && detail !== null ? (detail as Record<string, unknown>) : null;
    return {
      unavailable: true,
      code: typeof record?.code === "string" ? record.code : "simulation_unavailable",
      message:
        typeof record?.message === "string"
          ? record.message
          : "Данных выпуска недостаточно для симуляции Монте-Карло.",
    };
  }

  throw new ApiError(response.status, `Запрос ${path} завершился с кодом ${response.status}`);
}

/**
 * Сохранённый аналитический отчёт по выпуску (`GET /api/v1/issues/{id}/report`).
 *
 * Эндпоинт **только читает кэш** `issue_reports`: локальная LLM при этом
 * запросе не вызывается, поэтому карточка выпуска открывается мгновенно.
 * `status="missing"` и `report=null` — отчёта ещё нет; `is_stale=true` —
 * сохранённый отчёт построен по другим фактам выпуска.
 */
export async function fetchIssueReport(issueId: number): Promise<IssueReportResponse> {
  return requestJson<IssueReportResponse>(`/api/v1/issues/${issueId}/report`);
}

/** Параметры генерации аналитического отчёта (`POST /report/generate`). */
export interface GenerateIssueReportOptions {
  /** `true` — перегенерировать отчёт и перезаписать кэш (upsert). */
  force?: boolean;
  /** `false` — только детерминированный отчёт без запросов к Ollama. */
  useLlm?: boolean;
}

/**
 * Сгенерировать аналитический отчёт выпуска (`POST /api/v1/issues/{id}/report/generate`).
 *
 * Таймаут на клиенте намеренно не ставится: локальная Ollama с полным досье
 * может отвечать 20–240 секунд (запас backend — `OLLAMA_TIMEOUT_SEC=420 с`),
 * и обрыв запроса по таймеру превратил бы нормальную генерацию
 * в ошибку. Успешный ответ Ollama кэшируется на backend, детерминированный
 * fallback — нет.
 */
export async function generateIssueReport(
  issueId: number,
  { force = false, useLlm = true }: GenerateIssueReportOptions = {},
): Promise<IssueReportResponse> {
  const search = new URLSearchParams({
    force: String(force),
    use_llm: String(useLlm),
  });
  return requestJson<IssueReportResponse>(
    `/api/v1/issues/${issueId}/report/generate?${search.toString()}`,
    { method: "POST" },
  );
}

/**
 * Карточка эмитента. `null` — эмитент не найден или ИНН некорректен
 * (404/422 от API): для пользователя это одинаково «нет такого эмитента»,
 * страница отдаст 404 через `notFound()`.
 */
export async function fetchIssuer(inn: string): Promise<IssuerCardResponse | null> {
  try {
    return await requestJson<IssuerCardResponse>(`/api/v1/issuers/${encodeURIComponent(inn)}`);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) {
      return null;
    }
    throw error;
  }
}

/**
 * Полное досье эмитента (`GET /api/v1/issuers/{inn}/dossier`).
 *
 * `null` — эмитент не найден или ИНН некорректен (404/422). `allowPublicFetch=false`
 * запрещает backend-у ходить в сеть за публичной справкой (только БД и кэш) —
 * так карточка выпуска получает компактную справку без лишних задержек.
 */
export async function fetchIssuerDossier(
  inn: string,
  { allowPublicFetch = true, refreshProfile = false }: IssuerDossierQuery = {},
): Promise<IssuerDossierResponse | null> {
  const search = new URLSearchParams();
  if (!allowPublicFetch) {
    search.set("allow_public_fetch", "false");
  }
  if (refreshProfile) {
    search.set("refresh_profile", "true");
  }
  const queryString = search.toString();
  const path = `/api/v1/issuers/${encodeURIComponent(inn)}/dossier${queryString ? `?${queryString}` : ""}`;
  try {
    return await requestJson<IssuerDossierResponse>(path);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) {
      return null;
    }
    throw error;
  }
}

export interface IssuerDossierQuery {
  /** `false` — не обращаться в сеть за публичной справкой (только кэш и БД). */
  allowPublicFetch?: boolean;
  /** `true` — обновить публичную справку о компании из источника. */
  refreshProfile?: boolean;
}

/**
 * Честный ответ «аудит недоступен» (HTTP 422): у эмитента нет загруженного
 * отчёта, PDF без текстового слоя или в документе нет релевантных разделов.
 * Это не ошибка страницы — UI показывает причину из API и не выдумывает текст.
 */
export class IssuerAuditUnavailableError extends Error {
  readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = "IssuerAuditUnavailableError";
    this.code = code;
  }
}

/**
 * Сохранённый ИИ-аудит отчётности эмитента (`GET /api/v1/issuers/{id}/audit`).
 * Эндпоинт **только читает кэш** `issuer_audits`: Ollama при этом не вызывается.
 */
export async function fetchIssuerAudit(issuerId: number): Promise<IssuerAuditResponse> {
  return requestJson<IssuerAuditResponse>(`/api/v1/issuers/${issuerId}/audit`);
}

/** Параметры генерации аудита (`POST /audit/generate`). */
export interface GenerateIssuerAuditOptions {
  /** `true` — перегенерировать аудит и перезаписать кэш (upsert). */
  force?: boolean;
  /** `false` — только детерминированный аудит без запросов к Ollama. */
  useLlm?: boolean;
  /** Конкретный сохранённый отчёт; `undefined` — последний загруженный. */
  rawDocumentId?: number;
}

/**
 * Сгенерировать ИИ-аудит отчёта эмитента (`POST /api/v1/issuers/{id}/audit/generate`).
 *
 * Локальная модель `qwen2.5:14b` работает 1–4 минуты (запас backend —
 * `OLLAMA_TIMEOUT_SEC=420 с`), поэтому клиентский таймаут намеренно не ставится:
 * `fetch` ждёт столько, сколько нужно backend-у.
 * Успешный ответ Ollama кэшируется, детерминированный fallback — нет.
 * `422` приходит как {@link IssuerAuditUnavailableError} с машинным кодом.
 */
export async function generateIssuerAudit(
  issuerId: number,
  { force = false, useLlm = true, rawDocumentId }: GenerateIssuerAuditOptions = {},
): Promise<IssuerAuditResponse> {
  const search = new URLSearchParams({
    force: String(force),
    use_llm: String(useLlm),
  });
  if (rawDocumentId !== undefined) {
    search.set("raw_document_id", String(rawDocumentId));
  }
  const path = `/api/v1/issuers/${issuerId}/audit/generate?${search.toString()}`;
  const response = await fetch(`${apiBaseUrl()}${path}`, {
    cache: "no-store",
    headers: { Accept: "application/json" },
    method: "POST",
  });

  if (response.ok) {
    return (await response.json()) as IssuerAuditResponse;
  }

  if (response.status === 422) {
    const payload = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    const detail = payload?.detail;
    const record =
      typeof detail === "object" && detail !== null ? (detail as Record<string, unknown>) : null;
    throw new IssuerAuditUnavailableError(
      typeof record?.code === "string" ? record.code : "audit_unavailable",
      typeof record?.message === "string"
        ? record.message
        : "Данных для аудита отчётности недостаточно.",
    );
  }

  throw new ApiError(response.status, `Запрос ${path} завершился с кодом ${response.status}`);
}

/**
 * Ошибка загрузки PDF-отчёта эмитента (`POST /api/v1/issuers/{id}/audit/upload`).
 * `400` — пустой файл, `415` — не PDF, `422` — превышен лимит или файл без
 * сигнатуры `%PDF-`. Текст сообщения приходит с backend уже понятным
 * пользователю; `code` — машинный код для тестов и логов.
 */
export class IssuerAuditUploadError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "IssuerAuditUploadError";
    this.status = status;
    this.code = code;
  }
}

/** Разобрать ответ загрузки не-2xx в {@link IssuerAuditUploadError} с внятным текстом. */
async function auditUploadError(response: Response): Promise<IssuerAuditUploadError> {
  const payload = (await response.json().catch(() => null)) as { detail?: unknown } | null;
  const detail = payload?.detail;
  const record =
    typeof detail === "object" && detail !== null ? (detail as Record<string, unknown>) : null;
  const fallbackByStatus: Record<number, string> = {
    400: "Файл пустой — выберите PDF отчёта.",
    404: "Эмитент не найден.",
    415: "Загрузить можно только PDF отчёт (файл .pdf).",
    422: "Не удалось принять PDF отчёта: проверьте файл и попробуйте ещё раз.",
  };
  const fallback =
    fallbackByStatus[response.status] ??
    (response.status >= 500
      ? `Сервер не смог обработать загрузку (HTTP ${response.status}). Попробуйте позже.`
      : `Загрузка отчёта завершилась с кодом ${response.status}.`);
  return new IssuerAuditUploadError(
    response.status,
    typeof record?.code === "string" ? record.code : "upload_failed",
    typeof record?.message === "string" && record.message ? record.message : fallback,
  );
}

/**
 * Загрузить PDF отчёта (РСБУ/МСФО) для ИИ-аудита эмитента
 * (`POST /api/v1/issuers/{id}/audit/upload`, `multipart/form-data`, поле `file`).
 *
 * Модель при загрузке не вызывается: backend сохраняет документ в Raw/FileStorage
 * и возвращает свежее состояние кэша аудита (`sources[]`, `is_stale`). Генерацию
 * запускает отдельное действие `generateIssuerAudit(..., { force: true })`.
 * `Content-Type` не задаётся вручную — браузер сам проставляет boundary.
 */
export async function uploadIssuerAuditReport(
  issuerId: number,
  file: File,
  periodKey?: string,
): Promise<IssuerAuditResponse> {
  const form = new FormData();
  form.append("file", file, file.name);
  const search = new URLSearchParams();
  if (periodKey) {
    search.set("period_key", periodKey);
  }
  const queryString = search.toString();
  const path = `/api/v1/issuers/${issuerId}/audit/upload${queryString ? `?${queryString}` : ""}`;
  const response = await fetch(`${apiBaseUrl()}${path}`, {
    method: "POST",
    cache: "no-store",
    headers: { Accept: "application/json" },
    body: form,
  });
  if (response.ok) {
    return (await response.json()) as IssuerAuditResponse;
  }
  throw await auditUploadError(response);
}

/**
 * Прямая ссылка на PDF «Решение о выпуске» (эндпоинт API отдаёт
 * `application/pdf` с `Content-Disposition: inline`). Ссылка открывается в новой
 * вкладке браузера, поэтому используется публичный адрес API.
 */
export function issueDocumentUrl(issueId: number): string {
  return `${PUBLIC_BASE_URL}/api/v1/issues/${issueId}/document`;
}

/**
 * Фильтры радара скорых размещений (`GET /api/v1/upcoming`).
 *
 * `stage` и `sourceKind` уходят в API всегда (значение по умолчанию — `all`):
 * так URL однозначен, а backend сам применяет отсечку. `counts` в ответе
 * считаются по фильтрованной выборке до пагинации.
 */
export interface UpcomingQuery {
  stage?: UpcomingStageFilter;
  sourceKind?: UpcomingSourceKindFilter;
  /** Площадка ОИС: слаг (`tokeon`) или имя (`Токеон`). */
  ois?: string;
  /** `true` — только доступные неквалифицированным инвесторам. */
  onlyNonQual?: boolean;
  search?: string;
  limit?: number;
  offset?: number;
}

/** Размер ленты радара по умолчанию: API отдаёт до 200 записей за раз, радар короткий. */
export const UPCOMING_FEED_LIMIT = 200;

/** Собрать query string радара из человекочитаемых параметров. */
export function buildUpcomingQuery(query: UpcomingQuery = {}): string {
  const search = new URLSearchParams();
  search.set("stage", query.stage ?? "all");
  search.set("source_kind", query.sourceKind ?? "all");
  if (query.ois) {
    search.set("ois", query.ois);
  }
  if (query.onlyNonQual) {
    search.set("only_non_qual", "true");
  }
  if (query.search) {
    search.set("search", query.search);
  }
  if (query.limit !== undefined) {
    search.set("limit", String(query.limit));
  }
  if (query.offset !== undefined) {
    search.set("offset", String(query.offset));
  }
  return `?${search.toString()}`;
}

/** Единая лента скорых размещений: подтверждённые ОИС + ранние анонсы. */
export async function fetchUpcoming(query: UpcomingQuery = {}): Promise<UpcomingResponse> {
  return requestJson<UpcomingResponse>(`/api/v1/upcoming${buildUpcomingQuery(query)}`);
}

/** Параметры ручного обновления радара (`POST /api/v1/upcoming/sync`). */
export interface UpcomingSyncOptions {
  /** Источники через запятую (`tg:cfa_rf`, `rss:cbr.ru`); пусто — все из настроек. */
  source?: string;
  /** Предел публикаций на источник; не задан — из настроек backend. */
  limitPosts?: number;
  /** `true` — только разбор и матчинг, без записи в БД. */
  dryRun?: boolean;
}

/**
 * Ручной рефреш радара (`POST /api/v1/upcoming/sync`): быстрый детерминированный
 * сбор анонсов из публичных источников без LLM (секунды на все источники).
 *
 * `503` — сбор отключён настройками (`UPCOMING_RADAR_ENABLED=false` или
 * окружение `ci`), `422` — неизвестный источник; оба случая приходят как
 * {@link ApiError} и показываются пользователю понятным текстом.
 */
export async function syncUpcoming(
  options: UpcomingSyncOptions = {},
): Promise<UpcomingSyncResponse> {
  const search = new URLSearchParams();
  if (options.source) {
    search.set("source", options.source);
  }
  if (options.limitPosts !== undefined) {
    search.set("limit_posts", String(options.limitPosts));
  }
  if (options.dryRun) {
    search.set("dry_run", "true");
  }
  const queryString = search.toString();
  return requestJson<UpcomingSyncResponse>(
    `/api/v1/upcoming/sync${queryString ? `?${queryString}` : ""}`,
    { method: "POST" },
  );
}
