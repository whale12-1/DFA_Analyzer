/**
 * Блок «Кредитные рейтинги» карточки эмитента (`ratings[]` из API).
 *
 * Официальные реестры АКРА и Эксперт РА: код рейтинга в записи агентства,
 * прогноз, дата действия, признак отзыва и ссылка на первоисточник.
 */

import { RatingBadge } from "@/components/badges";
import { InlineEmpty, SectionHeader } from "@/components/ui";
import type { IssuerRatingItem } from "@/lib/api";
import {
  formatDate,
  formatDateTime,
  isNegativeOutlook,
  ratingAgencyLabel,
} from "@/lib/format";

export function IssuerRatingsPanel({
  ratings,
}: {
  ratings: IssuerRatingItem[] | null | undefined;
}) {
  const items = ratings ?? [];
  const active = items.filter((item) => !item.is_withdrawn);
  const updatedAt = items.find((item) => item.fetched_at)?.fetched_at;

  return (
    <section aria-label="Кредитные рейтинги" className="flex flex-col gap-2">
      <SectionHeader
        title="Кредитные рейтинги"
        meta={
          items.length > 0 ? (
            <span className="tabular">
              действующих: {active.length} из {items.length}
              {updatedAt ? ` · ${formatDateTime(updatedAt)}` : ""}
            </span>
          ) : undefined
        }
      />

      {items.length === 0 ? (
        <div className="panel px-3.5 py-1">
          <InlineEmpty>
            Действующих рейтингов АКРА и Эксперт РА не найдено — скоринг опирается на отчётность и
            факторы риска.
          </InlineEmpty>
        </div>
      ) : (
        <div className="panel overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full min-w-[520px] text-xs">
              <thead className="bg-surface-muted/70">
                <tr className="text-left text-[11px] uppercase tracking-wide text-muted">
                  <th scope="col" className="px-3 py-2 font-medium">
                    Агентство
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    Рейтинг
                  </th>
                  <th scope="col" className="px-3 py-2 font-medium">
                    Прогноз
                  </th>
                  <th scope="col" className="px-3 py-2 text-right font-medium">
                    Дата действия
                  </th>
                  <th scope="col" className="px-3 py-2 text-right font-medium">
                    Источник
                  </th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line">
                {items.map((item) => {
                  const withdrawn = item.is_withdrawn;
                  return (
                    <tr
                      key={`${item.agency}-${item.rating}`}
                      className={`transition-colors hover:bg-surface-hover/50 ${
                        withdrawn ? "text-muted" : ""
                      }`}
                    >
                      <td className="px-3 py-2 font-medium text-foreground">
                        {ratingAgencyLabel(item.agency)}
                      </td>
                      <td className="px-3 py-2">
                        <RatingBadge
                          rating={item.rating}
                          quality={item.quality}
                          withdrawn={withdrawn}
                        />
                      </td>
                      <td className="px-3 py-2">
                        {item.outlook ? (
                          <span
                            className={
                              isNegativeOutlook(item.outlook)
                                ? "inline-flex rounded bg-risk-medium-bg px-1.5 py-0.5 text-[11px] font-medium text-risk-medium ring-1 ring-inset ring-risk-medium/40"
                                : "text-foreground"
                            }
                            title={
                              isNegativeOutlook(item.outlook)
                                ? "Прогноз предполагает возможный пересмотр рейтинга вниз"
                                : "Прогноз по рейтингу"
                            }
                          >
                            {item.outlook}
                          </span>
                        ) : (
                          <span className="text-muted" title="Прогноз не указан">
                            —
                          </span>
                        )}
                      </td>
                      <td className="tabular whitespace-nowrap px-3 py-2 text-right text-foreground">
                        {formatDate(item.rating_date)}
                      </td>
                      <td className="whitespace-nowrap px-3 py-2 text-right">
                        {item.source_url ? (
                          <a
                            href={item.source_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="text-accent underline-offset-2 hover:underline"
                            title={`Карточка рейтинга ${ratingAgencyLabel(item.agency)} в первоисточнике`}
                          >
                            реестр ↗
                          </a>
                        ) : (
                          <span className="text-muted" title="Ссылка на реестр отсутствует">
                            —
                          </span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <p className="border-t border-line bg-surface-muted/25 px-3.5 py-2 text-[11px] text-muted">
            Шкалы АКРА и Эксперт РА не переводятся друг в друга; сравнение выполняется по группе
            качества. Отозванные рейтинги сохраняются в истории и не участвуют в скоринге.
          </p>
        </div>
      )}
    </section>
  );
}

export default IssuerRatingsPanel;
