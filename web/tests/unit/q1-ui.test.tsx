import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import type { BacktestJob } from "../../src/api/typesU3";
import type { Promotion, StrategyEval } from "../../src/api/typesU5";
import { BacktestEdge, SigFacts } from "../../src/views/q1/Significance";
import { Summary } from "../../src/views/strategies/BacktestPane";
import { EvaluationPane } from "../../src/views/promotion/EvalPanes";
import { SIG_RANDOM } from "../../mock/q1";
import { server } from "./setup";

function wrap(ui: ReactNode, path = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <PrefsProvider>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
      </QueryClientProvider>
    </PrefsProvider>,
  );
}

const job: BacktestJob = {
  id: "bt-old00001",
  strategy: "momentum",
  mode: "run",
  status: "done",
  params: { from: "2026-01-01", to: "2026-03-01" },
  requested_by: null,
  node: null,
  created_at: "2026-03-02T00:00:00Z",
  started_at: "2026-03-02T00:00:01Z",
  finished_at: "2026-03-02T00:01:00Z",
  elapsed_s: 59,
  summary: { net_return_pct: "1.2" },
  error: null,
};

const detail = (result: Record<string, unknown> | null) => () => HttpResponse.json({ ok: true, data: { ...job, result }, meta: {} });

describe("Edge vs acak on backtest jobs", () => {
  it("the newest finished job shows the panel open: chip, sentence, p adjusted, trials, seed", async () => {
    wrap(<App />, "/strategi/demo/momentum");
    const edge = await screen.findByTestId("backtest-edge");
    const toggle = within(edge).getByRole("button", { name: /Edge vs acak/ });
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const facts = await within(edge).findByTestId("sig-facts");
    expect(within(facts).getByTestId("sig-chip")).toHaveTextContent("[MIRIP ACAK]");
    expect(within(facts).getByTestId("sig-explain")).toHaveTextContent("Hasil ini bisa didapat dengan masuk pasar secara acak; belum ada bukti edge.");
    expect(within(facts).getByTestId("sig-padj")).toHaveTextContent("0.9653");
    expect(facts).toHaveTextContent("22 episode / 18 trade");
    expect(facts).toHaveTextContent("p disesuaikan untuk 7 konfigurasi yang dicoba pada strategi ini");
    expect(within(facts).getByTestId("sig-seed")).toHaveTextContent("seed 1129384756 · 1000 simulasi");
    expect(edge).toHaveTextContent("percobaan: walkforward · 1 konfigurasi");
  });

  it("an older job without significance says so instead of crashing", async () => {
    server.use(http.get("*/api/v1/profiles/demo/backtests/bt-old00001", detail({ metrics: { net_return_pct: "1.2" } })));
    wrap(<BacktestEdge profile="demo" job={job} defaultOpen />);
    expect(await screen.findByText(/Tidak ada uji edge untuk job ini/)).toBeInTheDocument();
    expect(screen.queryByTestId("sig-chip")).toBeNull();
  });

  it("a null result and a malformed block are tolerated too", async () => {
    server.use(http.get("*/api/v1/profiles/demo/backtests/bt-old00001", detail(null)));
    const { unmount } = wrap(<BacktestEdge profile="demo" job={job} defaultOpen />);
    expect(await screen.findByText(/Tidak ada uji edge/)).toBeInTheDocument();
    unmount();
    server.use(http.get("*/api/v1/profiles/demo/backtests/bt-old00001", detail({ significance: { status: "strong", trades: "x" } })));
    wrap(<BacktestEdge profile="demo" job={job} defaultOpen />);
    expect(await screen.findByText(/Tidak ada uji edge/)).toBeInTheDocument();
  });

  it("closed by default for older jobs; opens from the keyboard and fetches only then", async () => {
    let hits = 0;
    server.use(
      http.get("*/api/v1/profiles/demo/backtests/bt-old00001", () => {
        hits += 1;
        return HttpResponse.json({ ok: true, data: { ...job, result: { significance: { ...SIG_RANDOM(1), status: "suggestive", p_adjusted: "0.0312", notes: [] } } }, meta: {} });
      }),
    );
    const user = userEvent.setup();
    wrap(<BacktestEdge profile="demo" job={job} defaultOpen={false} />);
    const toggle = screen.getByRole("button", { name: /Edge vs acak/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(hits).toBe(0);
    toggle.focus();
    await user.keyboard("{Enter}");
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(await screen.findByTestId("sig-chip")).toHaveTextContent("[INDIKATIF]");
    expect(screen.getByTestId("sig-chip").querySelector(".tag")).toHaveClass("tag-warn");
    expect(hits).toBe(1);
    await user.keyboard(" ");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
  });

  it("jobs that did not finish have no panel", () => {
    wrap(<BacktestEdge profile="demo" job={{ ...job, status: "failed" }} defaultOpen />);
    expect(screen.queryByTestId("backtest-edge")).toBeNull();
  });
});

describe("live significance on the strategy view", () => {
  it("all + recent, and the advisory banner when recent is random-like with ≥ 20 episodes (no pause button in it)", async () => {
    wrap(<App />, "/strategi/demo/momentum");
    const pane = await screen.findByRole("region", { name: /Edge vs acak \(journal\)/ });
    await waitFor(() => expect(within(pane).getAllByTestId("sig-chip")).toHaveLength(2));
    const chips = within(pane).getAllByTestId("sig-chip");
    expect(chips[0]).toHaveTextContent("[INDIKATIF]");
    expect(chips[1]).toHaveTextContent("[MIRIP ACAK]");
    const banner = await screen.findByTestId("pause-advisory");
    expect(banner).toHaveAttribute("role", "alert");
    expect(banner).toHaveTextContent("PERTIMBANGKAN JEDA");
    expect(banner).toHaveTextContent("24 episode");
    expect(banner).toHaveTextContent("tidak ada yang dijeda otomatis");
    expect(banner).toHaveTextContent('"Jeda strategi"');
    expect(within(banner).queryByRole("button")).toBeNull();
    expect(within(banner).getByRole("link", { name: "ke Kontrol strategi" })).toHaveAttribute("href", "#strategy-control");
  });

  it("insufficient data: neutral chip, p shown as 'data kurang', no banner", async () => {
    wrap(<App />, "/strategi/demo/mean-revert");
    const pane = await screen.findByRole("region", { name: /Edge vs acak \(journal\)/ });
    await waitFor(() => expect(within(pane).getAllByTestId("sig-chip")).toHaveLength(2));
    expect(within(pane).getAllByTestId("sig-chip")[0]).toHaveTextContent("[DATA KURANG]");
    expect(within(pane).getAllByTestId("sig-padj")[0]).toHaveTextContent("data kurang");
    expect(pane).toHaveTextContent("2 trade dikecualikan (candle tidak cukup)");
    expect(screen.queryByTestId("pause-advisory")).toBeNull();
  });

  it("an older server without the endpoint shows 'not available', the page still works", async () => {
    server.use(http.get("*/api/v1/profiles/demo/strategies/momentum/significance", () => HttpResponse.json({ ok: false, error: { code: "not_found", message: "not found" } }, { status: 404 })));
    wrap(<App />, "/strategi/demo/momentum");
    expect(await screen.findByText("Uji edge belum tersedia untuk profil ini.")).toBeInTheDocument();
    expect(screen.queryByTestId("pause-advisory")).toBeNull();
    expect(screen.getByRole("region", { name: /Kontrol strategi/ })).toBeInTheDocument();
  });

  it("no closed trades yet: both windows say so", async () => {
    server.use(http.get("*/api/v1/profiles/demo/strategies/momentum/significance", () => HttpResponse.json({ ok: true, data: { all: null, recent: null, trials: 1, computed_at: "2026-11-13T00:00:00Z" }, meta: {} })));
    wrap(<App />, "/strategi/demo/momentum");
    const pane = await screen.findByRole("region", { name: /Edge vs acak \(journal\)/ });
    await waitFor(() => expect(within(pane).getAllByText(/Belum ada trade tertutup untuk diuji\./)).toHaveLength(2));
  });
});

const evalRow = (over: Partial<StrategyEval>): StrategyEval => ({
  name: "ema-trend",
  decision_mode: "llm_filter",
  net_return_pct: "1.1",
  max_drawdown_pct: "0.9",
  sharpe: "1.05",
  expectancy: "0.38",
  win_rate_pct: "54",
  trades: 11,
  llm_cost: "0.27",
  buy_and_hold_pct: null,
  script: null,
  script_note: null,
  warning: null,
  ...over,
});
const ev = (rows: StrategyEval[]): Promotion["evaluation"] => ({ since: "2026-11-06T00:00:00Z", until: "2026-11-13T00:00:00Z", baselines: false, notes: [], strategies: rows });

describe("promotion evaluation", () => {
  it("shows the significance chip when present and the Q1 warning in Indonesian, once", () => {
    const w = "results so far are indistinguishable from random entries (p_adj=0.9653); consider more paper time before promoting";
    wrap(<EvaluationPane ev={ev([evalRow({ warning: w, warnings: [w], significance: SIG_RANDOM(3) }), evalRow({ name: "other", significance: null })])} />);
    expect(screen.getByRole("columnheader", { name: "edge" })).toBeInTheDocument();
    expect(screen.getAllByTestId("sig-chip")).toHaveLength(1);
    expect(screen.getByTestId("sig-chip")).toHaveTextContent("[MIRIP ACAK]");
    const warnings = screen.getAllByTestId("strategy-warning");
    expect(warnings).toHaveLength(1);
    expect(warnings[0]).toHaveTextContent("tidak bisa dibedakan dari entry acak (p disesuaikan 0.9653)");
  });

  it("without significance (older server) the column is dropped", () => {
    wrap(<EvaluationPane ev={ev([evalRow({})])} />);
    expect(screen.queryByRole("columnheader", { name: "edge" })).toBeNull();
    expect(screen.queryByTestId("strategy-warning")).toBeNull();
  });

  it("the promotion screen lists the new warning with the other per-strategy warnings", async () => {
    wrap(<App />, "/sistem/hl-shadow/promosi");
    const pane = await screen.findByRole("region", { name: /Evaluasi per strategi/ }, { timeout: 5000 });
    await waitFor(() => expect(within(pane).getByTestId("strategy-warning")).toHaveTextContent("pertimbangkan waktu paper lebih lama sebelum promosi"));
  });
});

describe("review L8 / L2 / M6", () => {
  it("renders repeated notes once each, without duplicate React keys", () => {
    const errors: unknown[] = [];
    const spy = vi.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
      errors.push(args);
    });
    try {
      render(<SigFacts s={{ ...SIG_RANDOM(3), notes: ["same note", "same note"] }} />);
      expect(screen.getAllByText(/same note/)).toHaveLength(2);
    } finally {
      spy.mockRestore();
    }
    expect(errors.filter((e) => String(e).includes("same key"))).toEqual([]);
  });
  it("shows the 64-bit seed digits exactly", () => {
    render(<SigFacts s={{ ...SIG_RANDOM(3), seed: "18446744073709551615" }} />);
    expect(screen.getByTestId("sig-seed")).toHaveTextContent("seed 18446744073709551615");
  });
  it("does not show the trial_recorded bookkeeping flag in the job summary", () => {
    render(<Summary s={{ net_return_pct: "1.2", trial_recorded: "false" }} />);
    expect(screen.queryByText(/trial_recorded/)).toBeNull();
  });
});
