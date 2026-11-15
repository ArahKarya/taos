/** DATA screen against the mock. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import { dat } from "../../src/i18n/data";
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

describe("Data pasar (DATA)", () => {
  it("shows totals and one row per series, empty series as a muted note", async () => {
    wrap(<App />, "/data/demo");
    expect(await screen.findByTestId("data-candles")).toHaveTextContent(/\d/);
    expect(screen.getByTestId("data-missing")).toBeInTheDocument();
    const pane = within(await screen.findByRole("region", { name: dat.series }));
    const rows = await pane.findAllByTestId("data-row");
    expect(rows.length).toBe(4);
    expect(rows[0]?.closest("table")).toHaveClass("tbl-stack");
    expect(pane.getByText(dat.noData)).toBeInTheDocument();
  });

  it("is read-only: no buttons that act", async () => {
    wrap(<App />, "/data/demo");
    await screen.findByTestId("data-candles");
    expect(screen.getByTestId("data-readonly")).toHaveTextContent(/hanya baca/i);
    expect(within(screen.getByRole("main")).queryAllByRole("button")).toHaveLength(0);
  });

  it("empty scenario explains how to backfill", async () => {
    jar.scenario = "empty";
    wrap(<App />, "/data/demo");
    expect(await screen.findByText(/taos data backfill/)).toBeInTheDocument();
  });
});
