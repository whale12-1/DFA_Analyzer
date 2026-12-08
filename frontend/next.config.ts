import type { NextConfig } from "next";

/**
 * Конфигурация Next.js (App Router).
 *
 * `cacheComponents` намеренно выключен на этом этапе: скринер ЦФА всегда
 * показывает актуальные данные из FastAPI, поэтому страницы рендерятся
 * динамически (`fetch(..., { cache: "no-store" })`). Кэширование и PPR —
 * оптимизация следующего этапа (см. docs/project-status.md).
 */
const nextConfig: NextConfig = {
  reactStrictMode: true,
  cacheComponents: false,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
