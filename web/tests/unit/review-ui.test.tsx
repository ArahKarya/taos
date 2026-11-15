/** Trade review (REV) and market regime (REG) screens against the mock. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import { rev } from "../../src/i18n/review";
import { jar } from "./setup";

function wrap(ui: ReactNode, path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <PrefsProvider>
      <QueryClientProvider client={client}>
        <MemoryRouter initialEntries={[path]}>{ui}</MemoryRouter>
      </QueryClientProvider>
    </PrefsProvider>,
  );
}

const region = async (name: RegExp) => within(await screen.findByRole("region", { name }));

describe("Tinjauan trade (REV)", () => {
  it("shows the summary, the per-strategy table and the trade list with R and reasons", async () => {
    wrap(<App />, "/tinjau/demo");
    const summary = await region(/ringkasan/i);
    expect(await summary.findByTestId("rev-winrate")).toHaveTextContent(/%/);
    expect(summary.getByTestId("rev-expectancy")).toBeInTheDocument();
    expect(summary.getByTestId("rev-pf")).toBeInTheDocument();
    expect(summary.getByTestId("rev-worst")).toBeInTheDocument();
    expect(summary.getByTestId("rev-streak")).toBeInTheDocument();
    const per = await region(/per strategi/i);
    expect(per.getAllByTestId("rev-strategy").length).toBeGreaterThan(0);
    const list = await region(/trade terakhir/i);
    const rows = await list.findAllByTestId("rev-trade");
    expect(rows.length).toBeGreaterThan(3);
    expect(list.getAllByText(/\d\.\dR/).length).toBeGreaterThan(0);
    expect(list.getAllByText(/take profit|stop|tutup agent/).length).toBeGreaterThan(0);
  });

  it("trade table reflows to labelled stacked records on a phone: every field keeps a label", async () => {
    wrap(<App />, "/tinjau/demo");
    const list = await region(/trade terakhir/i);
    const rows = await list.findAllByTestId("rev-trade");
    expect(rows[0]?.closest("table")).toHaveClass("tbl-stack");
    const labels = [rev.colStrategy, rev.colEntry, rev.colExit, rev.colPnl, rev.colR, rev.colHold, rev.colReason, rev.closedAt];
    for (const row of rows) {
      const cells = Array.from(row.querySelectorAll("td"));
      expect(cells[0]).toHaveAttribute("data-primary");
      expect(cells.slice(1).map((c) => c.getAttribute("data-label"))).toEqual(labels);
    }
  });

  it("is read-only: no buttons that act", async () => {
    wrap(<App />, "/tinjau/demo");
    await region(/ringkasan/i);
    const main = within(screen.getByRole("main"));
    expect(main.queryAllByRole("button")).toHaveLength(0);
    expect(main.getByTestId("rev-readonly")).toHaveTextContent(rev.readOnly);
  });

  it("empty journal shows the empty state, not zeros or a crash", async () => {
    jar.scenario = "empty";
    wrap(<App />, "/tinjau/demo");
    expect(await screen.findByText(rev.empty)).toBeInTheDocument();
    expect(screen.queryAllByTestId("rev-trade")).toHaveLength(0);
  });

  it("the error scenario shows the error state", async () => {
    jar.scenario = "error";
    wrap(<App />, "/tinjau/demo");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});

describe("Regime pasar (REG)", () => {
  it("lists every allowlisted symbol with allowed sides in words, RSI, ATR, ER and rationale", async () => {
    wrap(<App />, "/regime/demo");
    const cards = await screen.findAllByTestId("reg-symbol");
    expect(cards.length).toBe(3);
    const first = within(cards[0] as HTMLElement);
    expect(first.getByTestId("reg-sides")).toHaveTextContent(/LONG|SHORT|DIBLOKIR/);
    for (const label of ["RSI", "ATR", "ER"]) expect(first.getByText(label, { selector: "dt" })).toBeInTheDocument();
    expect(first.getByTestId("reg-rationale").textContent).toMatch(/regime/);
  });

  it("spot venue: a short-only reading becomes DIBLOKIR and the spot note is shown", async () => {
    wrap(<App />, "/regime/demo");
    const cards = await screen.findAllByTestId("reg-symbol");
    const second = within(cards[1] as HTMLElement); // pola turun: allowed = [short]
    expect(second.getByTestId("reg-sides")).toHaveTextContent("DIBLOKIR");
    expect(screen.getByTestId("reg-spot-note")).toHaveTextContent(rev.spotNote);
  });

  it("perp venue keeps SHORT and has no spot note", async () => {
    wrap(<App />, "/regime/hl-micro");
    const cards = await screen.findAllByTestId("reg-symbol");
    expect(cards.some((c) => /SHORT/.test(c.textContent ?? ""))).toBe(true);
    expect(screen.queryByTestId("reg-spot-note")).toBeNull();
  });

  it("timeframe chips switch the reading; the pressed one is marked", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/regime/demo");
    await screen.findAllByTestId("reg-symbol");
    const four = screen.getByRole("button", { name: "4h" });
    await user.click(four);
    expect(four).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "1h" })).toHaveAttribute("aria-pressed", "false");
  });

  it("empty allowlist shows its own message", async () => {
    jar.scenario = "empty";
    wrap(<App />, "/regime/demo");
    expect(await screen.findByText(rev.emptyRegime)).toBeInTheDocument();
  });
});
