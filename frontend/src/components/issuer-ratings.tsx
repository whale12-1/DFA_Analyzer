/**
 * Блок «Кредитные рейтинги» карточки эмитента (`ratings[]` из API).
 *
 * Официальные реестры АКРА и Эксперт РА: код рейтинга в записи агентства
 * (`AAA(RU)` / `ruAAA`), прогноз, дата последнего действия, признак отзыва и
 * ссылка на первоисточник. Компонент презентационный: группу качества
 * (`quality`) и лучший действующий рейтинг (`best_rating`) считает backend,
 * UI только форматирует и раскрашивает.
 */

import { RatingBadge } from "@/components/badges";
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

  if (items.length === 0) {
    return (
      <section
        aria-label="Кредитные рейтинги"
        className="flex flex-col gap-2 rounded-xl border border-line bg-surface shadow-panel p-4"
      >
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Кредитные рейтинги
        </h2>
        <p className="rounded-md border border-dashed border-line bg-surface-muted px-4 py-3 text-sm text-muted">
          Действующих рейтингов АКРА и Эксперт РА не найдено — скоринг опирается на
          отчётность ГИР БО и факторы риска.
        </p>
      </section>
    );
  }

  return (
    <section
      aria-label="Кредитные рейтинги"
      className="flex flex-col gap-3 rounded-xl border border-line bg-surface shadow-panel p-4"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h2 className="text-sm font-semibold tracking-wide text-muted uppercase">
          Кредитные рейтинги
        </h2>
        <span className="text-xs text-muted">
          действующих: {active.length} из {items.length}
        </span>
      </div>

      <div className="overflow-x-auto rounded-xl border border-line shadow-panel">
        <table className="w-full min-w-[640px] text-sm">
          <thead className="bg-surface-muted">
            <tr className="text-left text-xs text-muted uppercase">
              <th scope="col" className="px-3 py-2 font-semibold">
                Агентство
              </th>
              <th scope="col" className="px-3 py-2 font-semibold">
                Рейтинг
              </th>
              <th scope="col" className="px-3 py-2 font-semibold">
                Прогноз
              </th>
              <th scope="col" className="px-3 py-2 font-semibold">
                Дата действия
              </th>
              <th scope="col" className="px-3 py-2 font-semibold">
                Источник
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((item) => {
              const withdrawn = item.is_withdrawn;
              return (
                <tr
                  key={`${item.agency}-${item.rating}`}
                  className={`border-t border-line ${withdrawn ? "text-muted" : ""}`}
                >
                  <td className="px-3 py-2 align-top font-medium text-foreground">
                    {ratingAgencyLabel(item.agency)}
                  </td>
                  <td className="px-3 py-2 align-top">
                    <RatingBadge
                      rating={item.rating}
                      quality={item.quality}
                      withdrawn={withdrawn}
                    />
                  </td>
                  <td className="px-3 py-2 align-top">
                    {item.outlook ? (
                      <span
                        className={
                          isNegativeOutlook(item.outlook)
                            ? "rounded bg-risk-medium-bg px-1.5 py-0.5 text-[11px] font-medium text-risk-medium ring-1 ring-inset ring-risk-medium/40"
                            : "text-sm text-foreground"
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
                      <span className="text-muted">—</span>
                    )}
                  </td>
                  <td className="tabular px-3 py-2 align-top text-xs">
                    {formatDate(item.rating_date)}
                  </td>
                  <td className="px-3 py-2 align-top text-xs">
                    {item.source_url ? (
                      <a
                        href={item.source_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-muted underline-offset-2 transition-colors hover:text-accent hover:underline"
                        title={`Карточка рейтинга ${ratingAgencyLabel(item.agency)} в первоисточнике`}
                      >
                        реестр агентства ↗
                      </a>
                    ) : (
                      <span className="text-muted">—</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <p className="text-xs text-muted">
        Рейтинги загружаются из официальных реестров АКРА и Эксперт РА; шкалы агентств не
        переводятся друг в друга, сравнение — по группе качества. Отозванный рейтинг
        остаётся в истории и не участвует в скоринге.
        {items.some((item) => item.fetched_at) ? (
          <>
            {" "}
            Обновлено: {formatDateTime(items.find((item) => item.fetched_at)?.fetched_at)}.
          </>
        ) : null}
      </p>
    </section>
  );
}

export default IssuerRatingsPanel;
