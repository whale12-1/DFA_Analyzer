"use client";

/**
 * Блок «Симуляция Монте-Карло» карточки выпуска: 10 000 сценариев
 * риск-скорректированной доходности (модель Мертона с траекторией ключевой
 * ставки ЦБ и recovery rate из Beta-распределения).
 *
 * Вся математика — на сервере: компонент только отображает готовые метрики,
 * лёгкую SVG-гистограмму и драйверы риска. Слайдеры отправляют сдвиги
 * ключевой ставки и выручки в API.
 */

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { InlineEmpty, MetricCell, MetricStrip } from "@/components/ui";
import {
  fetchIssueSimulation,
  type PdAnchorSource,
  type SimulationDriver,
  type SimulationHistogramBin,
} from "@/lib/api";
import { formatPercent, simulationUnavailableLabel, toNumber } from "@/lib/format";

const PD_ANCHOR_LABELS: Record<PdAnchorSource, string> = {
  credit_rating: "Кредитный рейтинг",
  girbo_financials: "Отчётность ГИР БО",
  sme_baseline: "База МСБ",
};

const DRIVER_IMPACT_STYLES: Record<
  SimulationDriver["impact"],
  { dot: string; label: string; labelClass: string }
> = {
  positive: { dot: "bg-risk-low", label: "снижает риск", labelClass: "text-risk-low" },
  negative: { dot: "bg-risk-high", label: "повышает риск", labelClass: "text-risk-high" },
  neutral: { dot: "bg-muted", label: "нейтрально", labelClass: "text-muted" },
};

const STRESS_DEBOUNCE_MS = 300;

const bpsFormatter = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
const yearsFormatter = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});
const shareFormatter = new Intl.NumberFormat("ru-RU", {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});
const binFormatter = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 });

function signedBps(value: number): string {
  return `${value > 0 ? "+" : ""}${bpsFormatter.format(value)} б.п.`;
}

function signedPercent(value: number): string {
  return `${value > 0 ? "+" : ""}${bpsFormatter.format(value)}%`;
}

function binShareLabel(bin: SimulationHistogramBin): string {
  const share = toNumber(bin.share_pct);
  return share === null ? "—" : `${shareFormatter.format(share)}%`;
}

function binRangeLabel(bin: SimulationHistogramBin): string {
  const start = toNumber(bin.bin_start_pct);
  const end = toNumber(bin.bin_end_pct);
  if (start === null || end === null) {
    return "—";
  }
  return `${binFormatter.format(start)}…${binFormatter.format(end)}%`;
}

function binToneClass(bin: SimulationHistogramBin): string {
  const start = toNumber(bin.bin_start_pct);
  const end = toNumber(bin.bin_end_pct);
  if (start === null || end === null) {
    return "text-muted";
  }
  if (end <= 0) {
    return "text-risk-high";
  }
  if (start < 0) {
    return "text-risk-medium";
  }
  return "text-risk-low";
}

function varTone(varPct: number | null): "high" | "medium" | "default" {
  if (varPct !== null && varPct < 0) {
    return "high";
  }
  if (varPct !== null && varPct < 5) {
    return "medium";
  }
  return "default";
}

function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

