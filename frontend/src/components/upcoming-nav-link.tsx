"use client";

/**
 * Пункт верхнего меню «Скорые размещения» с числовым бейджем.
 *
 * Бейдж показывает количество открытых книг (`counts.open_book`), а если их
 * нет — общее число записей радара (`counts.total`). Данные подтягиваются
 * лёгким запросом (`limit=1`) уже после гидратации: шапка не блокирует рендер
 * страницы и не делает layout динамическим, а при недоступном API бейдж просто
 * не показывается.
 */

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { fetchUpcoming } from "@/lib/api";

export function UpcomingNavLink() {
  const { data } = useQuery({
    queryKey: ["upcoming", "badge"],
    queryFn: () => fetchUpcoming({ limit: 1 }),
    staleTime: 60_000,
  });

  const openBook = data?.counts.open_book ?? 0;
  const total = data?.counts.total ?? 0;
  const badge = data ? (openBook > 0 ? openBook : total) : null;
  const hint =
    badge === null
      ? undefined
      : openBook > 0
        ? `Открытых книг: ${openBook}`
        : `Записей радара: ${total}`;

  return (
    <Link
      href="/upcoming"
      className="flex items-center gap-1.5 text-muted transition-colors hover:text-accent"
    >
      Скорые размещения
      {badge !== null ? (
        <span
          title={hint}
          className="tabular rounded-full bg-accent/10 px-1.5 text-[11px] font-semibold text-accent ring-1 ring-inset ring-accent/20"
        >
          {badge}
        </span>
      ) : null}
    </Link>
  );
}