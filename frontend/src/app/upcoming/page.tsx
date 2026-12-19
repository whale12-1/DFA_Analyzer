import type { Metadata } from "next";
import { UpcomingRadar } from "@/components/upcoming-radar";
import { fetchUpcoming, UPCOMING_FEED_LIMIT, type UpcomingResponse } from "@/lib/api";

export const dynamic = "force-dynamic";

export const metadata: Metadata = {
  title: "Скорые размещения ЦФА: открытые книги и ранние анонсы",
  description:
    "Радар скорых размещений ЦФА из ОИС, Telegram, RSS и веб / Cbonds: открытые книги заявок, объявленные старты и ранние анонсы с рейтингом, риском и G-spread эмитента.",
};

export default async function UpcomingPage() {
  let initialData: UpcomingResponse;
  try {
    initialData = await fetchUpcoming({ limit: UPCOMING_FEED_LIMIT });
  } catch (error) {
    return (
      <div className="panel border-l-2 border-l-risk-high bg-risk-high-bg/50 p-4 text-sm text-risk-high">
        <p className="font-semibold">API недоступен</p>
        <p className="mt-1 text-xs">{error instanceof Error ? error.message : "неизвестная ошибка"}</p>
        <p className="mt-2 text-xs text-muted">
          Проверьте доступность сервиса данных и обновите страницу.
        </p>
      </div>
    );
  }

  return <UpcomingRadar initialData={initialData} />;
}
