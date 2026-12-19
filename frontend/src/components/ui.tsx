/**
 * Минимальные переиспользуемые примитивы плоского терминала.
 * Нулевые внешние зависимости, никаких анимационных библиотек и blur.
 */

import type { ReactNode } from "react";

export interface SegmentedOption<T extends string> {
  value: T;
  label: string;
  count?: number;
  title?: string;
}

export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  size = "sm",
}: {
  options: readonly SegmentedOption<T>[];
  value: T;
  onChange: (next: T) => void;
  ariaLabel: string;
  size?: "xs" | "sm";
}) {
  const pad = size === "xs" ? "px-2 py-1 text-[11px]" : "px-2.5 py-1 text-xs";
  return (
    <div
      role="group"
      aria-label={ariaLabel}
      className="inline-flex flex-wrap items-center rounded-md border border-line bg-background p-0.5"
    >
      {options.map((option) => {
        const active = option.value === value;
        return (
          <button
            key={option.value}
            type="button"
            aria-pressed={active}
            title={option.title}
            onClick={() => onChange(option.value)}
            className={`inline-flex shrink-0 items-center gap-1 whitespace-nowrap rounded px-2 transition-colors ${pad} ${
              active
                ? "bg-surface-muted font-medium text-foreground ring-1 ring-inset ring-line-strong"
                : "text-muted hover:text-foreground"
            }`}
          >
            <span>{option.label}</span>
            {option.count !== undefined ? (
              <span className={`tabular text-[11px] ${active ? "text-accent" : "text-muted/80"}`}>
                {option.count}
              </span>
            ) : null}
          </button>
        );
      })}
    </div>
  );
}

export function SectionHeader({
  title,
  meta,
  id,
}: {
  title: ReactNode;
  meta?: ReactNode;
  id?: string;
}) {
  return (
    <div className="flex flex-wrap items-baseline justify-between gap-2">
      <h2
        id={id}
        className="text-[11px] font-semibold uppercase tracking-wider text-muted"
      >
        {title}
      </h2>
      {meta ? <div className="text-[11px] text-muted">{meta}</div> : null}
    </div>
  );
}

export function MetricStrip({
  children,
  className = "",
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={`grid divide-y divide-line sm:divide-x sm:divide-y-0 ${className}`}
    >
      {children}
    </div>
  );
}

export function MetricCell({
  label,
  value,
  subline,
  badge,
  tone = "default",
  valueTitle,
  className = "",
}: {
  label: string;
  value: ReactNode;
  subline?: ReactNode;
  badge?: ReactNode;
  tone?: "default" | "low" | "medium" | "high" | "accent";
  valueTitle?: string;
  className?: string;
}) {
  const toneClass =
    tone === "low"
      ? "text-risk-low"
      : tone === "medium"
        ? "text-risk-medium"
        : tone === "high"
          ? "text-risk-high"
          : tone === "accent"
            ? "text-accent"
            : "text-foreground";
  return (
    <div className={`min-w-0 px-3.5 py-2.5 ${className}`}>
      <div className="flex items-center justify-between gap-1.5">
        <span className="truncate text-[11px] uppercase tracking-wide text-muted">{label}</span>
        {badge}
      </div>
      <div
        className={`tabular mt-0.5 text-lg font-semibold leading-snug ${toneClass}`}
        title={valueTitle}
      >
        {value}
      </div>
      {subline ? (
        <div className="tabular mt-0.5 truncate text-[11px] text-muted">{subline}</div>
      ) : null}
    </div>
  );
}

export function DataRow({
  label,
  value,
  hint,
  mono = false,
}: {
  label: string;
  value: ReactNode;
  hint?: string;
  mono?: boolean;
}) {
  return (
    <div className="data-row text-xs" title={hint}>
      <dt className="shrink-0 text-muted">{label}</dt>
      <dd
        className={`min-w-0 text-right font-medium text-foreground ${
          mono ? "font-mono text-[11px]" : "tabular"
        }`}
      >
        {value}
      </dd>
    </div>
  );
}

export function InlineEmpty({ children }: { children: ReactNode }) {
  return (
    <p className="py-3 text-xs text-muted">{children}</p>
  );
}
