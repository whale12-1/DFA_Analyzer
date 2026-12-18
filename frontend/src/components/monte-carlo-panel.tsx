"use client";

/**
 * Блок «Симуляция Монте-Карло» карточки выпуска: 10 000 сценариев
 * риск-скорректированной доходности (модель Мертона с траекторией ключевой
 * ставки ЦБ и recovery rate из Beta-распределения).
 *
 * Вся математика — на backend (`domain/monte_carlo.py`): компонент только
 * показывает готовые метрики, гистограмму и драйверы риска. Стресс-тест —
 * это два слайдера, которые уходят в API как `key_rate_shift_bps` и
 * `revenue_shock_pct`; пересчёт выполняется там же, в Decimal.
 *
 * `422` (выпуск погашен, не разобран из PDF или без даты погашения) — не
 * ошибка: показываем компактную плашку с причиной из API и не рисуем
 * выдуманные цифры.
 */

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import {
  fetchIssueSimulation,
  type PdAnchorSource,
  type SimulationDriver,
  type SimulationHistogramBin,
} from "@/lib/api";
import { formatPercent, toNumber } from "@/lib/format";

/** Подписи источника якоря PD (`pd_anchor_source`) — понятные, без сленга. */
const PD_ANCHOR_LABELS: Record<PdAnchorSource, string> = {
  credit_rating: "Кредитный рейтинг",
  girbo_financials: "Отчётность ГИР БО",
  sme_baseline: "База МСБ",
};

/** Влияние драйвера на вероятность дефолта (`impact`). */
const DRIVER_IMPACT_STYLES: Record<
  SimulationDriver["impact"],
  { box: string; dot: string; label: string }
> = {
  positive: {
    box: "border-risk-low/30 bg-risk-low-bg/50",
    dot: "bg-risk-low",
    label: "снижает риск",
  },
  negative: {
    box: "border-risk-high/30 bg-risk-high-bg/50",
    dot: "bg-risk-high",
    label: "повышает риск",
  },
  neutral: {
    box: "border-line bg-surface-muted/60",
    dot: "bg-muted",
    label: "нейтрально",
  },
};

/** Задержка пересчёта после движения слайдера, мс. */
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

/** «+200 б.п.» / «−100 б.п.» / «0 б.п.». */
function signedBps(value: number): string {
  return `${value > 0 ? "+" : ""}${bpsFormatter.format(value)} б.п.`;
}

/** «+5%» / «−20%» / «0%». */
function signedPercent(value: number): string {
  return `${value > 0 ? "+" : ""}${bpsFormatter.format(value)}%`;
}

/** Доля сценариев в корзине: строка API (`"12.3400"`) → «12,3%». */
function binShareLabel(bin: SimulationHistogramBin): string {
  const share = toNumber(bin.share_pct);
  return share === null ? "—" : `${shareFormatter.format(share)}%`;
}

/** Границы корзины: `10.5..12.5` → «10,5…12,5%». */
function binRangeLabel(bin: SimulationHistogramBin): string {
  const start = toNumber(bin.bin_start_pct);
  const end = toNumber(bin.bin_end_pct);
  if (start === null || end === null) {
    return "—";
  }
  return `${binFormatter.format(start)}…${binFormatter.format(end)}%`;
}

/**
 * Цвет столбца: корзина целиком в минусе — красная, переходная через ноль —
 * янтарная, положительная — изумрудная.
 */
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

/** Тон карточки VaR 95%: отрицательная доходность — красный, низкая — янтарный. */
function varToneClass(varPct: number | null): string {
  if (varPct !== null && varPct < 0) {
    return "border-risk-high/40 bg-risk-high-bg";
  }
  if (varPct !== null && varPct < 5) {
    return "border-risk-medium/40 bg-risk-medium-bg";
  }
  return "border-line";
}

/** Значение VaR с акцентом: отрицательное — риск-красный, низкое — янтарный. */
function varValueClass(varPct: number | null): string {
  if (varPct !== null && varPct < 0) {
    return "text-risk-high";
  }
  if (varPct !== null && varPct < 5) {
    return "text-risk-medium";
  }
  return "text-foreground";
}

/** Простой debounce для параметров стресс-теста. */
function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

