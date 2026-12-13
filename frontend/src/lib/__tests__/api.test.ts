import { describe, expect, it } from "vitest";
import { buildIssuesQuery } from "@/lib/api";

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
