/**
 * Блок «Условия и подводные камни из PDF»: карточки юридических оговорок
 * с короткой точной цитатой и номером страницы документа.
 *
 * Компонент презентационный: значения `detected`, `quote`, `page` приходят
 * из API (результат детерминированного разбора PDF), UI ничего не додумывает.
 */

import type { LegalClauseItem } from "@/lib/api";
import { LEGAL_CLAUSE_LABELS } from "@/lib/format";

type ClauseStyle = {
  /** Подпись статуса оговорки. */
  status: string;
  /** Классы плашки. */
  className: string;
  badgeClassName: string;
};

function styleFor(clause: LegalClauseItem): ClauseStyle {
  if (clause.detected === true) {
    return {
      status: "обнаружено в документе",
      className: "border-risk-medium/40 bg-risk-medium-bg/40",
      badgeClassName: "bg-risk-medium-bg text-risk-medium ring-risk-medium/30",
    };
  }
  if (clause.detected === false) {
    return {
      status: "прямо исключено в документе",
      className: "border-line bg-surface",
      badgeClassName: "bg-surface-muted text-muted ring-line",
    };
  }
  return {
    status: "не упомянуто",
    className: "border-dashed border-line bg-surface",
    badgeClassName: "bg-surface-muted text-muted ring-line",
  };
}

export function LegalClauses({
  clauses,
  documentUrl,
}: {
  clauses: LegalClauseItem[];
  documentUrl?: string | null;
}) {
  if (clauses.length === 0) {
    return (
      <p className="rounded-lg border border-dashed border-line bg-surface px-4 py-6 text-sm text-muted">
        Юридические оговорки не извлекались: для выпуска нет разобранного PDF решения.
      </p>
    );
  }

  return (
    <div className="grid gap-3 lg:grid-cols-2">
      {clauses.map((clause) => {
        const style = styleFor(clause);
        return (
          <article
            key={clause.code}
            className={`flex flex-col gap-2 rounded-lg border p-4 ${style.className}`}
          >
            <div className="flex flex-wrap items-start justify-between gap-2">
              <h3 className="text-sm font-semibold text-foreground">
                {clause.title}
              </h3>
              <span
                className={`rounded px-1.5 py-0.5 text-[11px] ring-1 ring-inset ${style.badgeClassName}`}
              >
                {style.status}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-muted">
              <span>{LEGAL_CLAUSE_LABELS[clause.code] ?? clause.code}</span>
              {clause.page ? (
                <span className="tabular" title="Страница PDF «Решение о выпуске»">
                  стр. {clause.page}
                </span>
              ) : null}
              {documentUrl ? (
                <a
                  href={documentUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="text-accent underline-offset-2 hover:underline"
                  title="Открыть оригинал PDF «Решение о выпуске»"
                >
                  открыть оригинал PDF ↗
                </a>
              ) : null}
            </div>
            {clause.quote ? (
              <blockquote className="border-l-2 border-line pl-3 text-xs leading-relaxed text-foreground">
                «{clause.quote}»
              </blockquote>
            ) : (
              <p className="text-xs text-muted">
                Цитата не найдена: оговорка в документе не упоминается.
              </p>
            )}
          </article>
        );
      })}
    </div>
  );
}

export default LegalClauses;
