import { afterEach, describe, expect, it, vi } from "vitest";
import {
  IssuerAuditUploadError,
  buildIssuesQuery,
  buildUpcomingQuery,
  uploadIssuerAuditReport,
} from "@/lib/api";

function params(query: Parameters<typeof buildIssuesQuery>[0]): URLSearchParams {
  return new URLSearchParams(buildIssuesQuery(query));
}

describe("buildIssuesQuery", () => {
  it("передаёт lifecycle и даты размещения/погашения", () => {
    const search = params({
      lifecycle: "upcoming",
      placementFrom: "2026-01-01",
      placementTo: "2026-03-01",
      maturityFrom: "2026-06-01",
      maturityTo: "2027-01-01",
    });

    expect(search.get("lifecycle")).toBe("upcoming");
    expect(search.get("placement_from")).toBe("2026-01-01");
    expect(search.get("placement_to")).toBe("2026-03-01");
    expect(search.get("maturity_from")).toBe("2026-06-01");
    expect(search.get("maturity_to")).toBe("2027-01-01");
    // При заданном lifecycle параметр only_active не нужен.
    expect(search.has("only_active")).toBe(false);
  });

  it("без lifecycle показывает погашенные через only_active=false", () => {
    const search = params({ onlyActive: false });
    expect(search.get("only_active")).toBe("false");
    expect(search.has("lifecycle")).toBe(false);
  });

  it("lifecycle имеет приоритет над only_active", () => {
    const search = params({ lifecycle: "matured", onlyActive: false });
    expect(search.get("lifecycle")).toBe("matured");
    expect(search.has("only_active")).toBe(false);
  });

  it("сортировка по дате размещения — свежие сверху", () => {
    const search = params({ sortBy: "placement_date", sortDir: "desc" });
    expect(search.get("sort_by")).toBe("placement_date");
    expect(search.get("sort_dir")).toBe("desc");
  });
});

function upcomingParams(query: Parameters<typeof buildUpcomingQuery>[0]): URLSearchParams {
  return new URLSearchParams(buildUpcomingQuery(query));
}

describe("buildUpcomingQuery", () => {
  it("по умолчанию передаёт stage=all и source_kind=all без лишних фильтров", () => {
    const search = upcomingParams({});
    expect(search.get("stage")).toBe("all");
    expect(search.get("source_kind")).toBe("all");
    expect(search.has("ois")).toBe(false);
    expect(search.has("only_non_qual")).toBe(false);
    expect(search.has("search")).toBe(false);
  });

  it("передаёт все фильтры радара: стадию, источник, ОИС, неквалов, поиск и пагинацию", () => {
    const search = upcomingParams({
      stage: "open_book",
      sourceKind: "telegram",
      ois: "tokeon",
      onlyNonQual: true,
      search: "сбер",
      limit: 50,
      offset: 50,
    });

    expect(search.get("stage")).toBe("open_book");
    expect(search.get("source_kind")).toBe("telegram");
    expect(search.get("ois")).toBe("tokeon");
    expect(search.get("only_non_qual")).toBe("true");
    expect(search.get("search")).toBe("сбер");
    expect(search.get("limit")).toBe("50");
    expect(search.get("offset")).toBe("50");
  });
});

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("uploadIssuerAuditReport: загрузка PDF-отчёта в ИИ-аудит", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("отправляет multipart/form-data с полем file и возвращает свежий аудит", async () => {
    const payload = {
      issuer_id: 9,
      issuer_inn: "9704168849",
      issuer_name: "ПАО «СТГ»",
      status: "ready",
    };
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse(payload));
    vi.stubGlobal("fetch", fetchMock);
    const file = new File(["%PDF-1.4"], "rsbu-2024.pdf", { type: "application/pdf" });

    const result = await uploadIssuerAuditReport(9, file, "2024");

    expect(result.status).toBe("ready");
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/api/v1/issuers/9/audit/upload?period_key=2024");
    expect(init.method).toBe("POST");
    expect(init.body).toBeInstanceOf(FormData);
    const sent = (init.body as FormData).get("file");
    expect(sent).toBeInstanceOf(File);
    expect((sent as File).name).toBe("rsbu-2024.pdf");
  });

  it("без period_key не добавляет query-параметр", async () => {
    const fetchMock = vi.fn().mockResolvedValue(jsonResponse({ status: "missing" }));
    vi.stubGlobal("fetch", fetchMock);
    const file = new File(["%PDF-1.4"], "report.pdf", { type: "application/pdf" });

    await uploadIssuerAuditReport(5, file);

    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url.endsWith("/api/v1/issuers/5/audit/upload")).toBe(true);
  });

  it("415 превращается в IssuerAuditUploadError с текстом backend", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      jsonResponse(
        {
          detail: {
            code: "unsupported_media_type",
            message: "Загрузить можно только PDF отчёт (application/pdf, файл .pdf).",
          },
        },
        415,
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const file = new File(["plain"], "balance.txt", { type: "text/plain" });

    await expect(uploadIssuerAuditReport(9, file)).rejects.toMatchObject({
      name: "IssuerAuditUploadError",
      status: 415,
      code: "unsupported_media_type",
      message: "Загрузить можно только PDF отчёт (application/pdf, файл .pdf).",
    });
  });

  it("500 без detail даёт человекочитаемую ошибку", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("oops", { status: 500 })));
    const file = new File(["%PDF-1.4"], "report.pdf", { type: "application/pdf" });

    const error = await uploadIssuerAuditReport(9, file).catch((caught: unknown) => caught);

    expect(error).toBeInstanceOf(IssuerAuditUploadError);
    expect((error as IssuerAuditUploadError).status).toBe(500);
    expect((error as IssuerAuditUploadError).message).toContain("HTTP 500");
  });
});