function Histogram({ bins }: { bins: SimulationHistogramBin[] }) {
  const layout = { width: 760, height: 280, left: 44, right: 12, top: 18, bottom: 96 };
  const plotWidth = layout.width - layout.left - layout.right;
  const plotHeight = layout.height - layout.top - layout.bottom;

  const shares = bins.map((bin) => toNumber(bin.share_pct) ?? 0);
  const maxShare = Math.max(...shares, 0.0001);
  const step = bins.length > 0 ? plotWidth / bins.length : plotWidth;
  const barWidth = Math.max(Math.min(step * 0.7, 46), 4);
  const tickValues = [0, maxShare / 2, maxShare];

  if (bins.length === 0) {
    return <InlineEmpty>Гистограмма не построена: сервер не вернул корзины распределения.</InlineEmpty>;
  }

  return (
    <figure className="m-0 flex flex-col gap-1">
      <svg
        viewBox={`0 0 ${layout.width} ${layout.height}`}
        role="img"
        aria-label="Гистограмма распределения доходностей по сценариям Монте-Карло"
        className="h-60 w-full"
      >
        {tickValues.map((tick) => {
          const y = layout.top + plotHeight - (tick / maxShare) * plotHeight;
          return (
            <g key={`tick-${tick}`}>
              <line
                x1={layout.left}
                x2={layout.width - layout.right}
                y1={y}
                y2={y}
                strokeWidth={1}
                strokeDasharray="3 4"
                stroke="currentColor"
                className="text-line"
              />
              <text
                x={layout.left - 6}
                y={y + 3}
                textAnchor="end"
                fontSize={9}
                fill="currentColor"
                className="text-muted"
              >
                {`${shareFormatter.format(tick)}%`}
              </text>
            </g>
          );
        })}

        {bins.map((bin, index) => {
          const share = shares[index] ?? 0;
          const height = (share / maxShare) * plotHeight;
          const x = layout.left + index * step + (step - barWidth) / 2;
          const y = layout.top + plotHeight - height;
          const centerX = layout.left + index * step + step / 2;
          const labelY = layout.top + plotHeight + 8;
          return (
            <g key={`${bin.bin_start_pct}-${bin.bin_end_pct}`} className={binToneClass(bin)}>
              <title>{`${binRangeLabel(bin)}: ${binShareLabel(bin)} сценариев (${bin.count})`}</title>
              <rect
                x={x}
                y={y}
                width={barWidth}
                height={Math.max(height, 1)}
                rx={1.5}
                fill="currentColor"
                opacity={0.85}
              />
              <text
                x={centerX}
                y={y - 4}
                textAnchor="middle"
                fontSize={8}
                fill="currentColor"
                className="text-muted"
              >
                {shareFormatter.format(share)}
              </text>
              <text
                x={centerX}
                y={labelY}
                textAnchor="end"
                fontSize={9}
                fill="currentColor"
                className="text-muted"
                transform={`rotate(-40 ${centerX} ${labelY})`}
              >
                {binRangeLabel(bin)}
              </text>
            </g>
          );
        })}

        <line
          x1={layout.left}
          x2={layout.width - layout.right}
          y1={layout.top + plotHeight}
          y2={layout.top + plotHeight}
          stroke="currentColor"
          strokeWidth={1}
          className="text-line"
        />
      </svg>
      <figcaption className="text-[11px] text-muted">
        Ось X — XIRR сценария, % годовых; ось Y — доля сценариев.{" "}
        <span className="text-risk-high">красный</span> — минус,{" "}
        <span className="text-risk-medium">янтарный</span> — переход через ноль,{" "}
        <span className="text-risk-low">изумрудный</span> — положительная доходность.
      </figcaption>
    </figure>
  );
}