function MetricCard({
  label,
  value,
  hint,
  valueClassName = "text-foreground",
  cardClassName = "border-line",
}: {
  label: string;
  value: string;
  hint?: string;
  valueClassName?: string;
  cardClassName?: string;
}) {
  return (
    <div className={`rounded-md border p-3 ${cardClassName}`}>
      <div className="text-xs text-muted">{label}</div>
      <div className={`tabular text-lg font-semibold ${valueClassName}`}>{value}</div>
      {hint ? <div className="text-xs text-muted">{hint}</div> : null}
    </div>
  );
}

/**
 * Гистограмма распределения доходностей: лёгкая SVG-диаграмма без внешних
 * библиотек. Ширина масштабируется через `viewBox`, подписи корзин наклонены,
 * чтобы 14 корзин помещались на узком экране.
 */
function Histogram({ bins }: { bins: SimulationHistogramBin[] }) {
  const layout = { width: 760, height: 300, left: 44, right: 12, top: 18, bottom: 104 };
  const plotWidth = layout.width - layout.left - layout.right;
  const plotHeight = layout.height - layout.top - layout.bottom;

  const shares = bins.map((bin) => toNumber(bin.share_pct) ?? 0);
  const maxShare = Math.max(...shares, 0.0001);
  const step = bins.length > 0 ? plotWidth / bins.length : plotWidth;
  const barWidth = Math.max(Math.min(step * 0.7, 46), 4);
  const tickValues = [0, maxShare / 2, maxShare];

  if (bins.length === 0) {
    return (
      <p className="rounded-md border border-dashed border-line bg-surface-muted px-3 py-4 text-xs text-muted">
        Гистограмма не построена: API не вернул корзины распределения.
      </p>
    );
  }

  return (
    <figure className="m-0 flex flex-col gap-1">
      <svg
        viewBox={`0 0 ${layout.width} ${layout.height}`}
        role="img"
        aria-label="Гистограмма распределения доходностей по сценариям Монте-Карло"
        className="h-64 w-full"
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
                rx={2}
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
      <figcaption className="text-xs text-muted">
        Ось X — XIRR сценария, % годовых; ось Y — доля сценариев.{" "}
        <span className="text-risk-high">красный</span> — доходность в минусе,{" "}
        <span className="text-risk-medium">янтарный</span> — переход через ноль,{" "}
        <span className="text-risk-low">изумрудный</span> — положительная доходность.
      </figcaption>
    </figure>
  );
}

