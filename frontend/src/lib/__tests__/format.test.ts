import { describe, expect, it } from "vitest";
import {
  formatBpsValue,
  formatCoverage,
  issueStatusLabel,
  oisShortLabel,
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
});
