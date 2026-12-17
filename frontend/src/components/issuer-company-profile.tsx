/**
 * Блок «О компании» карточки эмитента и карточки выпуска.
 *
 * Данные приходят из `GET /api/v1/issuers/{inn}/dossier` (`company_profile`):
 * справка/история компании, источник и честный статус (`ok` / `missing` /
 * `unavailable`). Компонент ничего не досчитывает: при отсутствии справки он
 * показывает приглушённую строку, а не выдуманный текст; `dossier_notes`
 * выводятся компактной сноской.
 */

import type { DossierCompanyProfileItem } from "@/lib/api";
import { formatDateTime } from "@/lib/format";

const SOURCE_LABELS: Record<string, string> = {
  issuer_report: "Отчёт эмитента PDF",
  wikipedia: "Wikipedia",
};

/** Русская подпись источника справки; `null` — источник не указан. */
export function companyProfileSourceLabel(source: string | null | undefined): string | null {
  if (!source) {
    return null;
  }
  return SOURCE_LABELS[source] ?? source;
}

function SourceBadge({ profile }: { profile: DossierCompanyProfileItem }) {
  const label = companyProfileSourceLabel(profile.source);
  if (label === null || profile.status !== "ok") {
    return null;
  }
  const className =
    "inline-flex w-fit items-center gap-1 rounded-full bg-surface-muted px-2 py-0.5 text-[11px] font-medium text-muted ring-1 ring-inset ring-line";
  if (profile.source_url) {
    return (
      <a
        href={profile.source_url}
        target="_blank"
        rel="noopener noreferrer"
        className={`${className} underline-offset-2 hover:text-accent hover:underline`}
        title={`Источник справки: ${label}`}
      >
        {label} ↗
      </a>
    );
  }
  return (
    <span className={className} title={`Источник справки: ${label}`}>
      {label}
    </span>
  );
}

export function CompanyProfilePanel({
  profile,
  notes,
  compact = false,
}: {
  profile: DossierCompanyProfileItem | null | undefined;
  notes?: string[];
  compact?: boolean;
}) {
  const status = profile?.status ?? "missing";
  const history = profile?.history ?? [];
  const summary = profile?.summary ?? null;
  const hasContent = status === "ok" && Boolean(summary || history.length > 0);
  const visibleNotes = compact ? (notes ?? []).slice(0, 3) : (notes ?? []);
  const hiddenNotes = (notes?.length ?? 0) - visibleNotes.length;

  return (
    <section
      aria-label="Справка о компании"
      className="flex flex-col gap-3 rounded-xl border border-line bg-surface shadow-panel p-4"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          {compact ? "О компании" : "О компании: справка и история"}
        </h2>
        {profile ? <SourceBadge profile={profile} /> : null}
      </div>

      {hasContent ? (
        <div className="flex flex-col gap-2">
          {summary ? (
            <p className="text-sm leading-relaxed text-foreground">{summary}</p>
          ) : null}
          {history.length > 0 ? (
            <ul className="flex flex-col gap-1 text-xs text-muted">
              {history.map((item) => (
                <li key={item} className="flex gap-2">
                  <span aria-hidden="true" className="text-muted">
                    •
                  </span>
                  <span>{item}</span>
                </li>
              ))}
            </ul>
          ) : null}
          {profile?.fetched_at ? (
            <span className="tabular text-[11px] text-muted">
              получено {formatDateTime(profile.fetched_at)}
            </span>
          ) : null}
        </div>
      ) : (
        <p
          className="rounded-md border border-dashed border-line bg-surface-muted/40 px-3 py-2 text-xs text-muted"
          title={profile?.reason ?? undefined}
        >
          {status === "unavailable"
            ? "Источник временно недоступен — справка появится после следующей синхронизации."
            : "Публичная справка не найдена."}
          {profile?.reason ? ` Причина: ${profile.reason}.` : null}
        </p>
      )}

      {visibleNotes.length > 0 ? (
        <div className="flex flex-col gap-1 border-t border-line pt-2">
          <span className="text-[11px] font-semibold tracking-wide text-muted uppercase">
            Сноски досье
          </span>
          <ul className="flex flex-col gap-0.5 text-[11px] text-muted">
            {visibleNotes.map((note) => (
              <li key={note} className="flex gap-1.5">
                <span aria-hidden="true">·</span>
                <span>{note}</span>
              </li>
            ))}
            {hiddenNotes > 0 ? (
              <li className="text-muted">… ещё {hiddenNotes} сносок в досье</li>
            ) : null}
          </ul>
        </div>
      ) : null}
    </section>
  );
}

export default CompanyProfilePanel;