export function MonteCarloPanel({
  issueId,
  initialUnavailable = null,
}: {
  issueId: number;
  initialUnavailable?: { code: string; message: string } | null;
}) {
  const [keyRateShift, setKeyRateShift] = useState(0);
  const [revenueShock, setRevenueShock] = useState(0);
  const debouncedKeyRateShift = useDebouncedValue(keyRateShift, STRESS_DEBOUNCE_MS);
  const debouncedRevenueShock = useDebouncedValue(revenueShock, STRESS_DEBOUNCE_MS);
  const hasStress = keyRateShift !== 0 || revenueShock !== 0;

  const { data, isFetching, isError, error } = useQuery({
    queryKey: ["issue-simulation", issueId, debouncedKeyRateShift, debouncedRevenueShock],
    queryFn: () =>
      fetchIssueSimulation(issueId, {
        keyRateShiftBps: debouncedKeyRateShift,
        revenueShockPct: debouncedRevenueShock,
      }),
    enabled: !initialUnavailable,
    placeholderData: keepPreviousData,
  });

  const simulation = !initialUnavailable && data && !("unavailable" in data) ? data : null;
  const simulationUnavailable =
    initialUnavailable ?? (data && "unavailable" in data ? data : null);
  const varPct = useMemo(() => toNumber(simulation?.var_95_xirr_pct), [simulation]);
  const expectedPct = useMemo(() => toNumber(simulation?.expected_xirr_pct), [simulation]);
  const varAboveExpected = varPct !== null && expectedPct !== null && varPct > expectedPct;

  const maturityYears = useMemo(
    () => (simulation ? yearsFormatter.format(simulation.maturity_years) : "—"),
    [simulation],
  );
  const stressSummary = useMemo(() => {
    if (!simulation) {
      return null;
    }
    const parts: string[] = [];
    if (simulation.key_rate_shift_bps !== 0) {
      parts.push(`ставка ${signedBps(simulation.key_rate_shift_bps)}`);
    }
    const shock = toNumber(simulation.revenue_shock_pct);
    if (shock !== null && shock !== 0) {
      parts.push(`выручка ${signedPercent(shock)}`);
    }
    return parts.length > 0 ? parts.join(" · ") : null;
  }, [simulation]);

  const resetStress = () => {
    setKeyRateShift(0);
    setRevenueShock(0);
  };

  return (
    <section aria-label="Симуляция Монте-Карло" className="flex flex-col gap-2">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-[11px] font-semibold uppercase tracking-wider text-muted">
          Симуляция Монте-Карло (10 000 сценариев)
        </h2>
        {simulation ? (
          <span className="tabular text-[11px] text-muted">
            ключевая ставка {formatPercent(simulation.key_rate_pct)} · seed {simulation.seed}
            {stressSummary ? ` · стресс-тест: ${stressSummary}` : ""}
          </span>
        ) : null}
      </div>

      <div className="panel overflow-hidden">
        {isError ? (
          <div className="px-3.5 py-3 text-xs text-muted">
            Не удалось получить симуляцию: {error instanceof Error ? error.message : "ошибка API"}.
            Остальная карточка выпуска работает.
          </div>
        ) : null}

        {!initialUnavailable && !data && !isError ? (
          <div className="px-3.5 py-5 text-xs text-muted">Считаем 10 000 сценариев Монте-Карло…</div>
        ) : null}

        {simulationUnavailable ? (
          <div
            role="status"
            data-unavailable-code={simulationUnavailable.code}
            className="border-l-2 border-l-risk-medium bg-risk-medium-bg/35 px-3.5 py-3 text-xs"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-risk-medium">
                Симуляция недоступна для этого выпуска
              </span>
              <span className="rounded bg-surface-muted px-1.5 py-0.5 text-[11px] text-muted ring-1 ring-inset ring-line">
                {simulationUnavailableLabel(simulationUnavailable.code)}
              </span>
            </div>
            <p className="mt-1 text-muted">{simulationUnavailable.message}</p>
          </div>
        ) : null}

        {simulation ? (
          <>
            <MetricStrip className="grid-cols-2 lg:grid-cols-4">
              <MetricCell
                label="Ожидаемая доходность"
                value={formatPercent(simulation.expected_xirr_pct)}
                subline={`обещано ${formatPercent(simulation.promised_xirr_pct)} · медиана ${formatPercent(
                  simulation.median_xirr_pct,
                )}`}
              />
              <MetricCell
                label="Вероятность дефолта"
                value={formatPercent(simulation.default_probability_pct)}
                subline={`за ${maturityYears} г. · PD ${formatPercent(
                  simulation.assumed_annual_pd_pct,
                )}/год`}
              />
              <MetricCell
                label="VaR 95% (худший сценарий)"
                value={formatPercent(simulation.var_95_xirr_pct)}
                tone={varTone(varPct)}
                subline={`P10 ${formatPercent(simulation.p10_xirr_pct)} · P90 ${formatPercent(
                  simulation.p90_xirr_pct,
                )}`}
              />
              <MetricCell
                label="Якорь PD и возврат"
                value={
                  <span className="text-base">{PD_ANCHOR_LABELS[simulation.pd_anchor_source]}</span>
                }
                subline={`recovery ${formatPercent(simulation.assumed_recovery_rate_pct)}${
                  simulation.has_collateral ? " · обеспечение" : ""
                }${
                  simulation.has_call_option
                    ? ` · call ${formatPercent(simulation.call_probability_pct)}`
                    : ""
                }`}
              />
            </MetricStrip>

            {varAboveExpected ? (
              <p className="border-t border-line bg-surface-muted/30 px-3.5 py-1.5 text-[11px] text-muted">
                При крайне низкой вероятности дефолта редкие хвостовые убытки попадают за пределы
                5%-го квантиля, поэтому VaR 95% превышает среднюю ожидаемую доходность.
              </p>
            ) : null}

            <div className="grid gap-4 border-t border-line px-3.5 py-3 sm:grid-cols-2">
              <label className="flex flex-col gap-1">
                <span className="flex items-baseline justify-between gap-2 text-xs text-muted">
                  <span>Сдвиг ключевой ставки ЦБ</span>
                  <span className="tabular font-medium text-foreground">
                    {signedBps(keyRateShift)}
                  </span>
                </span>
                <input
                  type="range"
                  min={-500}
                  max={500}
                  step={100}
                  value={keyRateShift}
                  onChange={(event) => setKeyRateShift(Number(event.target.value))}
                  aria-label="Сдвиг ключевой ставки ЦБ"
                  className="h-1.5 w-full cursor-pointer accent-accent"
                />
                <span className="text-[11px] text-muted">−500 … +500 б.п., шаг 100 б.п.</span>
              </label>

              <label className="flex flex-col gap-1">
                <span className="flex items-baseline justify-between gap-2 text-xs text-muted">
                  <span>Шок выручки эмитента</span>
                  <span className="tabular font-medium text-foreground">
                    {signedPercent(revenueShock)}
                  </span>
                </span>
                <input
                  type="range"
                  min={-50}
                  max={20}
                  step={5}
                  value={revenueShock}
                  onChange={(event) => setRevenueShock(Number(event.target.value))}
                  aria-label="Шок выручки эмитента"
                  className="h-1.5 w-full cursor-pointer accent-accent"
                />
                <span className="text-[11px] text-muted">−50 … +20%, шаг 5%</span>
              </label>

              <div className="flex items-center justify-between gap-2 text-[11px] text-muted sm:col-span-2">
                <span>{isFetching ? "пересчёт сценариев…" : "модель пересчитывается на сервере"}</span>
                {hasStress ? (
                  <button
                    type="button"
                    onClick={resetStress}
                    className="rounded border border-line bg-surface px-2 py-1 text-xs font-medium text-foreground transition-colors hover:border-accent hover:text-accent"
                  >
                    Сбросить стресс-тест
                  </button>
                ) : null}
              </div>
            </div>

            <div className="border-t border-line px-3.5 py-3">
              <h3 className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-muted">
                Распределение доходностей
              </h3>
              <Histogram bins={simulation.histogram ?? []} />
            </div>

            <div className="border-t border-line">
              <div className="px-3.5 pt-2.5 pb-1">
                <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted">
                  Драйверы риска
                </h3>
              </div>
              {(simulation.drivers ?? []).length === 0 ? (
                <p className="px-3.5 pb-3 text-xs text-muted">
                  Модель не потребовала дополнительных поправок к вероятности дефолта.
                </p>
              ) : (
                <ul className="divide-y divide-line border-t border-line">
                  {(simulation.drivers ?? []).map((driver, index) => {
                    const style = DRIVER_IMPACT_STYLES[driver.impact];
                    return (
                      <li
                        key={`${driver.code}-${index}`}
                        data-driver-code={driver.code}
                        title={style.label}
                        className="flex items-center gap-2.5 px-3.5 py-2 text-xs"
                      >
                        <span
                          aria-hidden="true"
                          className={`h-1.5 w-1.5 shrink-0 rounded-full ${style.dot}`}
                        />
                        <span className="min-w-0 flex-1 text-foreground">{driver.label}</span>
                        <span className={`shrink-0 text-[11px] ${style.labelClass}`}>
                          {style.label}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>

            <p className="border-t border-line bg-surface-muted/30 px-3.5 py-2 text-[11px] text-muted">
              {simulation.n_simulations.toLocaleString("ru-RU")} сценариев · seed {simulation.seed}{" "}
              (воспроизводимый расчёт). Обещанная доходность — XIRR до НДФЛ; ожидаемая — среднее с
              учётом дефолтов, доли восстановления и call-опциона.
            </p>
          </>
        ) : null}
      </div>
    </section>
  );
}
