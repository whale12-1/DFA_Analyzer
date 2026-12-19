import { describe, expect, it } from "vitest";
import { formatFactorParams } from "@/lib/factor-params";
import {
  couponDescription,
  extractionNoteLabel,
  fedresursStatusLabel,
  formatBps,
  pluralizeRu,
  riskDataStatusLabel,
  simulationUnavailableLabel,
  syncSourceLabel,
} from "@/lib/format";

describe("wave3 format & factor-params", () => {
  it("pluralizeRu корректно склоняет существительные", () => {
    expect(pluralizeRu(1, "сноска", "сноски", "сносок")).toBe("сноска");
    expect(pluralizeRu(2, "сноска", "сноски", "сносок")).toBe("сноски");
    expect(pluralizeRu(5, "сноска", "сноски", "сносок")).toBe("сносок");
    expect(pluralizeRu(11, "сноска", "сноски", "сносок")).toBe("сносок");
    expect(pluralizeRu(21, "сноска", "сноски", "сносок")).toBe("сноска");
  });

  it("formatBps и couponDescription возвращают — на null", () => {
    expect(formatBps(null)).toBe("—");
    expect(formatBps(undefined)).toBe("—");
    expect(formatBps("125")).toBe("+125 б.п.");
    expect(couponDescription({ coupon_type: null })).toBe("—");
  });

  it("syncSourceLabel переводит новые источники и префиксы без сырых слагов", () => {
    expect(syncSourceLabel("cbr_banks")).toBe("Нормативы банков (ЦБ РФ)");
    expect(syncSourceLabel("arbitration")).toBe("Арбитраж и Федресурс");
    expect(syncSourceLabel("ois_sber")).toBe("ОИС Сбер");
    expect(syncSourceLabel("tg:test")).toBe("Telegram test");
  });

  it("словари исключают сырые snake_case коды", () => {
    expect(extractionNoteLabel("placement_price_out_of_range")).toBe("Цена размещения вне диапазона");
    expect(extractionNoteLabel("unknown_future_code")).toBe("Проверка данных");
    expect(simulationUnavailableLabel("invalid_promised_yield")).toBe("Некорректная доходность");
    expect(riskDataStatusLabel("assessed")).toBe("Оценка подтверждена");
    expect(fedresursStatusLabel("114")).toBe("Внешнее управление / конкурсное производство");
  });

  it("formatFactorParams переводит банковские/судебные ключи и подавляет неизвестные", () => {
    const chips = formatFactorParams({
      n1_0: "11.81",
      capital_f123: "1738300000000",
      intentions_90d: 1,
      secret_internal_snake_key: "foo",
    });
    expect(chips.map((c) => c.label)).toEqual(["Н1.0", "капитал (ф.123)", "намерения 90 дн."]);
    expect(chips.some((c) => c.key === "secret_internal_snake_key")).toBe(false);
  });
});
