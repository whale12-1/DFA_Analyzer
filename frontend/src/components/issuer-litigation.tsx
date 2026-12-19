/**
 * Блок «Суды и Федресурс» карточки эмитента.
 *
 * Отображает снимок арбитражных исков (эмитент в роли ответчика) и банкротных
 * сигналов Федресурса. Ноль (`0`) показывается как `0`, отсутствие данных
 * (`null` / `undefined`) — как `—` с поясняющей подсказкой.
 */

import { InlineEmpty, MetricCell, MetricStrip, SectionHeader } from "@/components/ui";
import type { IssuerLitigationSnapshot } from "@/lib/api";
import {
  fedresursStatusLabel,
  formatDate,
  formatDateTime,
  formatMoney,
  formatMoneyCompact,
} from "@/lib/format";

const countFormatter = new Intl.NumberFormat("ru-RU");

function formatCount(value: number | null | undefined): string {
  if (value === null || value === undefined) {
    return "—";
  }
  return countFormatter.format(value);
}

function sourceLabel(source: string): string {
  if (source === "fedresurs") {
    return "Федресурс";
  }
  if (source === "checko") {
    return "Checko";
  }
  if (source === "merged") {
    return "Федресурс и Checko";
  }
  return "Внешний реестр";
}

function sumSubline(value: string | null | undefined): { text: string; title: string } {
  if (value === null || value === undefined) {
    return { text: "—", title: "Сумма исков не получена" };
  }
  return { text: formatMoneyCompact(value), title: formatMoney(value, true) };
}

