/** Terminal-style overview: panel order and grid, command bar, F-keys, ticker values from the API. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect } from "react";
import { MemoryRouter, useLocation } from "react-router";
import { describe, expect, it } from "vitest";
import { api } from "../../src/api/endpoints";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import { FKEYS, GRID_CLASS, PANELS, SPAN_CLASS, fillsEveryRow, fkeyTarget, normalizeCommand, resolveCommand, type PanelDef } from "../../src/app/terminal";
import { VIEWS, type ViewDef } from "../../src/app/views";
import { fmtAmount } from "../../src/lib/decimal";
import { spreadOf, windowChange } from "../../src/views/overview/MarketPanel";

const loc = { where: "" };
function Probe() {
  const { pathname, hash } = useLocation();
  useEffect(() => {
    loc.where = `${pathname}${hash}`;
  }, [pathname, hash]);
  return null;
}

function wrap(path = "/") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <PrefsProvider>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>
          <App />
          <Probe />
        </MemoryRouter>
      </QueryClientProvider>
    </PrefsProvider>,
  );
}

const ORDER = ["akun", "risiko", "pasar", "strategi", "autopilot", "order", "keputusan", "llm"];

async function grid() {
  return screen.findByTestId("term-grid");
}

describe("terminal layout rules (pure)", () => {
  it("eight panels in the approved order, numbered 1..8", () => {
    expect(PANELS.map((p) => p.id)).toEqual(ORDER);
    expect(PANELS.map((p) => p.n)).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
  });

  it("never leaves an empty grid cell: 4 columns desktop, 2 tablet, 1 phone", () => {
    for (const cols of [1, 2, 4]) expect(fillsEveryRow(PANELS, cols)).toBe(true);
    // The check itself catches a hole: a lone span-1 panel before a span-2 one on 2 columns.
    expect(fillsEveryRow([PANELS[0] as PanelDef, PANELS[2] as PanelDef], 2)).toBe(false);
    expect(GRID_CLASS).toBe("grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4");
    expect(SPAN_CLASS[2]).toBe("col-span-1 sm:col-span-2");
  });

  it("parses commands, `<GO>` optional, case-insensitive", () => {
    expect(normalizeCommand("  btc <go> ")).toBe("BTC");
    expect(normalizeCommand("risk GO")).toBe("RISK");
    expect(resolveCommand("BTC <GO>")).toEqual({ kind: "panel", panel: "pasar" });
    expect(resolveCommand("ap")).toEqual({ kind: "panel", panel: "autopilot" });
    expect(resolveCommand("LOG")).toMatchObject({ kind: "view", view: { id: "logs" } });
    expect(resolveCommand("BT")).toMatchObject({ kind: "view", view: { id: "strategies" } });
    expect(resolveCommand("SELL ALL")).toBeNull();
    expect(resolveCommand("")).toBeNull();
  });

  it("MON opens a Monitor view only once one exists", () => {
    expect(resolveCommand("MON", VIEWS.filter((v) => (v.id as string) !== "monitor"))).toMatchObject({ kind: "missing" });
    const monitor = { ...(VIEWS[0] as ViewDef), id: "monitor", path: "/monitor" } as unknown as ViewDef;
    expect(resolveCommand("MON", [...VIEWS, monitor])).toMatchObject({ kind: "view", view: { path: "/monitor" } });
  });

  it("F1..F8 are panels, F9 backtest (Strategi), F10 log, others nothing", () => {
    expect(fkeyTarget("F1")).toEqual({ kind: "panel", panel: "akun" });
    expect(fkeyTarget("F8")).toEqual({ kind: "panel", panel: "llm" });
    expect(fkeyTarget("F9")).toMatchObject({ kind: "view", view: { id: "strategies" } });
    expect(fkeyTarget("F10")).toMatchObject({ kind: "view", view: { id: "logs" } });
    expect(fkeyTarget("F11")).toBeNull();
    expect(fkeyTarget("f")).toBeNull();
    expect(FKEYS.map((f) => f.key)).toEqual(["F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F9", "F10"]);
  });

  it("market numbers are derived with decimals only", () => {
    expect(spreadOf({ symbol: "BTC/USDT", bid: "101.2", ask: "101.3", last: null, at: null, age_s: null })).toBe("0.1");
    expect(spreadOf({ symbol: "BTC/USDT", bid: null, ask: "1", last: null, at: null, age_s: null })).toBeNull();
    expect(windowChange([{ open: "100", close: "101" }, { open: "101", close: "102" }])).toEqual({ abs: "2", pct: "2.0000" });
    expect(windowChange([])).toBeNull();
  });
});

describe("terminal overview (rendered)", () => {
  it("renders the eight panels in order with their F-key and span classes", async () => {
    wrap();
    const g = await grid();
    const sections = [...g.querySelectorAll<HTMLElement>(":scope > section")];
    expect(sections.map((s) => s.dataset.panel)).toEqual(ORDER);
    const headings = within(g).getAllByRole("heading", { level: 2 });
    expect(headings[0]).toHaveTextContent(/^1\) Akun$/);
    expect(headings[7]).toHaveTextContent(/^8\) LLM$/);
    expect(sections[2]).toHaveClass("sm:col-span-2");
    expect(sections[0]).not.toHaveClass("sm:col-span-2");
    expect(g).toHaveClass("lg:grid-cols-4");
    // The panels fill with data (not just skeletons) once the overview is read.
    expect(await within(sections[0] as HTMLElement).findByTestId("akun-equity")).toBeInTheDocument();
  });

  it("the ticker shows the current profile's numbers from the overview read", async () => {
    wrap();
    const tab = await screen.findByRole("button", { pressed: true });
    const profile = (tab.textContent ?? "").split(" · ")[0]?.toLowerCase() ?? "";
    const ov = (await api.overview(profile)).data;
    const ticker = await screen.findByRole("region", { name: "Ticker" });
    await waitFor(() => expect(within(ticker).getByTestId("ticker-equity")).toHaveTextContent(`${fmtAmount(ov.equity.value, ov.base_currency)} ${ov.base_currency}`));
    expect(within(ticker).getByTestId("ticker-llm")).toHaveTextContent(`${ov.llm.calls_today} panggilan`);
    expect(within(ticker).getByTestId("kill-seg")).toBeInTheDocument();
  });

  it("command bar: a panel word focuses the panel, an unknown word explains, a screen word navigates", async () => {
    const user = userEvent.setup();
    wrap();
    await grid();
    const input = screen.getByLabelText("CMD");
    await user.type(input, "risk <go>{Enter}");
    await waitFor(() => expect(document.activeElement?.id).toBe("panel-risiko"));
    await user.type(input, "beli semua{Enter}");
    expect(await screen.findByText(/Perintah tidak dikenal: BELI SEMUA/)).toBeInTheDocument();
    await user.clear(input);
    await user.type(input, "LOG{Enter}");
    await waitFor(() => expect(loc.where).toMatch(/^\/log\//));
  });

  it("a panel command on another screen goes to the overview and focuses the panel", async () => {
    const user = userEvent.setup();
    wrap("/risiko/demo");
    await user.type(await screen.findByLabelText("CMD"), "LLM{Enter}");
    await waitFor(() => expect(loc.where).toBe("/#panel-llm"));
    await waitFor(() => expect(document.activeElement?.id).toBe("panel-llm"));
  });

  it("F-keys jump to panels, but never while typing; digit shortcuts still work", async () => {
    const user = userEvent.setup();
    wrap();
    await grid();
    await user.keyboard("{F2}");
    await waitFor(() => expect(document.activeElement?.id).toBe("panel-risiko"));
    const input = screen.getByLabelText("CMD");
    await user.click(input);
    await user.keyboard("{F3}");
    expect(document.activeElement).toBe(input);
    expect(loc.where).toBe("/");
    (document.activeElement as HTMLElement).blur();
    await user.keyboard("{F10}");
    await waitFor(() => expect(loc.where).toMatch(/^\/log\//));
    await user.keyboard("1");
    await waitFor(() => expect(loc.where).toBe("/"));
  });

  it("footer F-key buttons do the same as the keys", async () => {
    const user = userEvent.setup();
    wrap();
    await grid();
    const footer = screen.getByRole("contentinfo", { name: "Tombol fungsi" });
    await user.click(within(footer).getByRole("button", { name: /F7/ }));
    await waitFor(() => expect(document.activeElement?.id).toBe("panel-keputusan"));
  });
});
