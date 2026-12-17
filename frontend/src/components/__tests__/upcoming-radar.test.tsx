import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type {
  UpcomingIssuer,
  UpcomingItem,
  UpcomingQuery,
  UpcomingResponse,
  UpcomingSyncResponse,
} from "@/lib/api";

vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: unknown; children: ReactNode }) => (
    <a href={typeof href === "string" ? href : "#"} {...props}>
      {children}
    </a>
  ),
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return { ...actual, fetchUpcoming: vi.fn(), syncUpcoming: vi.fn() };
});

import { UpcomingRadar } from "@/components/upcoming-radar";
import { ApiError, fetchUpcoming, syncUpcoming } from "@/lib/api";

function issuer(overrides: Partial<UpcomingIssuer> = {}): UpcomingIssuer {
  return {
    issuer_id: 1,
    issuer_inn: "7707083893",
    issuer_name: "ПАО Сбербанк",
    credit_rating: "AAA(RU)",
    risk_level: "low",
    risk_score: 0,
    moex_bond_gspread_bps: "120.000000",
    has_cached_audit: true,
    ...overrides,
  };
}

function item(overrides: Partial<UpcomingItem> = {}): UpcomingItem {
  return {
    stage: "open_book",
    source_kind: "ois",
    source_name: "Сбер (Цифровые активы)",
    source_url: "https://sber.example/issues/1",
    title: "ЦФА Сбербанк · 2026",
    issuer: issuer(),
    ois_slug: "sber",
    ois_name: "Сбер (Цифровые активы)",
    issue_id: 403,
    external_id: "SBER-1",
    rate_text: "КС + 3%",
    volume_rub: "100000000.00",
    qualified_only: false,
    maturity_date: "2027-06-15",
    term_days: 180,
    days_left: 0,
    hours_left: 3,
    announcement_links: [
      {
        source_kind: "telegram",
        source_name: "tg:cfa_rf",
        source_url: "https://t.me/cfa_rf/1234",
        stage: "early_announcement",
      },
    ],
    ...overrides,
  };
}

const noIssuer: UpcomingIssuer = {
  issuer_id: null,
  issuer_inn: null,
  issuer_name: null,
  credit_rating: null,
  risk_level: null,
  risk_score: null,
  moex_bond_gspread_bps: null,
  has_cached_audit: false,
};

const initialResponse: UpcomingResponse = {
  items: [
    item(),
    item({
      stage: "scheduled",
      source_name: "Токеон",
      source_url: "https://tokeon.example/issues/mdb3",
      title: "MDB3-01-2026",
      issuer: issuer({
        issuer_id: 2,
        issuer_inn: "7710140679",
        issuer_name: "ООО «Тестовый эмитент»",
        credit_rating: null,
        risk_level: "medium",
        risk_score: 4,
        moex_bond_gspread_bps: null,
        has_cached_audit: false,
      }),
      ois_slug: "tokeon",
      ois_name: "Токеон",
      issue_id: 512,
      external_id: "MDB3-01-2026",
      rate_text: null,
      expected_rate_pct: "19.5000",
      volume_rub: null,
      qualified_only: true,
      days_left: 8,
      hours_left: 0,
      announcement_links: [],
    }),
    item({
      stage: "early_announcement",
      source_kind: "telegram",
      source_name: "tg:cfa_rf",
      source_url: "https://t.me/cfa_rf/99",
      title: "Ожидается выпуск ЦФА для неквалов",
      issuer: noIssuer,
      ois_slug: null,
      ois_name: null,
      issue_id: null,
      announcement_id: 77,
      external_id: "tg-77",
      rate_text: null,
      volume_rub: null,
      qualified_only: null,
      maturity_date: null,
      term_days: null,
      days_left: null,
      hours_left: null,
      published_at: "2026-12-12T09:00:00Z",
      announcement_links: [],
    }),
  ],
  counts: { total: 3, open_book: 1, scheduled: 1, early_announcement: 1 },
  sources_status: [
    {
      source_kind: "telegram",
      source_name: "tg:cfa_rf",
      status: "success",
      last_run_at: "2026-12-14T07:00:00Z",
      records_processed: 12,
      error_message: null,
    },
    {
      source_kind: "rss",
      source_name: "rss:cbr.ru/RssNews",
      status: "failed",
      last_run_at: "2026-12-14T07:00:00Z",
      records_processed: 0,
      error_message: "HTTP 503",
    },
  ],
  limit: 200,
  offset: 0,
  generated_at: "2026-12-14T08:00:00Z",
};

