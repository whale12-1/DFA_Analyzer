import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { IssuerAuditResponse } from "@/lib/api";

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    fetchIssuerAudit: vi.fn(),
    generateIssuerAudit: vi.fn(),
    uploadIssuerAuditReport: vi.fn(),
  };
});

import { IssuerAuditPanel } from "@/components/issuer-audit-panel";
import {
  IssuerAuditUnavailableError,
  IssuerAuditUploadError,
  fetchIssuerAudit,
  generateIssuerAudit,
  uploadIssuerAuditReport,
} from "@/lib/api";

function auditResponse(overrides: Partial<IssuerAuditResponse> = {}): IssuerAuditResponse {
  return {
    issuer_id: 9,
    issuer_inn: "9704168849",
    issuer_name: "ПАО «СТГ»",
    status: "ready",
    prompt_version: "v1",
    source_doc_hash: "abc123",
    is_stale: false,
    cached: true,
    fallback_reason: null,
    report: {
      risk_level: "medium",
      summary: "Аудит показал умеренный риск по кредитному портфелю.",
      red_flags: [
        {
          text: "Рост долговой нагрузки",
          quote: "кредиты и займы выросли на 30%",
          source_section: "debt",
          page: 4,
          quote_verified: true,
          note: null,
        },
        {
          text: "Сомнительная оговорка",
          quote: "фраза, которой нет в отчёте",
          source_section: "going_concern",
          page: 7,
          quote_verified: false,
          note: "цитата не найдена в тексте",
        },
      ],
      related_party_notes: ["Сделки со связанными сторонами"],
      contingent_liabilities_notes: ["Поручительства на 1 млрд ₽"],
      audit_opinion_notes: ["Аудиторское заключение без модификаций"],
      fragments: [{ section: "debt", title: "Кредиты и ковенанты", pages: [3, 4], chars: 1200 }],
      source: "ollama",
      model_name: "qwen2.5:14b",
      prompt_version: "v1",
      generation_ms: 146224,
      generated_at: "2026-12-13T10:00:00Z",
    },
    sources: [
      {
        raw_document_id: 1,
        kind: "girbo_excerpt",
        name: "girbo-excerpt-2025.txt",
        period_key: "2025",
        doc_hash: "doc-hash",
        media_type: "text/plain",
        fetched_at: "2026-12-13T09:00:00Z",
      },
    ],
    disclosure: {
      checked: true,
      available: false,
      reason: "forbidden",
      companies_found: 0,
      checked_at: "2026-12-13T09:00:00Z",
      source_url: "https://e-disclosure.ru",
    },
    disclaimer: "Не является инвестиционной рекомендацией.",
    generated_at: "2026-12-13T10:00:00Z",
    ...overrides,
  };
}

function renderPanel() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <IssuerAuditPanel issuerId={9} />
    </QueryClientProvider>,
  );
}

