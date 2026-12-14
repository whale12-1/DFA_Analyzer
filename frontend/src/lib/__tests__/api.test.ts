import { describe, expect, it } from "vitest";
import { buildIssuesQuery, buildUpcomingQuery } from "@/lib/api";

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
