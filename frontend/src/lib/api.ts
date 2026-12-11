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
export type IssuerFinancialItem = components["schemas"]["IssuerFinancialItem"];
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
export type MarketMetaResponse = components["schemas"]["MarketMetaResponse"];
export type KeyRateInfo = components["schemas"]["KeyRateSchema"];
export type SyncRunInfo = components["schemas"]["SyncRunSchema"];

type IssueQueryParamsGenerated = NonNullable<
  paths["/api/v1/issues"]["get"]["parameters"]["query"]
>;
export type SortField = NonNullable<IssueQueryParamsGenerated["sort_by"]>;
export type SortOrder = NonNullable<IssueQueryParamsGenerated["sort_dir"]>;
/** Источник данных скринера: всё / только живые ОИС / только демо-seed. */
export type DataScope = NonNullable<IssueQueryParamsGenerated["data_scope"]>;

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
  // По умолчанию API отдаёт только действующие выпуски: параметр нужен лишь
  // для показа погашенных (`?only_active=false`).
  if (query.onlyActive === false) {
    search.set("only_active", "false");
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
 * Прямая ссылка на PDF «Решение о выпуске» (эндпоинт API отдаёт
 * `application/pdf` с `Content-Disposition: inline`). Ссылка открывается в новой
 * вкладке браузера, поэтому используется публичный адрес API.
 */
export function issueDocumentUrl(issueId: number): string {
  return `${PUBLIC_BASE_URL}/api/v1/issues/${issueId}/document`;
}