export function IssuerLitigationPanel({
  snapshot,
}: {
  snapshot: IssuerLitigationSnapshot | null | undefined;
}) {
  if (!snapshot) {
    return (
      <section aria-label="Суды и Федресурс" className="flex flex-col gap-2">
        <SectionHeader title="Суды и Федресурс" />
        <div className="panel px-3.5 py-1">
          <InlineEmpty>
            Снимок арбитражных дел и банкротных уведомлений Федресурса по этому эмитенту ещё не
            загружен.
          </InlineEmpty>
        </div>
      </section>
    );
  }

  const activeBankruptcyCases = snapshot.bankruptcy_cases_active ?? 0;
  const hasBankruptcyStop = snapshot.fedresurs_is_bankrupt || activeBankruptcyCases > 0;
  const intentionsCount = snapshot.fedresurs_debtor_intentions_90d ?? 0;
  const hasIntentionsWarning = !hasBankruptcyStop && intentionsCount > 0;

  const sum90 = sumSubline(snapshot.def_sum_90d);
  const sum180 = sumSubline(snapshot.def_sum_180d);
  const sum365 = sumSubline(snapshot.def_sum_prev_365d);
  const sumActive = sumSubline(snapshot.def_active_sum);

  return (
    <section aria-label="Суды и Федресурс" className="flex flex-col gap-2">
      <SectionHeader
        title="Суды и Федресурс"
        meta={
          <span className="tabular">
            срез {formatDate(snapshot.as_of_date)} · источник: {sourceLabel(snapshot.source)}
          </span>
        }
      />

      <div className="panel overflow-hidden">
        {hasBankruptcyStop ? (
          <div
            role="alert"
            className="border-b border-line border-l-2 border-l-risk-high bg-risk-high-bg/70 px-3.5 py-2.5 text-xs text-risk-high"
          >
            <span className="font-semibold">Банкротный стоп-сигнал:</span>{" "}
            {snapshot.fedresurs_is_bankrupt
              ? "по данным Федресурса эмитент находится в процедуре банкротства или признан банкротом."
              : "выявлены активные банкротные дела."}
            {activeBankruptcyCases > 0 ? (
              <span className="tabular">
                {" "}
                Активных банкротных дел: {formatCount(activeBankruptcyCases)}.
              </span>
            ) : null}
          </div>
        ) : hasIntentionsWarning ? (
          <div
            role="status"
            className="border-b border-line border-l-2 border-l-risk-medium bg-risk-medium-bg/70 px-3.5 py-2.5 text-xs text-risk-medium"
          >
            <span className="font-semibold">Предупреждение:</span> уведомлений кредиторов о
            намерении обратиться с заявлением о банкротстве за 90 дн.:{" "}
            <span className="tabular font-semibold">{formatCount(intentionsCount)}</span>
            {snapshot.fedresurs_last_debtor_intention_date ? (
              <span className="tabular">
                {" "}
                · последнее: {formatDate(snapshot.fedresurs_last_debtor_intention_date)}
              </span>
            ) : null}
            .
          </div>
        ) : null}

        <MetricStrip className="grid-cols-2 lg:grid-cols-4">
          <MetricCell
            label="Иски 90 дн."
            value={formatCount(snapshot.def_count_90d)}
            valueTitle={
              snapshot.def_count_90d == null
                ? "Число исков (ответчик) за 90 дней не получено"
                : "Арбитражные дела за последние 90 дней, где эмитент — ответчик"
            }
            subline={<span title={sum90.title}>{sum90.text}</span>}
          />
          <MetricCell
            label="Иски 180 дн."
            value={formatCount(snapshot.def_count_180d)}
            valueTitle={
              snapshot.def_count_180d == null
                ? "Число исков (ответчик) за 180 дней не получено"
                : "Арбитражные дела за последние 180 дней, где эмитент — ответчик"
            }
            subline={<span title={sum180.title}>{sum180.text}</span>}
          />
          <MetricCell
            label="База (пред. 365 дн.)"
            value={formatCount(snapshot.def_count_prev_365d)}
            valueTitle={
              snapshot.def_count_prev_365d == null
                ? "Базовая линия за предыдущие 365 дней не получена"
                : "Число дел (ответчик) за предыдущие 365 дней"
            }
            subline={<span title={sum365.title}>{sum365.text}</span>}
          />
          <MetricCell
            label="Активные дела"
            value={formatCount(snapshot.def_active_count)}
            valueTitle={
              snapshot.def_active_count == null
                ? "Число активных незавершённых дел не получено"
                : "Незавершённые арбитражные дела, где эмитент — ответчик"
            }
            subline={<span title={sumActive.title}>{sumActive.text}</span>}
          />
        </MetricStrip>

        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t border-line bg-surface-muted/30 px-3.5 py-2 text-[11px] text-muted">
          <span>
            Статус Федресурса:{" "}
            <span
              className="text-foreground"
              title={
                snapshot.fedresurs_status_code
                  ? undefined
                  : "Код статуса в Федресурсе / ЕГРЮЛ не получен"
              }
            >
              {fedresursStatusLabel(snapshot.fedresurs_status_code)}
            </span>
          </span>
          <span className="tabular">
            Банкротные дела:{" "}
            <span
              className={activeBankruptcyCases > 0 ? "font-medium text-risk-high" : "text-foreground"}
              title={
                snapshot.bankruptcy_cases_active == null
                  ? "Сведения о банкротных делах не получены"
                  : undefined
              }
            >
              {formatCount(snapshot.bankruptcy_cases_active)}
            </span>
          </span>
          {snapshot.material_threshold_used !== null &&
          snapshot.material_threshold_used !== undefined ? (
            <span
              className="tabular"
              title={`Точный порог существенности: ${formatMoney(snapshot.material_threshold_used, true)}`}
            >
              Порог существенности:{" "}
              <span className="text-foreground">
                {formatMoneyCompact(snapshot.material_threshold_used)}
              </span>
            </span>
          ) : null}
          <span className="tabular">Срез: {formatDate(snapshot.as_of_date)}</span>
          <span className="tabular">Обновлено: {formatDateTime(snapshot.fetched_at)}</span>
          <span>Источник: {sourceLabel(snapshot.source)}</span>
        </div>
      </div>
    </section>
  );
}

export default IssuerLitigationPanel;
