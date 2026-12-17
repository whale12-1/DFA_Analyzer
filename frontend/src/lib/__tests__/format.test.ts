import { describe, expect, it } from "vitest";
import {
  UPCOMING_SOURCE_KIND_LABELS,
  formatBpsValue,
  formatCoverage,
  issueStatusLabel,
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
});
