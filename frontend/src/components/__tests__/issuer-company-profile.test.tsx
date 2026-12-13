import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { CompanyProfilePanel } from "@/components/issuer-company-profile";
import type { DossierCompanyProfileItem } from "@/lib/api";

function profile(overrides: Partial<DossierCompanyProfileItem> = {}): DossierCompanyProfileItem {
  return {
    status: "ok",
    summary: "ПАО «Тест» — эмитент ЦФА, основанный в 1999 году.",
    history: ["Компания развивает лизинговое направление."],
    source: "wikipedia",
    source_url: "https://ru.wikipedia.org/wiki/Тест",
    reason: null,
    fetched_at: "2026-12-01T10:00:00Z",
    ...overrides,
  };
}

describe("CompanyProfilePanel: справка о компании", () => {
  it("показывает справку, историю и ссылку на источник", () => {
    render(<CompanyProfilePanel profile={profile()} />);

    expect(screen.getByText(/основанный в 1999 году/)).toBeInTheDocument();
    expect(screen.getByText(/лизинговое направление/)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: /Wikipedia/i });
    expect(link).toHaveAttribute("href", "https://ru.wikipedia.org/wiki/Тест");
    expect(link).toHaveAttribute("target", "_blank");
  });

  it("честно пишет, что публичная справка не найдена", () => {
    render(
      <CompanyProfilePanel
        profile={profile({
          status: "missing",
          source: "none",
          source_url: null,
          summary: null,
          history: [],
          reason: "в отчётах и публичных источниках справки нет",
          fetched_at: null,
        })}
      />,
    );

    expect(screen.getByText(/Публичная справка не найдена/i)).toBeInTheDocument();
    expect(screen.getByText(/в отчётах и публичных источниках справки нет/i)).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("честно пишет о недоступности источника", () => {
    render(
      <CompanyProfilePanel
        profile={profile({
          status: "unavailable",
          source: "wikipedia",
          source_url: null,
          summary: null,
          history: [],
          reason: "таймаут источника",
        })}
      />,
    );

    expect(screen.getByText(/Источник временно недоступен/i)).toBeInTheDocument();
    expect(screen.getByText(/таймаут источника/i)).toBeInTheDocument();
  });

  it("выводит сноски досье компактно", () => {
    render(
      <CompanyProfilePanel
        profile={profile()}
        notes={[
          "облигации эмитента на Мосбирже не найдены",
          "отчётность ГИР БО не загружена",
        ]}
        compact
      />,
    );

    expect(screen.getByText("Сноски досье")).toBeInTheDocument();
    expect(screen.getByText(/облигации эмитента на Мосбирже не найдены/)).toBeInTheDocument();
  });

  it("без профиля показывает приглушённую строку missing", () => {
    render(<CompanyProfilePanel profile={null} />);

    expect(screen.getByText(/Публичная справка не найдена/i)).toBeInTheDocument();
  });
});
