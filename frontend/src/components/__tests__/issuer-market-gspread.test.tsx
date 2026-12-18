import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { MoexGspreadPanel, gspreadTone } from "@/components/issuer-market-gspread";

describe("MoexGspreadPanel: рыночный G-spread", () => {
  it("пороги подсветки: 600 и 1000 б.п.", () => {
    expect(gspreadTone(null)).toBe("empty");
    expect(gspreadTone("599")).toBe("neutral");
    expect(gspreadTone("600")).toBe("warning");
    expect(gspreadTone("999")).toBe("warning");
    expect(gspreadTone("1000")).toBe("stress");
  });

  it("рендерит значение, число облигаций и дату обновления", () => {
    render(
      <MoexGspreadPanel
        gspreadBps="952"
        bondCount={3}
        updatedAt="2026-12-13T10:00:00Z"
      />,
    );
    expect(screen.getByText("+952 б.п.")).toBeInTheDocument();
    expect(screen.getByText(/медиана по 3 торгуемым облигациям/i)).toBeInTheDocument();
  });

  it("без сопоставимых облигаций показывает прочерк, не ноль", () => {
    render(<MoexGspreadPanel gspreadBps={null} bondCount={null} updatedAt={null} />);
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/сопоставимых торгуемых облигаций нет/i)).toBeInTheDocument();
  });

  it("объясняет медиану: выбросы спреда и малоликвидные бумаги", () => {
    render(
      <MoexGspreadPanel
        gspreadBps="952"
        bondCount={3}
        updatedAt="2026-12-13T10:00:00Z"
        facts={[
          {
            code: "moex_bond_spread_outlier",
            severity: "info",
            title: "Выброс спреда облигации к ОФЗ",
            detail: "SYS01: G-spread 1200 б.п. против медианы 700 б.п.",
            source: "moex",
            params: { secid: "SYS01" },
          },
          {
            code: "moex_bond_low_liquidity",
            severity: "info",
            title: "Низкая ликвидность облигации",
            detail: "SYS02: низкая ликвидность, сделок 0",
            source: "moex",
            params: { secid: "SYS02" },
          },
        ]}
      />,
    );

    expect(screen.getByText(/Из чего сложилась медиана/i)).toBeInTheDocument();
    expect(screen.getByText(/выброс спреда:/i)).toBeInTheDocument();
    expect(screen.getByText(/SYS01: G-spread 1200/i)).toBeInTheDocument();
    expect(screen.getByText(/малоликвидная бумага:/i)).toBeInTheDocument();
    expect(screen.getByText(/SYS02: низкая ликвидность/i)).toBeInTheDocument();
  });

  it("показывает янтарный бейдж при moex_bond_gspread_clamped=true", () => {
    render(
      <MoexGspreadPanel
        gspreadBps="420"
        bondCount={2}
        clamped={true}
        updatedAt="2026-12-13T10:00:00Z"
      />,
    );
    expect(screen.getByText("Прибл. (край кривой ОФЗ)")).toBeInTheDocument();
  });
});
