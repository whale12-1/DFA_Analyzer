import type { Metadata } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { Providers } from "@/app/providers";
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
      "Доходность ЦФА до и после налога, премия за неликвидность к облигациям того же эмитента и риск-профиль эмитента в одном экране.",
  },
  robots: { index: true, follow: true },
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="ru" className="h-full antialiased">
      <body className="flex min-h-full flex-col bg-background text-foreground">
        <Providers>
          <header className="border-b border-line bg-surface">
            <div className="mx-auto flex w-full max-w-7xl items-center justify-between gap-4 px-4 py-3 sm:px-6">
              <Link href="/" className="flex items-baseline gap-2">
                <span className="text-lg font-semibold tracking-tight">DFA Analyzer</span>
                <span className="hidden text-xs text-muted sm:inline">
                  риск-монитор рынка ЦФА РФ
                </span>
              </Link>
              <nav className="flex items-center gap-4 text-sm">
                <Link href="/" className="text-muted transition-colors hover:text-accent">
                  Скринер
                </Link>
                <UpcomingNavLink />
                <a
                  href={`${process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000"}/docs`}
                  target="_blank"
                  rel="noreferrer"
                  className="text-muted transition-colors hover:text-accent"
                >
                  API
                </a>
              </nav>
            </div>
          </header>
          <main className="mx-auto w-full max-w-7xl flex-1 px-4 py-6 sm:px-6">{children}</main>
          <footer className="border-t border-line bg-surface">
            <div className="mx-auto w-full max-w-7xl px-4 py-4 text-xs text-muted sm:px-6">
              Демонстрационные данные (walking skeleton). Не является инвестиционной
              рекомендацией. Расчёты выполняются на backend в Decimal.
            </div>
          </footer>
        </Providers>
      </body>
    </html>
  );
}
