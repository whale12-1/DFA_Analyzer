import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { Providers } from "@/app/providers";
import { NavLink } from "@/components/nav-link";
import { UpcomingNavLink } from "@/components/upcoming-nav-link";
import "./globals.css";

export const metadata: Metadata = {
  title: {
    default: "DFA Analyzer — анализатор рынка ЦФА",
    template: "%s — DFA Analyzer",
  },
  description:
    "Скринер цифровых финансовых активов РФ: эффективная доходность (XIRR) до и после НДФЛ, премия к облигациям Мосбиржи, объяснимый риск-скоринг эмитентов.",
  applicationName: "DFA Analyzer",
  openGraph: {
    type: "website",
    locale: "ru_RU",
    siteName: "DFA Analyzer",
    title: "DFA Analyzer — анализатор рынка ЦФА",
    description:
      "Доходность ЦФА до и после налога, премия к облигациям того же эмитента и риск-профиль эмитента в одном экране.",
  },
  robots: { index: true, follow: true },
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="ru" className="h-full antialiased">
      <body className="flex min-h-full flex-col overflow-x-hidden bg-background text-foreground">
        <Providers>
          <header className="sticky top-0 z-30 h-12 border-b border-line bg-background">
            <div className="mx-auto flex h-full w-full max-w-[1440px] items-center justify-between gap-4 px-4 sm:px-6">
              <Link
                href="/"
                className="flex min-w-0 items-center gap-2"
                title="DFA Analyzer — скринер ЦФА"
              >
                <span
                  aria-hidden="true"
                  className="flex h-6 w-6 shrink-0 items-center justify-center rounded bg-accent/15 text-[10px] font-bold tracking-tight text-accent ring-1 ring-inset ring-accent/30"
                >
                  DF
                </span>
                <span className="truncate text-sm font-semibold tracking-tight">DFA Analyzer</span>
                <span className="hidden truncate text-[11px] text-muted sm:inline">
                  рынок ЦФА РФ
                </span>
              </Link>
              <nav
                aria-label="Основная навигация"
                className="flex shrink-0 items-center gap-1 text-[13px]"
              >
                <NavLink href="/">Скринер</NavLink>
                <UpcomingNavLink />
                <a
                  href={`${process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000"}/docs`}
                  target="_blank"
                  rel="noreferrer"
                  className="flex shrink-0 items-center whitespace-nowrap rounded px-2.5 py-1 text-muted transition-colors hover:bg-surface-muted hover:text-foreground"
                >
                  API
                </a>
              </nav>
            </div>
          </header>
          <main className="mx-auto flex w-full min-w-0 max-w-[1440px] flex-1 flex-col px-4 py-4 sm:px-6">
            {children}
          </main>
          <footer className="border-t border-line bg-surface">
            <div className="mx-auto flex w-full max-w-[1440px] flex-wrap items-center justify-between gap-2 px-4 py-3 text-[11px] text-muted sm:px-6">
              <span>
                Аналитический терминал рынка ЦФА РФ. Не является индивидуальной инвестиционной
                рекомендацией.
              </span>
              <span className="text-muted/85">
                Источники: ЦБ РФ · MOEX ISS · ГИР БО · АКРА · Эксперт РА · Федресурс · ОИС
              </span>
            </div>
          </footer>
        </Providers>
      </body>
    </html>
  );
}
