import { describe, expect, it } from "vitest";
import type {
  DocumentUnavailableReason,
  InstrumentKind,
  KeyRateSource,
  MetricsSkipReason,
  RiskFactor,
} from "@/lib/api";
import {
  DOCUMENT_UNAVAILABLE_REASON_LABELS,
  INSTRUMENT_KIND_LABELS,
  ISSUER_KIND_LABELS,
  KEY_RATE_SOURCE_LABELS,
  METRICS_SKIP_REASON_LABELS,
  UPCOMING_SOURCE_KIND_LABELS,
  documentUnavailableReasonLabel,
  extractIssuerKind,
  formatBpsValue,
  formatCoverage,
  instrumentKindLabel,
  issueStatusLabel,
  issuerKindLabel,
  keyRateSourceLabel,
  metricsSkipReasonLabel,
  oisShortLabel,
  oisSlugLabel,
} from "@/lib/format";

describe("format: новые метрики и подписи", () => {
  it("formatCoverage: коэффициент покрытия процентов с суффиксом x", () => {
    expect(formatCoverage("2.4500")).toBe("2,45x");
    expect(formatCoverage("0.8000")).toBe("0,80x");
    expect(formatCoverage(null)).toBe("—");
    expect(formatCoverage(undefined)).toBe("—");
  });

  it("formatBpsValue: рыночный G-spread не подменяет null нулём", () => {
    expect(formatBpsValue("952")).toBe("+952 б.п.");
    expect(formatBpsValue("-120")).toBe("-120 б.п.");
    expect(formatBpsValue(null)).toBe("—");
  });

  it("oisShortLabel: длинные имена площадок сокращаются без переносов", () => {
    expect(oisShortLabel("Сбер (Цифровые активы)")).toBe("Сбер");
    expect(oisShortLabel("А-Токен (Альфа-Банк)")).toBe("А-Токен");
    expect(oisShortLabel("Площадка (организатор)")).toBe("Площадка");
    expect(oisShortLabel("Токеон")).toBe("Токеон");
    expect(oisShortLabel(null)).toBe("—");
  });

  it("issueStatusLabel: русские подписи статусов выпуска", () => {
    expect(issueStatusLabel("open")).toBe("Открыто размещение");
    expect(issueStatusLabel("created")).toBe("Создан, размещение не начато");
    expect(issueStatusLabel("released")).toBe("Размещён");
    expect(issueStatusLabel("burned")).toBe("Погашен");
    expect(issueStatusLabel(null)).toBeNull();
  });

  it("oisShortLabel: новые площадки этапов 7.2–7.3 подписаны короткими бейджами", () => {
    expect(oisShortLabel("Газпромбанк")).toBe("ГПБ");
    expect(oisShortLabel("СТАТУС")).toBe("СТАТУС");
    expect(oisShortLabel("РО «СТАТУС»")).toBe("СТАТУС");
    expect(oisShortLabel("Мастерчейн")).toBe("Мастерчейн");
    expect(oisShortLabel("Еврофинанс Моснарбанк")).toBe("Еврофинанс");
    expect(oisShortLabel("Спутник ЦФА")).toBe("Спутник");
    expect(oisShortLabel("цфа.рф")).toBe("ЦФА.РФ");
  });

  it("oisSlugLabel: слаг коннектора → короткая подпись площадки", () => {
    expect(oisSlugLabel("gazprombank")).toBe("ГПБ");
    expect(oisSlugLabel("rostatus")).toBe("СТАТУС");
    expect(oisSlugLabel("masterchain")).toBe("Мастерчейн");
    expect(oisSlugLabel("efbank")).toBe("Еврофинанс");
    expect(oisSlugLabel("sputnik")).toBe("Спутник");
    expect(oisSlugLabel("cfarf")).toBe("ЦФА.РФ");
    expect(oisSlugLabel("unknown-ois")).toBe("unknown-ois");
    expect(oisSlugLabel(null)).toBe("—");
  });

  it("UPCOMING_SOURCE_KIND_LABELS: веб-источник подписан как «Веб / Cbonds»", () => {
    expect(UPCOMING_SOURCE_KIND_LABELS.web).toBe("Веб / Cbonds");
    expect(UPCOMING_SOURCE_KIND_LABELS.ois).toBe("ОИС");
  });

  it("metricsSkipReasonLabel: все 10 значений enum, null → — и fallback", () => {
    const allReasons: MetricsSkipReason[] = [
      "needs_extraction",
      "needs_review",
      "failed",
      "document_unavailable",
      "non_debt_instrument",
      "incomplete_data",
      "calculation_error",
      "matured",
      "missing_ofz_curve",
      "missing_benchmark",
    ];
    for (const reason of allReasons) {
      expect(METRICS_SKIP_REASON_LABELS[reason]).toBeTruthy();
      expect(metricsSkipReasonLabel(reason)).toBe(METRICS_SKIP_REASON_LABELS[reason]);
    }
    expect(metricsSkipReasonLabel(null)).toBe("—");
    expect(metricsSkipReasonLabel(undefined)).toBe("—");
    expect(metricsSkipReasonLabel("future_reason")).toBe("future_reason");
  });

  it("documentUnavailableReasonLabel: все 11 значений enum, null → — и fallback", () => {
    const allReasons: DocumentUnavailableReason[] = [
      "empty_url",
      "expired_atomyze_stream",
      "cfarf_flipbook",
      "unsupported_extension",
      "sber_unavailable",
      "tokeon_no_pdf",
      "empty_archive",
      "html_response",
      "not_a_document",
      "scanned_document",
      "legacy_doc_format",
    ];
    for (const reason of allReasons) {
      expect(DOCUMENT_UNAVAILABLE_REASON_LABELS[reason]).toBeTruthy();
      expect(documentUnavailableReasonLabel(reason)).toBe(
        DOCUMENT_UNAVAILABLE_REASON_LABELS[reason],
      );
    }
    expect(documentUnavailableReasonLabel(null)).toBe("—");
    expect(documentUnavailableReasonLabel(undefined)).toBe("—");
    expect(documentUnavailableReasonLabel("unknown_doc_reason")).toBe("unknown_doc_reason");
  });

  it("instrumentKindLabel: все 6 значений enum, null → — и fallback", () => {
    const allKinds: InstrumentKind[] = [
      "debt",
      "structured",
      "commodity_hybrid",
      "equity_like",
      "amortizing",
      "charity_or_non_debt",
    ];
    for (const kind of allKinds) {
      expect(INSTRUMENT_KIND_LABELS[kind]).toBeTruthy();
      expect(instrumentKindLabel(kind)).toBe(INSTRUMENT_KIND_LABELS[kind]);
    }
    expect(instrumentKindLabel(null)).toBe("—");
    expect(instrumentKindLabel(undefined)).toBe("—");
    expect(instrumentKindLabel("custom_kind")).toBe("custom_kind");
  });

  it("keyRateSourceLabel: все 3 значения enum, null → — и fallback", () => {
    const allSources: KeyRateSource[] = ["cbr", "assumed", "missing"];
    for (const source of allSources) {
      expect(KEY_RATE_SOURCE_LABELS[source]).toBeTruthy();
      expect(keyRateSourceLabel(source)).toBe(KEY_RATE_SOURCE_LABELS[source]);
    }
    expect(keyRateSourceLabel(null)).toBe("—");
    expect(keyRateSourceLabel(undefined)).toBe("—");
    expect(keyRateSourceLabel("custom_source")).toBe("custom_source");
  });

  it("issuerKindLabel и extractIssuerKind: тип эмитента из risk_factors, null → — и fallback", () => {
    expect(ISSUER_KIND_LABELS.bank).toBe("Банк");
    expect(ISSUER_KIND_LABELS.spv).toBe("SPV");
    expect(ISSUER_KIND_LABELS.leasing).toBe("Лизинг");
    expect(ISSUER_KIND_LABELS.corporate).toBe("Корпоративный");
    expect(issuerKindLabel(null)).toBe("—");
    expect(issuerKindLabel(undefined)).toBe("—");
    expect(issuerKindLabel("other_kind")).toBe("other_kind");

    const factors: RiskFactor[] = [
      {
        text: "Тип эмитента: банк / кредитная организация",
        code: "issuer_kind",
        severity: "info",
        title: "Тип эмитента: банк / кредитная организация",
        detail: "ИНН входит в справочник банков",
        params: { kind: "bank", reason: "ИНН входит в справочник банков" },
      },
    ];
    expect(extractIssuerKind(factors)).toEqual({
      kind: "bank",
      label: "Банк",
      reason: "ИНН входит в справочник банков",
    });
    expect(extractIssuerKind([])).toBeNull();
    expect(extractIssuerKind(null)).toBeNull();
  });
});