const syncOk: UpcomingSyncResponse = {
  dry_run: false,
  sources: [
    {
      source_kind: "telegram",
      source_name: "tg:cfa_rf",
      available: true,
      status: "ok",
      posts_checked: 5,
      announcements: 1,
      new_saved: 1,
      updated: 0,
      matched_issuers: 1,
      matched_issues: 0,
    },
  ],
  posts_checked: 5,
  announcements: 1,
  new_saved: 1,
  updated: 0,
  matched_issuers: 1,
  matched_issues: 0,
  generated_at: "2026-12-14T09:00:00Z",
};

function renderRadar(response: UpcomingResponse = initialResponse) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <UpcomingRadar initialData={response} />
    </QueryClientProvider>,
  );
}

function allCalls(): UpcomingQuery[] {
  return vi.mocked(fetchUpcoming).mock.calls.map(([query]) => query ?? {});
}

describe("UpcomingRadar: лента скорых размещений", () => {
  beforeEach(() => {
    vi.mocked(fetchUpcoming).mockReset();
    vi.mocked(fetchUpcoming).mockResolvedValue(initialResponse);
    vi.mocked(syncUpcoming).mockReset();
  });

  it("группирует ленту по срочности и показывает бейджи, рейтинг и G-spread", () => {
    renderRadar();

    expect(screen.getByRole("heading", { name: "Идёт сбор заявок" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Скоро старт" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Ранние анонсы" })).toBeInTheDocument();

    // Обратный отсчёт: меньше суток — срочный бейдж, больше — спокойный.
    expect(screen.getByText("Осталось 3 ч")).toBeInTheDocument();
    expect(screen.getByTitle("До конца или начала сбора меньше 24 часов")).toBeInTheDocument();
    expect(screen.getByText("До старта 8 дн")).toBeInTheDocument();

    // Риск-контекст из БД.
    expect(screen.getByText("AAA(RU)")).toBeInTheDocument();
    expect(screen.getByText(/G-spread \+120 б\.п\./)).toBeInTheDocument();
    expect(screen.getByText("Есть аудит")).toBeInTheDocument();
    expect(screen.getByTitle("Уровень риска: низкий")).toBeInTheDocument();
    expect(screen.getByText("балл 0")).toBeInTheDocument();

    // Параметры: ставка текстом, ставка из анонса и честная подпись без PDF.
    expect(screen.getByText("КС + 3%")).toBeInTheDocument();
    expect(screen.getByText("19,50%")).toBeInTheDocument();
    expect(screen.getByText("Условия до выхода PDF")).toBeInTheDocument();

    // Ссылки на эмитента, выпуск и источники.
    expect(screen.getByRole("link", { name: "ПАО Сбербанк" })).toHaveAttribute(
      "href",
      "/issuers/7707083893",
    );
    expect(screen.getByRole("link", { name: "ЦФА Сбербанк · 2026" })).toHaveAttribute(
      "href",
      "/issues/403",
    );
    expect(screen.getByRole("link", { name: /Каталог Сбер/i })).toHaveAttribute(
      "href",
      "https://sber.example/issues/1",
    );
    expect(screen.getByRole("link", { name: "tg:cfa_rf" })).toHaveAttribute(
      "href",
      "https://t.me/cfa_rf/1234",
    );
    expect(screen.getByRole("link", { name: /Источник tg:cfa_rf/i })).toHaveAttribute(
      "href",
      "https://t.me/cfa_rf/99",
    );
    expect(screen.getAllByRole("link", { name: "Досье эмитента →" })).toHaveLength(2);
  });

  it("показывает счётчики стадий и раскрывает статус источников с ошибкой", () => {
    renderRadar();

    const counters = screen.getByRole("group", { name: "Счётчики по стадиям" });
    expect(within(counters).getByRole("button", { name: "Идёт сбор 1" })).toBeInTheDocument();
    expect(within(counters).getByRole("button", { name: "Скоро старт 1" })).toBeInTheDocument();
    expect(within(counters).getByRole("button", { name: "Ранние анонсы 1" })).toBeInTheDocument();

    // Backend отдаёт статус прогона `success` — он тоже считается доступностью.
    const sourcesButton = screen.getByRole("button", {
      name: /Источники анонсов: 1 из 2 доступны/,
    });
    expect(screen.getByText(/Не отвечают: rss:cbr\.ru\/RssNews/)).toBeInTheDocument();
    fireEvent.click(sourcesButton);
    expect(screen.getByText("HTTP 503")).toBeInTheDocument();
    expect(screen.getByText("доступен")).toBeInTheDocument();
    expect(screen.getByText("ошибка")).toBeInTheDocument();
  });

  it("фильтры стадии, источника, неквалов и поиска уходят в API", async () => {
    renderRadar();

    const stageGroup = screen.getByRole("group", { name: "Стадия размещения" });
    fireEvent.click(within(stageGroup).getByRole("button", { name: "Идёт сбор" }));
    await waitFor(() => {
      expect(allCalls().some((query) => query.stage === "open_book")).toBe(true);
    });

    const sourceGroup = screen.getByRole("group", { name: "Источник анонсов" });
    fireEvent.click(within(sourceGroup).getByRole("button", { name: "Telegram" }));
    await waitFor(() => {
      expect(
        allCalls().some((query) => query.stage === "open_book" && query.sourceKind === "telegram"),
      ).toBe(true);
    });

    fireEvent.click(screen.getByLabelText("Доступно неквалам"));
    await waitFor(() => {
      expect(
        allCalls().some((query) => query.onlyNonQual === true && query.sourceKind === "telegram"),
      ).toBe(true);
    });

    fireEvent.change(screen.getByLabelText("Поиск"), { target: { value: "сбер" } });
    await waitFor(() => {
      expect(
        allCalls().some(
          (query) =>
            query.search === "сбер" &&
            query.onlyNonQual === true &&
            query.stage === "open_book" &&
            query.limit === 200,
        ),
      ).toBe(true);
    });

    fireEvent.change(screen.getByLabelText("Площадка ОИС"), { target: { value: "tokeon" } });
    await waitFor(() => {
      expect(allCalls().some((query) => query.ois === "tokeon")).toBe(true);
    });
    expect(screen.getByRole("option", { name: "Токеон" })).toBeInTheDocument();
  });

  it("фильтр источника «Веб / Cbonds» уходит в API как source_kind=web", async () => {
    renderRadar();

    const sourceGroup = screen.getByRole("group", { name: "Источник анонсов" });
    fireEvent.click(within(sourceGroup).getByRole("button", { name: "Веб / Cbonds" }));

    await waitFor(() => {
      expect(allCalls().some((query) => query.sourceKind === "web")).toBe(true);
    });
    expect(within(sourceGroup).getByRole("button", { name: "Веб / Cbonds" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("карточка веб-анонса (Cbonds) и новой площадки подписана коротким бейджем", () => {
    const webResponse: UpcomingResponse = {
      ...initialResponse,
      items: [
        item({
          stage: "early_announcement",
          source_kind: "web",
          source_name: "web:cbonds",
          source_url: "https://cbonds.ru/event/1",
          title: "Крупный эмитент анонсировал выпуск ЦФА",
          issue_id: null,
          ois_slug: null,
          ois_name: null,
          issuer: noIssuer,
          announcement_id: 91,
          external_id: "web-91",
        }),
        item({
          stage: "scheduled",
          source_kind: "ois",
          source_name: "Газпромбанк",
          source_url: "https://gazprombank.example/issue/1",
          title: "ГПБ-01-2026",
          issuer: noIssuer,
          ois_slug: "gazprombank",
          ois_name: "Газпромбанк",
          issue_id: 777,
          external_id: "GPB-1",
          announcement_links: [],
        }),
      ],
      counts: { total: 2, open_book: 0, scheduled: 1, early_announcement: 1 },
    };
    renderRadar(webResponse);

    // Бейдж-тип источника на карточке веб-анонса и отдельная опция фильтра.
    expect(screen.getAllByText("Веб / Cbonds").length).toBeGreaterThanOrEqual(2);
    // Короткий бейдж новой площадки Газпромбанка (и в карточке, и в фильтре ОИС).
    expect(screen.getAllByText("ГПБ").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByRole("option", { name: "ГПБ" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Источник web:cbonds/i })).toHaveAttribute(
      "href",
      "https://cbonds.ru/event/1",
    );
    const sourceGroup = screen.getByRole("group", { name: "Источник анонсов" });
    expect(within(sourceGroup).getByRole("button", { name: "Веб / Cbonds" })).toBeInTheDocument();
  });

  it("кнопка «Обновить радар» вызывает POST /upcoming/sync и перечитывает ленту", async () => {
    vi.mocked(syncUpcoming).mockResolvedValue(syncOk);
    renderRadar();
    const callsBefore = vi.mocked(fetchUpcoming).mock.calls.length;

    fireEvent.click(screen.getByRole("button", { name: "Обновить радар" }));

    await waitFor(() => expect(syncUpcoming).toHaveBeenCalledTimes(1));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Радар обновлён: анонсов 1, новых 1, обновлено 0, проверено публикаций 5",
    );
    await waitFor(() => {
      expect(vi.mocked(fetchUpcoming).mock.calls.length).toBeGreaterThan(callsBefore);
    });
  });

  it("503 от POST /upcoming/sync показывается понятной ошибкой", async () => {
    vi.mocked(syncUpcoming).mockRejectedValue(
      new ApiError(503, "Запрос /api/v1/upcoming/sync завершился с кодом 503"),
    );
    renderRadar();

    fireEvent.click(screen.getByRole("button", { name: "Обновить радар" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/сбор анонсов отключён настройками радара/i);
    expect(alert).not.toHaveTextContent(/завершился с кодом/);
  });
});
