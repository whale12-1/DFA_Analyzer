import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { FinancialRatiosGrid } from "@/components/issuer-financials";
import type { IssuerFinancialRatios } from "@/lib/api";

function ratios(overrides: Partial<IssuerFinancialRatios> = {}): IssuerFinancialRatios {
  return {
    year: 2025,
    debt_to_equity: "1.2",
    debt_to_revenue: "0.4",
    short_term_debt_share: "0.3",
    cash_to_short_term_debt: "0.8",
    net_margin_percent: "12.5",
    revenue_yoy_percent: "10.0",
    net_profit_yoy_percent: "-5.0",
    interest_coverage: "2.45",
    receivables_to_revenue: "0.55",
    receivables_yoy_percent: "40.0",
    negative_equity: false,
    years_available: 2,
    ...overrides,
  };
}

describe("FinancialRatiosGrid: кредитные коэффициенты v2", () => {
  it("показывает покрытие процентов и дебиторку к выручке", () => {
    render(<FinancialRatiosGrid ratios={ratios()} />);

    expect(screen.getByText("Покрытие процентов")).toBeInTheDocument();
    expect(screen.getByText("2,45x")).toBeInTheDocument();
    expect(screen.getByText("Дебиторка / выручка")).toBeInTheDocument();
    expect(screen.getByText("55,00%")).toBeInTheDocument();
    expect(screen.getByText(/не кредитный долг/i)).toBeInTheDocument();
  });

  it("подсвечивает покрытие ниже 1.0x как стресс", () => {
    render(<FinancialRatiosGrid ratios={ratios({ interest_coverage: "0.80" })} />);
    const value = screen.getByText("0,80x");
    expect(value.className).toContain("text-risk-high");
  });

  it("null-коэффициенты показываются прочерком, а не нулём", () => {
    render(
      <FinancialRatiosGrid
        ratios={ratios({ interest_coverage: null, receivables_to_revenue: null })}
      />,
    );
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(2);
  });
});
