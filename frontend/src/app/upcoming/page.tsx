import type { Metadata } from "next";
import { UpcomingRadar } from "@/components/upcoming-radar";
import { fetchUpcoming, UPCOMING_FEED_LIMIT, type UpcomingResponse } from "@/lib/api";

// Радар всегда показывает актуальные данные: страница рендерится на каждый запрос.
export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Скорые размещения ЦФА: открытые книги и ранние анонсы",
  description:
    "Радар скорых размещений цифровых финансовых активов: открытые книги заявок, объявленные старты и ранние анонсы из Telegram и RSS с рейтингом, риском и G-spread эмитента.",
};

/**
 * Страница `/upcoming`: SSR-обёртка над радаром скорых размещений.
 *
 * Первичная лента, счётчики стадий и статусы источников приходят из
 * `GET /api/v1/upcoming` на сервере; дальше фильтры и ручное обновление
 * работают в клиентском компоненте через TanStack Query. Next.js не ходит
 * в БД и не пересчитывает финансовые величины.
 */
export default async function UpcomingPage() {
  let initialData: UpcomingResponse;
  try {
    initialData = await fetchUpcoming({ limit: UPCOMING_FEED_LIMIT });
  } catch (error) {
    return (
      <div className="rounded-xl border border-risk-high/40 bg-risk-high-bg p-4 text-sm text-risk-high">
        <p className="font-semibold">API недоступен</p>
        <p className="mt-1">{error instanceof Error ? error.message : "неизвестная ошибка"}</p>
        <p className="mt-2 text-xs">
          Запустите backend: <code className="font-mono">./scripts/dev.ps1 backend</code> (ожидается
          http://127.0.0.1:8000) и обновите страницу.
        </p>
      </div>
    );
  }

  return <UpcomingRadar initialData={initialData} />;
}