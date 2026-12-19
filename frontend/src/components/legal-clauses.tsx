/**
 * Блок «Условия и подводные камни из PDF»: плоский список юридических оговорок
 * с дословной цитатой и номером страницы решения о выпуске.
 *
 * Компонент презентационный: значения `detected`, `quote`, `page` приходят
 * из API (результат детерминированного разбора PDF).
 */

import { InlineEmpty } from "@/components/ui";
import type { LegalClauseItem } from "@/lib/api";
import { LEGAL_CLAUSE_LABELS } from "@/lib/format";

function statusLabel(clause: LegalClauseItem): string {
  if (clause.detected === true) {
    return "обнаружено";
  }
  if (clause.detected === false) {
    return "исключено";
  }
  return "не упомянуто";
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
      <div className="panel px-3.5 py-1">
        <InlineEmpty>
          Юридические оговорки не извлечены: текстовый слой PDF отсутствует или документ решения о
          выпуске недоступен.
        </InlineEmpty>
      </div>
    );
  }

  const detectedClauses = clauses.filter((clause) => clause.detected === true);
  const quietClauses = clauses.filter((clause) => clause.detected !== true);

  return (
    <div className="panel divide-y divide-line overflow-hidden">
      {detectedClauses.map((clause) => (
        <article
          key={clause.code}
          data-clause-code={clause.code}
          className="flex flex-col gap-2 border-l-2 border-l-risk-medium bg-risk-medium-bg/20 px-3.5 py-3"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
              <h3 className="text-sm font-medium text-foreground">{clause.title}</h3>
              <span className="text-[11px] text-muted">
                {LEGAL_CLAUSE_LABELS[clause.code] ?? "Юридическая оговорка"}
              </span>
            </div>
            <div className="flex items-center gap-2 text-[11px]">
              {clause.page ? (
                <span className="tabular text-muted" title="Страница PDF «Решение о выпуске»">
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
                  PDF ↗
                </a>
              ) : null}
              <span className="rounded bg-risk-medium-bg px-1.5 py-0.5 font-medium text-risk-medium ring-1 ring-inset ring-risk-medium/30">
                {statusLabel(clause)}
              </span>
            </div>
          </div>

          {clause.quote ? (
            <blockquote className="border-l border-line-strong pl-3 text-xs leading-relaxed text-foreground/90">
              «{clause.quote}»
            </blockquote>
          ) : (
            <p className="text-xs text-muted">Дословная цитата не извлечена.</p>
          )}
        </article>
      ))}

      {quietClauses.map((clause) => (
        <details
          key={clause.code}
          data-clause-code={clause.code}
          className="group"
        >
          <summary className="flex cursor-pointer list-none items-center justify-between gap-2 px-3.5 py-2 text-xs transition-colors hover:bg-surface-hover/50">
            <div className="flex min-w-0 items-baseline gap-2">
              <span className="text-[10px] text-muted transition-transform group-open:rotate-90">
                ▸
              </span>
              <span className="truncate font-medium text-foreground/85">{clause.title}</span>
              <span className="hidden text-[11px] text-muted sm:inline">
                {LEGAL_CLAUSE_LABELS[clause.code] ?? "Юридическая оговорка"}
              </span>
            </div>
            <div className="flex shrink-0 items-center gap-2 text-[11px] text-muted">
              {clause.page ? (
                <span className="tabular" title="Страница PDF «Решение о выпуске»">
                  стр. {clause.page}
                </span>
              ) : null}
              <span className="rounded bg-surface-muted px-1.5 py-0.5 ring-1 ring-inset ring-line">
                {statusLabel(clause)}
              </span>
            </div>
          </summary>

          <div className="flex flex-col gap-1.5 border-t border-line/60 bg-surface-muted/25 px-3.5 py-2.5 pl-7 text-xs">
            {clause.quote ? (
              <blockquote className="border-l border-line-strong pl-3 leading-relaxed text-muted">
                «{clause.quote}»
              </blockquote>
            ) : (
              <p className="text-muted">
                {clause.detected === false
                  ? "В документе прямо исключено без дополнительной цитаты."
                  : "Цитата не найдена: оговорка в решении о выпуске не упоминается."}
              </p>
            )}
            {documentUrl ? (
              <a
                href={documentUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="w-fit text-[11px] text-accent underline-offset-2 hover:underline"
                title="Открыть оригинал PDF «Решение о выпуске»"
              >
                открыть оригинал PDF ↗
              </a>
            ) : null}
          </div>
        </details>
      ))}
    </div>
  );
}

export default LegalClauses;
