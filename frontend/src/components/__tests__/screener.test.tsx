import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { IssueFiltersResponse, IssueListResponse } from "@/lib/api";

vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: unknown; children: ReactNode }) => (
    <a href={typeof href === "string" ? href : "#"} {...props}>
      {children}
    </a>
  ),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, fetchIssues: vi.fn() };
});

import { Screener } from "@/components/screener";
import { SCREENER_PAGE_SIZE, fetchIssues } from "@/lib/api";

const filters: IssueFiltersResponse = {
  ois_names: ["Сбер (Цифровые активы)", "А-Токен (Альфа-Банк)", "Токеон"],
  coupon_types: ["fixed", "floater", "discount"],
  risk_levels: ["low", "medium", "high"],
  issuers: [],
};

const emptyResponse: IssueListResponse = {
  items: [],
  total: 0,
  limit: SCREENER_PAGE_SIZE,
  offset: 0,
  generated_at: "2026-12-13T10:00:00Z",
};

function renderScreener() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <Screener initialData={emptyResponse} filters={filters} initialLifecycle="active" />
    </QueryClientProvider>,
  );
}

function allCalls() {
  return vi.mocked(fetchIssues).mock.calls.map(([query]) => query ?? {});
}

describe("Screener: радар и фильтры по датам", () => {
  beforeEach(() => {
    vi.mocked(fetchIssues).mockReset();
    vi.mocked(fetchIssues).mockResolvedValue(emptyResponse);
  });

  it("короткие подписи площадок в фильтре ОИС", () => {
    renderScreener();
    expect(screen.getByRole("option", { name: "Сбер" })).toBeInTheDocument();
    expect(screen.getByRole("option", { name: "А-Токен" })).toBeInTheDocument();
  });

  it("переключение lifecycle отправляет lifecycle=upcoming в API", async () => {
    renderScreener();
    fireEvent.click(screen.getByRole("button", { name: /Размещаются/i }));

    await waitFor(() => {
      expect(
        allCalls().some(
          (query) => query.lifecycle === "upcoming" && query.limit === SCREENER_PAGE_SIZE,
        ),
      ).toBe(true);
    });
    expect(screen.getByRole("button", { name: /Размещаются/i })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("даты размещения и погашения уходят в запрос как placement_* и maturity_*", async () => {
    renderScreener();
    fireEvent.click(screen.getByRole("button", { name: /Фильтры/i }));

    fireEvent.change(screen.getByLabelText(/Размещение с/i), {
      target: { value: "2026-01-01" },
    });
    fireEvent.change(screen.getByLabelText(/Размещение по/i), {
      target: { value: "2026-03-01" },
    });
    fireEvent.change(screen.getByLabelText(/Погашение с/i), {
      target: { value: "2026-06-01" },
    });
    fireEvent.change(screen.getByLabelText(/Погашение по/i), {
      target: { value: "2027-01-01" },
    });

    await waitFor(() => {
      expect(
        allCalls().some(
          (query) =>
            query.placementFrom === "2026-01-01" &&
            query.placementTo === "2026-03-01" &&
            query.maturityFrom === "2026-06-01" &&
            query.maturityTo === "2027-01-01",
        ),
      ).toBe(true);
    });
  });

  it("пресет «Новые для неквалов» включает upcoming и сортировку по дате размещения", async () => {
    renderScreener();
    fireEvent.click(screen.getByRole("button", { name: /Фильтры/i }));
    const preset = screen.getByRole("button", { name: /Новые для неквалов/i });
    fireEvent.click(preset);

    await waitFor(() => {
      expect(
        allCalls().some(
          (query) =>
            query.lifecycle === "upcoming" &&
            query.limit === SCREENER_PAGE_SIZE &&
            query.sortBy === "placement_date" &&
            query.availableToNonQualified === true,
        ),
      ).toBe(true);
    });
    expect(preset).toHaveAttribute("aria-pressed", "true");
  });
});
