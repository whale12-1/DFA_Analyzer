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
});