describe("IssuerAuditPanel: ИИ-аудит отчётности эмитента", () => {
  beforeEach(() => {
    vi.mocked(fetchIssuerAudit).mockReset();
    vi.mocked(generateIssuerAudit).mockReset();
    vi.mocked(uploadIssuerAuditReport).mockReset();
  });

  it("показывает сохранённый аудит из кэша и бейджи цитат", async () => {
    vi.mocked(fetchIssuerAudit).mockResolvedValue(auditResponse());
    renderPanel();

    expect(
      await screen.findByText(/Аудит показал умеренный риск по кредитному портфелю/i),
    ).toBeInTheDocument();
    expect(screen.getAllByText(/Из кэша/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/Средний/)).toBeInTheDocument();
    expect(screen.getByText("Цитата подтверждена")).toBeInTheDocument();
    expect(screen.getByText("Неточное совпадение")).toBeInTheDocument();
    expect(screen.getByText(/e-disclosure недоступен: 403/i)).toBeInTheDocument();
    expect(screen.getAllByText(/Выписка ГИР БО/i).length).toBeGreaterThan(0);
  });

  it("показывает зону загрузки PDF и имя прикреплённого отчёта", async () => {
    vi.mocked(fetchIssuerAudit).mockResolvedValue(auditResponse());
    renderPanel();

    expect(await screen.findByText(/Прикреплённый отчёт:/)).toBeInTheDocument();
    expect(screen.getAllByText(/girbo-excerpt-2025\.txt/).length).toBeGreaterThan(0);
    const input = screen.getByLabelText("Файл PDF отчёта");
    expect(input).toHaveAttribute("type", "file");
    expect(input.getAttribute("accept")).toContain("application/pdf");
    expect(screen.getByRole("button", { name: "Загрузить PDF отчёта" })).toBeInTheDocument();
    // Кнопка запуска/обновления аудита по отчёту (модель вызывается только по клику).
    expect(screen.getByRole("button", { name: "Обновить аудит по отчёту" })).toBeInTheDocument();
  });

  it("загрузка PDF отправляет файл в API и показывает прикреплённый отчёт", async () => {
    vi.mocked(fetchIssuerAudit).mockResolvedValue(
      auditResponse({ status: "missing", report: null, cached: false, sources: [] }),
    );
    vi.mocked(uploadIssuerAuditReport).mockResolvedValue(
      auditResponse({
        status: "missing",
        report: null,
        cached: false,
        sources: [
          {
            raw_document_id: 2,
            kind: "local_pdf",
            name: "rsbu-2024.pdf",
            period_key: "2024",
            doc_hash: "pdf-hash",
            media_type: "application/pdf",
            fetched_at: "2026-12-14T10:00:00Z",
          },
        ],
      }),
    );
    renderPanel();

    const input = await screen.findByLabelText("Файл PDF отчёта");
    const file = new File(["%PDF-1.4"], "rsbu-2024.pdf", { type: "application/pdf" });
    fireEvent.change(input, { target: { files: [file] } });

    await waitFor(() => expect(uploadIssuerAuditReport).toHaveBeenCalledTimes(1));
    expect(vi.mocked(uploadIssuerAuditReport).mock.calls[0][0]).toBe(9);
    expect(vi.mocked(uploadIssuerAuditReport).mock.calls[0][1].name).toBe("rsbu-2024.pdf");
    expect((await screen.findAllByText(/rsbu-2024\.pdf/)).length).toBeGreaterThan(0);
    expect(screen.getByRole("button", { name: "Запустить аудит по отчёту" })).toBeInTheDocument();
  });

  it("не-PDF отклоняется локально, без запроса к API", async () => {
    vi.mocked(fetchIssuerAudit).mockResolvedValue(auditResponse());
    renderPanel();

    const input = await screen.findByLabelText("Файл PDF отчёта");
    const txt = new File(["plain text"], "balance.txt", { type: "text/plain" });
    fireEvent.change(input, { target: { files: [txt] } });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Загрузить можно только PDF отчёт (файл .pdf).",
    );
    expect(uploadIssuerAuditReport).not.toHaveBeenCalled();
  });

  it("ошибка загрузки 415 с backend показывается понятным текстом", async () => {
    vi.mocked(fetchIssuerAudit).mockResolvedValue(auditResponse());
    vi.mocked(uploadIssuerAuditReport).mockRejectedValue(
      new IssuerAuditUploadError(
        415,
        "unsupported_media_type",
        "Загрузить можно только PDF отчёт (application/pdf, файл .pdf).",
      ),
    );
    renderPanel();

    const input = await screen.findByLabelText("Файл PDF отчёта");
    const file = new File(["%PDF-1.4"], "rsbu-2024.pdf", { type: "application/pdf" });
    fireEvent.change(input, { target: { files: [file] } });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Загрузить можно только PDF отчёт (application/pdf, файл .pdf).",
    );
    expect(screen.queryByText(/unsupported_media_type/)).not.toBeInTheDocument();
  });

  it("при отсутствии аудита кнопка запускает генерацию", async () => {
    vi.mocked(fetchIssuerAudit).mockResolvedValue(
      auditResponse({ status: "missing", report: null, cached: false }),
    );
    vi.mocked(generateIssuerAudit).mockResolvedValue(auditResponse());
    renderPanel();

    const button = await screen.findByRole("button", { name: "Запустить аудит" });
    fireEvent.click(button);

    await waitFor(() =>
      expect(generateIssuerAudit).toHaveBeenCalledWith(9, { useLlm: true }),
    );
    expect(
      await screen.findByText(/Аудит показал умеренный риск по кредитному портфелю/i),
    ).toBeInTheDocument();
  });

  it("обрабатывает 422 (нет данных для аудита) понятным сообщением без кодов и CLI", async () => {
    vi.mocked(fetchIssuerAudit).mockResolvedValue(
      auditResponse({ status: "missing", report: null, cached: false }),
    );
    vi.mocked(generateIssuerAudit).mockRejectedValue(
      new IssuerAuditUnavailableError(
        "report_not_found",
        "Нет загруженного отчёта и данных ГИР БО — отчётность нужно загрузить отдельно.",
      ),
    );
    renderPanel();

    fireEvent.click(await screen.findByRole("button", { name: "Запустить аудит" }));

    expect(
      await screen.findByText(/Нет загруженного отчёта и данных ГИР БО/),
    ).toBeInTheDocument();
    expect(screen.queryByText(/report_not_found/)).not.toBeInTheDocument();
    expect(screen.queryByText(/no_report/)).not.toBeInTheDocument();
    expect(screen.queryByText(/scripts\.audit_issuers/)).not.toBeInTheDocument();
  });

  it("после успешной повторной генерации скрывает старую ошибку", async () => {
    vi.mocked(fetchIssuerAudit).mockResolvedValue(
      auditResponse({ status: "missing", report: null, cached: false }),
    );
    vi.mocked(generateIssuerAudit)
      .mockRejectedValueOnce(
        new IssuerAuditUnavailableError("report_not_found", "Нет данных для аудита."),
      )
      .mockResolvedValueOnce(auditResponse());
    renderPanel();

    fireEvent.click(await screen.findByRole("button", { name: "Запустить аудит" }));
    expect(await screen.findByText(/Нет данных для аудита/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Повторить" }));

    expect(
      await screen.findByText(/Аудит показал умеренный риск по кредитному портфелю/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Нет данных для аудита/)).not.toBeInTheDocument();
  });
});