/** Клиентский блок симуляции: слайдеры стресс-теста + метрики + график. */
export function MonteCarloPanel({
  issueId,
  initialUnavailable = null,
}: {
  issueId: number;
  /** Если уже по карточке понятно, что симуляция неприменима — не шлём лишний 422-запрос. */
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
    // При движении слайдера держим прошлый результат на экране, пока идёт
    // пересчёт: карточка не «прыгает» и не мигает пустотой.
    placeholderData: keepPreviousData,
  });

  const simulation = !initialUnavailable && data && !("unavailable" in data) ? data : null;
  const simulationUnavailable =
    initialUnavailable ?? (data && "unavailable" in data ? data : null);
  const varPct = useMemo(() => toNumber(simulation?.var_95_xirr_pct), [simulation]);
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
    <section
      aria-label="Симуляция Монте-Карло"
      className="flex flex-col gap-3 rounded-xl border border-line bg-surface shadow-panel p-4"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Симуляция Монте-Карло (10 000 сценариев)
        </h2>
        {simulation ? (
          <span className="tabular text-xs text-muted">
            ключевая ставка в модели {formatPercent(simulation.key_rate_pct)} · seed{" "}
            {simulation.seed}
            {stressSummary ? ` · стресс-тест: ${stressSummary}` : ""}
          </span>
        ) : null}
      </div>

      {isError ? (
        <div className="rounded-md border border-line bg-surface-muted px-3 py-2 text-sm text-muted">
          Не удалось получить симуляцию: {error instanceof Error ? error.message : "ошибка API"}.
          Остальная карточка выпуска работает.
        </div>
      ) : null}

      {!initialUnavailable && !data && !isError ? (
        <p className="rounded-md border border-dashed border-line bg-surface-muted px-3 py-6 text-sm text-muted">
          Считаем 10 000 сценариев Монте-Карло…
        </p>
      ) : null}

      {simulationUnavailable ? (
        <div
          role="status"
          className="rounded-md border border-risk-medium/40 bg-risk-medium-bg px-3 py-2 text-sm text-risk-medium"
        >
          <div className="font-medium">Симуляция недоступна для этого выпуска</div>
          <p className="text-xs">{simulationUnavailable.message}</p>
          <code className="text-[10px] opacity-80">{simulationUnavailable.code}</code>
        </div>
      ) : null}

      {simulation ? (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <MetricCard
              label="Ожидаемая доходность"
              value={formatPercent(simulation.expected_xirr_pct)}
              hint={`обещано ${formatPercent(simulation.promised_xirr_pct)} · медиана ${formatPercent(
                simulation.median_xirr_pct,
              )}`}
            />
            <MetricCard
              label="Вероятность дефолта"
              value={formatPercent(simulation.default_probability_pct)}
              hint={`за ${maturityYears} года до погашения (PD ${formatPercent(
                simulation.assumed_annual_pd_pct,
              )} в год)`}
            />
            <MetricCard
              label="VaR 95% — худший сценарий"
              value={formatPercent(simulation.var_95_xirr_pct)}
              hint={`P10 ${formatPercent(simulation.p10_xirr_pct)} · P90 ${formatPercent(
                simulation.p90_xirr_pct,
              )}`}
              cardClassName={varToneClass(varPct)}
              valueClassName={varValueClass(varPct)}
            />
            <MetricCard
              label="Якорь PD и возврат при дефолте"
              value={PD_ANCHOR_LABELS[simulation.pd_anchor_source]}
              hint={`recovery ${formatPercent(simulation.assumed_recovery_rate_pct)} номинала${
                simulation.has_collateral ? " · с обеспечением" : " · без обеспечения"
              }${
                simulation.has_call_option
                  ? ` · call ${formatPercent(simulation.call_probability_pct)}`
                  : ""
              }`}
            />
          </div>

          <div className="grid gap-4 rounded-md border border-line bg-surface-muted/60 p-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1">
              <span className="flex items-baseline justify-between gap-2 text-xs text-muted">
                <span>Сдвиг ключевой ставки ЦБ</span>
                <span className="tabular font-semibold text-foreground">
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
                className="h-2 w-full cursor-pointer accent-accent"
              />
              <span className="text-[11px] text-muted">−500 … +500 б.п., шаг 100 б.п.</span>
            </label>

            <label className="flex flex-col gap-1">
              <span className="flex items-baseline justify-between gap-2 text-xs text-muted">
                <span>Шок выручки эмитента</span>
                <span className="tabular font-semibold text-foreground">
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
                className="h-2 w-full cursor-pointer accent-accent"
              />
              <span className="text-[11px] text-muted">−50 … +20%, шаг 5%</span>
            </label>

            <div className="flex items-center justify-between gap-2 sm:col-span-2">
              <span className="text-xs text-muted">
                {isFetching ? "пересчёт сценариев…" : "модель пересчитана на backend (Decimal)"}
              </span>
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

          <div className="flex flex-col gap-1">
            <h3 className="text-xs font-semibold tracking-wide text-muted uppercase">
              Распределение доходностей
            </h3>
            <Histogram bins={simulation.histogram ?? []} />
          </div>

          <div className="flex flex-col gap-1.5">
            <h3 className="text-xs font-semibold tracking-wide text-muted uppercase">
              Драйверы риска
            </h3>
            {(simulation.drivers ?? []).length === 0 ? (
              <p className="text-xs text-muted">
                Модель не потребовала дополнительных поправок к PD.
              </p>
            ) : (
              <ul className="flex flex-col gap-1">
                {(simulation.drivers ?? []).map((driver, index) => {
                  const style = DRIVER_IMPACT_STYLES[driver.impact];
                  return (
                    <li
                      key={`${driver.code}-${index}`}
                      className={`flex items-start gap-2 rounded-md border px-2 py-1.5 text-sm ${style.box}`}
                    >
                      <span
                        aria-hidden="true"
                        className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${style.dot}`}
                      />
                      <span className="flex-1">{driver.label}</span>
                      <span className="text-[10px] text-muted" title={style.label}>
                        {driver.code}
                      </span>
                    </li>
                  );
                })}
              </ul>
            )}
          </div>

          <p className="text-xs text-muted">
            {simulation.n_simulations.toLocaleString("ru-RU")} сценариев, seed{" "}
            {simulation.seed} (результат воспроизводим). Обещанная доходность — XIRR до НДФЛ из{" "}
            <code>issue_metrics</code>; ожидаемая — среднее по сценариям с учётом дефолтов,
            recovery rate и call-опциона.
          </p>
        </>
      ) : null}
    </section>
  );
}

