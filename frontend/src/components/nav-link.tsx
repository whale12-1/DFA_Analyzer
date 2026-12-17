"use client";

/**
 * Пункт верхней навигации с активным состоянием (`aria-current="page"`).
 *
 * Активность определяется по `usePathname`: точное совпадение для главной и
 * вложенные маршруты для разделов (`/upcoming`, `/issuers/...`). Классы
 * вынесены в {@link navLinkClass}, чтобы их же использовала ссылка радара с
 * бейджем (`UpcomingNavLink`).
 */

import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

/** Активна ли ссылка: главная — только точно, раздел — сам и его подмаршруты. */
export function isNavActive(pathname: string | null, href: string): boolean {
  if (!pathname) {
    return false;
  }
  if (href === "/") {
    return pathname === "/";
  }
  return pathname === href || pathname.startsWith(`${href}/`);
}

/** Единый стиль пункта навигации: активный — приподнятая плашка, иначе спокойный текст. */
export function navLinkClass(active: boolean): string {
  return `flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 py-1.5 text-sm transition-colors ${
    active
      ? "bg-surface-muted font-medium text-foreground ring-1 ring-inset ring-line"
      : "text-muted hover:bg-surface-muted/70 hover:text-foreground"
  }`;
}

export function NavLink({ href, children }: { href: string; children: ReactNode }) {
  const pathname = usePathname();
  const active = isNavActive(pathname, href);
  return (
    <Link href={href} aria-current={active ? "page" : undefined} className={navLinkClass(active)}>
      {children}
    </Link>
  );
}
