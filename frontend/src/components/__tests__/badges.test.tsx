import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import {
  DocumentUnavailableBadge,
  InstrumentKindBadge,
  IssuerKindBadge,
  KeyRateSourceBadge,
  MetricsSkipBadge,
  OfzClampedBadge,
} from "@/components/badges";
import { IssuesTable } from "@/components/issues-table";
import type { IssueListItem } from "@/lib/api";

function baseIssue(overrides: Partial<IssueListItem> = {}): IssueListItem {
  return {
    id: 1,
    ois_name: "Токеон",
    external_id: "TOK-001",
    title: "Тестовый выпуск ЦФА",
    issuer_inn: "7707083893",
    issuer_name: "ПАО Тест",
    issuer_credit_rating: null,
    issuer_rating: "AAA(RU)",
    risk_level: "low",
    coupon_type: "fixed",
    nominal: "1000.00",
    issue_volume: "100000000.00",
    placement_price_percent: "100.00",
    coupon_rate: "21.00",
    floater_spread: null,
    placement_date: "2026-10-01",
    maturity_date: "2027-10-01",
    is_qualified_only: false,
    has_call_option: false,
    has_put_option: null,
    has_collateral: null,
    validation_status: "validated",
    extraction_status: "complete",
    document_unavailable_reason: null,
    instrument_kind: "debt",
    is_demo: false,
    is_matured: false,
    source_url: "https://example.com/issue/1",
    has_document: true,
    yield_gross_percent: "22.50",
    yield_net_percent: "19.58",
    yield_net_15_percent: "19.13",
    days_to_maturity: 280,
    benchmark_secid: null,
    benchmark_ytm_percent: null,
    spread_to_benchmark_bps: null,
    ofz_benchmark_ytm: "14.50",
    spread_to_ofz_bps: "800",
    ofz_curve_clamped: false,
    metrics_skip_reason: null,
    premium_class: null,
    ...overrides,
  };
}

describe("Новые бейджи качества и гигиены данных", () => {
  it("MetricsSkipBadge: спокойный тон для объективных пропусков и янтарный для проблемных", () => {
    const { rerender } = render(<MetricsSkipBadge reason="document_unavailable" />);
    const neutral = screen.getByText("Нет документа");
    expect(neutral.className).toContain("bg-surface-muted");

    rerender(<MetricsSkipBadge reason="needs_review" />);
    const warning = screen.getByText("На проверке");
    expect(warning.className).toContain("bg-risk-medium-bg");

    rerender(<MetricsSkipBadge reason={null} />);
    expect(screen.queryByText("На проверке")).not.toBeInTheDocument();
  });

  it("KeyRateSourceBadge: нейтральный для cbr и янтарный для assumed/missing", () => {
    const { rerender } = render(<KeyRateSourceBadge source="cbr" />);
    expect(screen.getByText("ЦБ РФ").className).toContain("bg-surface-muted");

    rerender(<KeyRateSourceBadge source="assumed" />);
    expect(screen.getByText("Допущение").className).toContain("bg-risk-medium-bg");

    rerender(<KeyRateSourceBadge source="missing" />);
    expect(screen.getByText("Нет ставки").className).toContain("bg-risk-medium-bg");
  });

  it("DocumentUnavailableBadge, InstrumentKindBadge, OfzClampedBadge, IssuerKindBadge: скрываются на null/false", () => {
    const { container } = render(
      <>
        <DocumentUnavailableBadge reason={null} />
        <InstrumentKindBadge kind={null} />
        <OfzClampedBadge clamped={false} />
        <IssuerKindBadge kind={null} />
      </>,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("IssuesTable: скан с has_document=true сохраняет ссылку PDF и показывает бейдж причины", () => {
    render(
      <IssuesTable
        items={[
          baseIssue({
            has_document: true,
            document_unavailable_reason: "scanned_document",
          }),
        ]}
      />,
    );

    expect(screen.getByRole("link", { name: "PDF" })).toBeInTheDocument();
    expect(screen.getByText("Скан без текста")).toBeInTheDocument();
  });

  it("IssuesTable: missing_benchmark не скрывает посчитанную доходность; ofz_curve_clamped показывает бейдж", () => {
    render(
      <IssuesTable
        items={[
          baseIssue({
            metrics_skip_reason: "missing_benchmark",
            yield_net_percent: "19.58",
            yield_gross_percent: "22.50",
            ofz_curve_clamped: true,
            instrument_kind: "structured",
          }),
        ]}
      />,
    );

    expect(screen.getByText("19,58%")).toBeInTheDocument();
    expect(screen.getByText(/22,50%/)).toBeInTheDocument();
    expect(screen.getByText("≈ край ОФЗ")).toBeInTheDocument();
    expect(screen.getByText("Структурный")).toBeInTheDocument();
  });

  it("IssuesTable: при пустой доходности показывает причину metrics_skip_reason", () => {
    render(
      <IssuesTable
        items={[
          baseIssue({
            yield_net_percent: null,
            yield_gross_percent: null,
            metrics_skip_reason: "non_debt_instrument",
            instrument_kind: "commodity_hybrid",
          }),
        ]}
      />,
    );

    expect(screen.getByText("Недолговой ЦФА")).toBeInTheDocument();
    expect(screen.getByText("Товарный гибрид")).toBeInTheDocument();
  });
});
