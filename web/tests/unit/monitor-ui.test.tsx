/** Monitor Live view against the mock (jsdom has no EventSource: the polling fallback). */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import { VIEWS } from "../../src/app/views";
import { mon } from "../../src/i18n/monitor";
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

describe("Monitor Live", () => {
  it("is in the navigation as `Monitor`, per profile", () => {
    const v = VIEWS.find((x) => x.id === "monitor");
    expect(v).toMatchObject({ label: "Monitor", path: "/monitor", perProfile: true, soon: false });
  });

  it("shows running cards, the five cycle stages, the schedule and the feed; polling without EventSource", async () => {
    wrap(<App />, "/monitor/demo");
    const running = await region(/sedang berjalan/i);
    expect((await running.findAllByTestId("running-card")).length).toBeGreaterThan(0);
    const cycle = await region(/siklus autopilot/i);
    expect(cycle.getAllByTestId("cycle-stage")).toHaveLength(5);
    expect(cycle.getByText(/PRASYARAT/)).toBeInTheDocument();
    const schedule = await region(/jadwal berikutnya/i);
    expect(schedule.getAllByTestId("schedule-row").length).toBeGreaterThan(0);
    const feed = await region(/aliran aktivitas/i);
    expect(feed.getAllByTestId("feed-row").length).toBeGreaterThan(10);
    expect(screen.getByTestId("monitor-live")).toHaveAttribute("data-transport", "polling");
    expect(screen.getByTestId("monitor-privacy")).toHaveTextContent(mon.privacy);
  });

  it("filter chips narrow the feed to one kind; pause toggles to resume", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/monitor/demo");
    const feed = await region(/aliran aktivitas/i);
    await feed.findAllByTestId("feed-row");
    await user.click(feed.getByRole("button", { name: "LLM" }));
    expect(feed.getByRole("button", { name: "LLM" })).toHaveAttribute("aria-pressed", "true");
    const rows = feed.getAllByTestId("feed-row");
    expect(rows.every((r) => r.dataset.kind === "llm")).toBe(true);
    const pause = feed.getByTestId("feed-pause");
    await user.click(pause);
    expect(pause).toHaveAttribute("aria-pressed", "true");
    expect(pause).toHaveTextContent(/LANJUT/);
    await user.click(pause);
    expect(pause).toHaveTextContent(/JEDA/);
  });

  it("a stopped daemon: reason in Indonesian, schedule still shown, no running cards", async () => {
    wrap(<App />, "/monitor/spot-live");
    expect(await screen.findByText(mon.daemon.daemon_down as string)).toBeInTheDocument();
    const schedule = await region(/jadwal berikutnya/i);
    expect(schedule.getAllByTestId("schedule-row").length).toBeGreaterThan(0);
    expect(screen.queryAllByTestId("running-card")).toHaveLength(0);
  });

  it("the error scenario shows the error state", async () => {
    jar.scenario = "error";
    wrap(<App />, "/monitor/demo");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
