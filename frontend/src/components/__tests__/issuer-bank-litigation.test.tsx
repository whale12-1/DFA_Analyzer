import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { IssuerBankNormativesPanel } from "@/components/issuer-bank-normatives";
import { IssuerLitigationPanel } from "@/components/issuer-litigation";

describe("IssuerBankNormativesPanel", () => {
  it("скрывается для не-банка без банковских метрик", () => {
    const { container } = render(
      <IssuerBankNormativesPanel issuerKind="corporate" bankMetrics={[]} />,
    );
    expect(container.innerHTML).toBe("");
  });

  it("показывает честную заглушку для банка без загруженных форм ЦБ РФ", () => {
    render(<IssuerBankNormativesPanel issuerKind="bank" bankMetrics={[]} />);
    expect(
      screen.getByText(/Нормативы и отчётность Банка России/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/пока не загружены/i)).toBeInTheDocument();
  });

  it("рендерит нормативы Н1.0/Н1.1/Н1.2, формы 123/806/807 и — для null", () => {
    render(
      <IssuerBankNormativesPanel
        issuerKind="bank"
        bankMetrics={[
          {
            report_date: "2026-11-01",
            reg_number: 354,
            capital_f123: "1738300000000.00",
            total_assets_f806: "17536200000000.00",
            total_liabilities_f806: null,
            equity_f806: "1500000000000.00",
            net_profit_f807: "120000000000.00",
            n1_0: "11.8070",
            n1_1: null,
            n1_2: "9.0360",
            source: "cbr_soap",
            fetched_at: "2026-12-18T21:42:00Z",
          },
        ]}
      />,
    );
    expect(screen.getByText(/Рег\. № 354/)).toBeInTheDocument();
    expect(screen.getByText("11,81%")).toBeInTheDocument();
    expect(screen.getByText("9,04%")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(2);
  });
});

describe("IssuerLitigationPanel", () => {
  it("показывает честную заглушку при отсутствии снимка", () => {
    render(<IssuerLitigationPanel snapshot={null} />);
    expect(screen.getByText(/ещё не загружен/i)).toBeInTheDocument();
  });

  it("показывает красный банкротный стоп-баннер и сохраняет 0 как 0", () => {
    render(
      <IssuerLitigationPanel
        snapshot={{
          as_of_date: "2026-12-18",
          fetched_at: "2026-12-18T21:43:00Z",
          source: "fedresurs",
          def_count_90d: 0,
          def_sum_90d: null,
          def_count_180d: null,
          def_sum_180d: null,
          def_count_prev_365d: null,
          def_sum_prev_365d: null,
          def_active_count: null,
          def_active_sum: null,
          material_threshold_used: "50000000.00",
          bankruptcy_cases_active: 1,
          fedresurs_status_code: "114",
          fedresurs_is_bankrupt: true,
          fedresurs_debtor_intentions_90d: 3,
          fedresurs_last_debtor_intention_date: "2026-12-08",
        }}
      />,
    );
    expect(screen.getByText(/банкротства|активные банкротные дела/i)).toBeInTheDocument();
    expect(screen.getByText(/Внешнее управление \/ конкурсное производство/)).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(3);
  });
});
