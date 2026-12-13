import { describe, expect, it } from "vitest";
import { formatFactorParams } from "@/lib/factor-params";

describe("formatFactorParams: читаемые параметры факторов", () => {
  it("склеивает ставку «было → стало» и пару выпусков", () => {
    const chips = formatFactorParams({
      metric: "ставка купона",
      previous_value_percent: "15.5",
      current_value_percent: "18.0",
      previous_issue: "A-1",
      current_issue: "A-2",
      gap_days: 3,
      gspread_bps: "750",
      bond_count: 2,
    });

    expect(chips).toEqual([
      { key: "rate_change", label: "ставка купона", value: "15,50% → 18,00%" },
      { key: "issue_pair", label: "выпуски", value: "A-1 → A-2" },
      { key: "gap_days", label: "разрыв", value: "3 дн." },
      { key: "gspread_bps", label: "G-spread", value: "750 б.п." },
      { key: "bond_count", label: "облигаций", value: "2" },
    ]);
  });

  it("переводит ликвидность и уровень риска в русские подписи", () => {
    const chips = formatFactorParams({
      liquidity_tier: "low",
      risk_level: "medium",
      num_trades: 0,
      secids: ["RU000A", "RU000B"],
    });

    expect(chips).toEqual([
      { key: "liquidity_tier", label: "ликвидность", value: "низкая" },
      { key: "risk_level", label: "уровень риска", value: "Средний" },
      { key: "num_trades", label: "сделок", value: "0" },
      { key: "secids", label: "бумаги", value: "RU000A, RU000B" },
    ]);
  });

  it("пустые параметры не превращаются в пустые чипы", () => {
    expect(formatFactorParams(null)).toEqual([]);
    expect(formatFactorParams({})).toEqual([]);
  });
});
