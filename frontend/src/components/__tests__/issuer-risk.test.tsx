import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { RiskAnalysis } from "@/components/issuer-risk";
import type { RiskFactor } from "@/lib/api";

const MARKET_FACTOR: RiskFactor = {
  text: "Повышенный рыночный спред облигаций эмитента",
  points: 18,
  code: "market_gspread_elevated",
  severity: "medium",
  title: "Повышенный рыночный спред облигаций эмитента",
  detail: "медианный G-spread 750 б.п. к кривой ОФЗ (порог 600 б.п.)",
  params: { gspread_bps: "750", bond_count: 3, secids: ["RU000A", "RU000B"] },
};

const FUNDING_FACTOR: RiskFactor = {
  text: "Серийные займы: наблюдаемый факт регулярного фондирования",
  points: 0,
  code: "debt_spiral_routine_funding",
  severity: "info",
  title: "Регулярное фондирование без штрафа",
  detail: "4 сигнала по выпускам ЦФА не поднимают уровень: у эмитента рейтинг AAA",
  params: { issues_count: 4, window_days: 365, window_start: "2025-06-01" },
};

describe("RiskAnalysis: прозрачные параметры и разделение info/риск", () => {
  it("отделяет medium-факторы от справочных info-наблюдений", () => {
    render(
      <RiskAnalysis level="medium" score={18} factors={[MARKET_FACTOR, FUNDING_FACTOR]} reasons={[]} />,
    );

    expect(screen.getByText(/Факторы риска: средние и высокие \(1\)/)).toBeInTheDocument();
    expect(screen.getByText(/Справочные наблюдения \(1\)/)).toBeInTheDocument();
    expect(screen.getByText(MARKET_FACTOR.title as string)).toBeInTheDocument();
    expect(screen.getByText(FUNDING_FACTOR.title as string)).toBeInTheDocument();
    expect(screen.getByText(/не поднимают уровень: регулярное фондирование/i)).toBeInTheDocument();
  });

  it("показывает params читаемыми чипами, а не сырым JSON", () => {
    render(
      <RiskAnalysis level="medium" score={18} factors={[MARKET_FACTOR, FUNDING_FACTOR]} reasons={[]} />,
    );

    expect(screen.getByText("G-spread:")).toBeInTheDocument();
    expect(screen.getByText("750 б.п.")).toBeInTheDocument();
    expect(screen.getByText("облигаций:")).toBeInTheDocument();
    expect(screen.getByText("выпусков:")).toBeInTheDocument();
    expect(screen.getByText("окно:")).toBeInTheDocument();
    expect(screen.getByText("365 дн.")).toBeInTheDocument();
    expect(screen.queryByText(/\{"gspread_bps"/)).not.toBeInTheDocument();
  });

  it("без medium/high факторов показывает зелёную строку светофора", () => {
    render(<RiskAnalysis level="low" score={0} factors={[FUNDING_FACTOR]} reasons={[]} />);

    expect(screen.getByText(/Средних и высоких факторов риска нет/i)).toBeInTheDocument();
    expect(screen.getByText(/Справочные наблюдения \(1\)/)).toBeInTheDocument();
  });
});
