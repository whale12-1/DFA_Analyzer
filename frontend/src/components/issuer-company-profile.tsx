/**
 * Блок «О компании» карточки эмитента и карточки выпуска.
 *
 * Данные приходят из `GET /api/v1/issuers/{inn}/dossier` (`company_profile`):
 * справка/история компании, источник и честный статус.
 */

import { InlineEmpty, SectionHeader } from "@/components/ui";
import type { DossierCompanyProfileItem } from "@/lib/api";
import { formatDateTime, pluralizeRu } from "@/lib/format";

const SOURCE_LABELS: Record<string, string> = {
  issuer_report: "Отчёт эмитента PDF",
  wikipedia: "Wikipedia",
};

export function companyProfileSourceLabel(source: string | null | undefined): string | null {
  if (!source) {
    return null;
  }
  return SOURCE_LABELS[source] ?? source;
}

function SourceLink({ profile }: { profile: DossierCompanyProfileItem }) {
  const label = companyProfileSourceLabel(profile.source);
  if (label === null || profile.status !== "ok") {
    return null;
  }
  if (profile.source_url) {
    return (
      <a
        href={profile.source_url}
        target="_blank"
        rel="noopener noreferrer"
        className="text-[11px] text-accent underline-offset-2 hover:underline"
        title={`Источник справки: ${label}`}
      >
        {label} ↗
      </a>
    );
  }
  return (
    <span className="text-[11px] text-muted" title={`Источник справки: ${label}`}>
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
    <section aria-label="Справка о компании" className="flex flex-col gap-2">
      <SectionHeader
        title={compact ? "О компании" : "О компании: справка и история"}
        meta={profile ? <SourceLink profile={profile} /> : undefined}
      />

      <div className="panel overflow-hidden px-3.5 py-2.5">
        {hasContent ? (
          <div className="flex flex-col gap-2">
            {summary ? (
              <p className={`${compact ? "text-xs" : "text-sm"} leading-relaxed text-foreground`}>
                {summary}
              </p>
            ) : null}
            {history.length > 0 ? (
              <ul className="flex flex-col gap-1 text-xs text-muted">
                {history.map((item) => (
                  <li key={item} className="flex gap-2">
                    <span aria-hidden="true" className="text-muted">
                      ·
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
          <InlineEmpty>
            <span title={profile?.reason ?? undefined}>
              {status === "unavailable"
                ? "Источник временно недоступен — справка появится после следующего обновления."
                : "Публичная справка не найдена."}
              {profile?.reason ? ` Причина: ${profile.reason}.` : null}
            </span>
          </InlineEmpty>
        )}

        {visibleNotes.length > 0 ? (
          <div className="mt-2.5 flex flex-col gap-1 border-t border-line pt-2">
            <span className="text-[11px] font-medium uppercase tracking-wide text-muted">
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
                <li className="text-muted">
                  … ещё {hiddenNotes} {pluralizeRu(hiddenNotes, "сноска", "сноски", "сносок")} в досье
                </li>
              ) : null}
            </ul>
          </div>
        ) : null}
      </div>
    </section>
  );
}

export default CompanyProfilePanel;
