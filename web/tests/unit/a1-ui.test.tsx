/** A1 autopilot UI: the panel on Strategi (states, decisions, off action) and the settings warning. */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import { a1 } from "../../src/i18n/a1";
import { outcomeText } from "../../src/i18n/u3";
import { http, HttpResponse } from "msw";
import { handleMock } from "../../mock/handler";
import type { Settings } from "../../src/api/typesU4";
import { jar, server } from "./setup";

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

const posts: { path: string; body: Record<string, unknown> }[] = [];
function onRequest({ request }: { request: Request }) {
  if (request.method !== "POST" || !request.url.includes("/actions/")) return;
  void request
    .clone()
    .json()
    .then((body: Record<string, unknown>) => posts.push({ path: new URL(request.url).pathname, body }));
}
beforeEach(() => {
  posts.length = 0;
  server.events.on("request:start", onRequest);
});
afterEach(() => server.events.removeAllListeners());

const pane = async () => within(await screen.findByRole("region", { name: /^Autopilot/ }));

describe("Autopilot panel on Strategi", () => {
  it("ON: amber chip, next cycle, quota meters, decisions with every verdict, one off and one run-now button, no turn-on button", async () => {
    wrap(<App />, "/strategi/demo");
    const p = await pane();
    const chip = await p.findByTestId("autopilot-state");
    expect(chip).toHaveTextContent("ON");
    expect(chip).toHaveClass("tag-warn");
    expect(p.getByTestId("autopilot-next")).toHaveTextContent("WIB");
    expect(p.getAllByRole("meter")).toHaveLength(2);
    const rows = p.getAllByTestId("decision-row");
    expect(new Set(rows.map((r) => r.dataset.verdict))).toEqual(new Set(["applied", "rejected", "skipped", "failed"]));
    expect(p.getAllByText("[DITOLAK]").length).toBeGreaterThan(0);
    // System rows (restart, skip, invalid_output) are muted, labelled in Indonesian.
    const system = rows.filter((r) => r.dataset.system === "true");
    expect(system.map((r) => r.textContent ?? "").join(" ")).toMatch(/restart daemon.*output model ditolak.*siklus dilewati/);
    for (const r of system) expect(r).toHaveClass("text-muted");
    expect(rows.find((r) => /restart daemon/.test(r.textContent ?? ""))).toHaveTextContent("apply tune");
    const buttons = p.getAllByRole("button").map((b) => b.textContent ?? "");
    expect(buttons.filter((t) => /Matikan autopilot/.test(t))).toHaveLength(1);
    expect(buttons.filter((t) => /Jalankan siklus sekarang/.test(t))).toHaveLength(1);
    expect(p.getByRole("button", { name: /Jalankan siklus sekarang/ })).toBeEnabled();
    expect(buttons.some((t) => /nyalakan|aktifkan autopilot/i.test(t))).toBe(false);
  });

  it("a decision opens in place from the keyboard: params and validator detail", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/strategi/demo");
    const p = await pane();
    const first = (await p.findAllByTestId("decision-row"))[0]?.closest("button") as HTMLButtonElement;
    first.focus();
    await user.keyboard("{Enter}");
    expect(first).toHaveAttribute("aria-expanded", "true");
    const detail = p.getByTestId("decision-detail");
    expect(detail).toHaveTextContent("daemon-restart: restarting");
    expect(detail).toHaveTextContent(/ap-\d{8}T\d{4}-/);
    await user.keyboard("j{Enter}");
    expect(p.getAllByTestId("decision-detail")[1]).toHaveTextContent("signals.0.fast = 15");
    await user.keyboard("j{Enter}");
    expect(p.getAllByTestId("decision-detail")[2]).toHaveTextContent("sizing_up: sizing.pct may not increase");
  });

  it("HALTED: red chip with the reason, no off button", async () => {
    wrap(<App />, "/strategi/hl-micro");
    const p = await pane();
    const chip = await p.findByTestId("autopilot-state");
    expect(chip).toHaveTextContent("HALTED");
    expect(chip).toHaveClass("tag-danger");
    expect(p.getByTestId("autopilot-reason")).toHaveTextContent("daily_loss: daily loss 2.14%");
    expect(p.queryByRole("button", { name: /Matikan autopilot/ })).toBeNull();
    expect(p.getByRole("button", { name: /Jalankan siklus sekarang/ })).toBeDisabled();
    expect(p.getByTestId("run-now-blocked")).toHaveTextContent(a1.runNow.blocked.autopilot_not_on);
  });

  it("dev mode: no quota meters, says there is no daily limit", async () => {
    server.use(
      http.get("*/api/v1/profiles/demo/autopilot", () => {
        const out = handleMock({ method: "GET", url: "/api/v1/profiles/demo/autopilot", cookie: "taos_auth=tailnet" });
        const body = out.body as { data: Record<string, unknown> };
        return HttpResponse.json({ ...body, data: { ...body.data, dev_mode: true } });
      }),
    );
    wrap(<App />, "/strategi/demo");
    const p = await pane();
    expect(await p.findByTestId("autopilot-dev-mode")).toHaveTextContent(a1.devMode);
    expect(within(p.getByTestId("autopilot-quota")).queryByRole("meter")).toBeNull();
  });

  it("OFF: muted chip, no next cycle, no off button", async () => {
    wrap(<App />, "/strategi/spot-live");
    const p = await pane();
    const chip = await p.findByTestId("autopilot-state");
    expect(chip).toHaveTextContent("OFF");
    expect(chip).toHaveClass("tag-off");
    expect(p.getByTestId("autopilot-next")).toHaveTextContent("-");
    expect(p.queryByRole("button", { name: /Matikan autopilot/ })).toBeNull();
  });

  it("older daemon (404): says not available, nothing breaks", async () => {
    wrap(<App />, "/strategi/hl-shadow");
    const p = await pane();
    expect(await p.findByText(a1.na)).toBeInTheDocument();
  });

  it("Matikan: typed profile name, one POST with confirm + key only, chip turns OFF", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/strategi/demo");
    const p = await pane();
    await user.click(await p.findByRole("button", { name: /Matikan autopilot/ }));
    const d = within(await screen.findByRole("dialog", { name: /MATIKAN AUTOPILOT/ }));
    const confirm = d.getByRole("button", { name: a1.off.confirm });
    expect(confirm).toBeDisabled();
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("autopilot-off", "turned_off"));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]?.path).toBe("/api/v1/profiles/demo/actions/autopilot-off");
    expect(Object.keys(posts[0]?.body ?? {}).sort()).toEqual(["confirm", "idempotency_key"]);
    expect(posts[0]?.body.confirm).toBe("demo");
    await waitFor(() => expect(screen.getByTestId("autopilot-state")).toHaveTextContent("OFF"));
  });

  it("a failed read still offers Matikan (the off action does not depend on the read)", { timeout: 15_000 }, async () => {
    server.use(http.get("*/api/v1/profiles/demo/autopilot", () => HttpResponse.json({ ok: false, error: { code: "internal", message: "boom" } }, { status: 500 })));
    const user = userEvent.setup();
    wrap(<App />, "/strategi/demo");
    const p = await pane();
    // The query retries twice before the error shows.
    const button = await p.findByRole("button", { name: /Matikan autopilot/ }, { timeout: 8000 });
    expect(p.getByRole("button", { name: /coba lagi|ulangi|retry/i })).toBeInTheDocument();
    await user.click(button);
    const d = within(await screen.findByRole("dialog", { name: /MATIKAN AUTOPILOT/ }));
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]?.path).toBe("/api/v1/profiles/demo/actions/autopilot-off");
  });

  it("a session that cannot act sees the button disabled", async () => {
    jar.extra = "taos_act=off";
    wrap(<App />, "/strategi/demo");
    const p = await pane();
    expect(await p.findByRole("button", { name: /Matikan autopilot/ })).toBeDisabled();
    expect(p.getByRole("button", { name: /Jalankan siklus sekarang/ })).toBeDisabled();
  });

  it("Jalankan siklus sekarang: typed profile name, one POST with confirm + key only, then disabled (too soon)", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/strategi/demo");
    const p = await pane();
    expect(p.queryByTestId("run-now-blocked")).toBeNull();
    await user.click(await p.findByRole("button", { name: /Jalankan siklus sekarang/ }));
    const d = within(await screen.findByRole("dialog", { name: /JALANKAN SIKLUS AUTOPILOT/ }));
    expect(d.getByText(/semua pagar siklus tetap berlaku/)).toBeInTheDocument();
    const confirm = d.getByRole("button", { name: a1.runNow.confirm });
    expect(confirm).toBeDisabled();
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("autopilot-run-now", "requested"));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]?.path).toBe("/api/v1/profiles/demo/actions/autopilot-run-now");
    expect(Object.keys(posts[0]?.body ?? {}).sort()).toEqual(["confirm", "idempotency_key"]);
    await waitFor(() => expect(screen.getByTestId("run-now-blocked")).toHaveTextContent(/Siklus terakhir/));
    expect(screen.getByTestId("autopilot-state")).toHaveTextContent("ON");
  });

  it("a refusal from the daemon is shown in the dialog in Indonesian", async () => {
    server.use(
      http.post("*/api/v1/profiles/demo/actions/autopilot-run-now", () =>
        HttpResponse.json({ ok: false, error: { code: "refused", message: "an autopilot cycle is running now", action_id: "a-1", result_code: "cycle_running" } }, { status: 409 }),
      ),
    );
    const user = userEvent.setup();
    wrap(<App />, "/strategi/demo");
    const p = await pane();
    await user.click(await p.findByRole("button", { name: /Jalankan siklus sekarang/ }));
    const d = within(await screen.findByRole("dialog", { name: /JALANKAN SIKLUS AUTOPILOT/ }));
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await d.findByText(new RegExp(a1.runNow.refused.cycle_running.slice(0, 20)))).toBeInTheDocument();
  });
});

/** demo's settings with `autopilot.enabled: false` in the file (demo's daemon runs, so it can act). */
function demoWithAutopilotOff() {
  server.use(
    http.get("*/api/v1/profiles/demo/settings", () => {
      const out = handleMock({ method: "GET", url: "/api/v1/profiles/demo/settings", cookie: "taos_auth=tailnet" });
      const body = out.body as { data: Settings };
      const sections = body.data.sections.map((sec) => ({ ...sec, fields: sec.fields.map((f) => (f.path === "autopilot.enabled" ? { ...f, value: false } : f)) }));
      return HttpResponse.json({ ...body, data: { ...body.data, sections } });
    }),
  );
}

describe("Autopilot settings group", () => {
  it("shows the BERBAHAYA box; ticking enabled makes it an alert and the review repeats it", async () => {
    const user = userEvent.setup();
    demoWithAutopilotOff();
    wrap(<App />, "/pengaturan/demo");
    const section = within(await screen.findByRole("region", { name: /^Autopilot/ }));
    const box = section.getByTestId("autopilot-danger");
    expect(box).toHaveTextContent("BERBAHAYA");
    expect(box).toHaveTextContent("TERMASUK profil uang sungguhan");
    expect(box).toHaveTextContent("kill switch");
    expect(section.queryByTestId("autopilot-enabling")).toBeNull();
    const toggle = section.getByRole("checkbox", { name: /Autopilot menyala/ });
    expect(toggle).not.toBeChecked();
    await user.click(toggle);
    expect(section.getByTestId("autopilot-enabling")).toBeInTheDocument();
    expect(section.getByTestId("autopilot-danger")).toHaveAttribute("role", "alert");
    await user.click(screen.getByRole("button", { name: /Tinjau perubahan/ }));
    const d = within(await screen.findByRole("dialog", { name: /TERAPKAN PENGATURAN/ }));
    expect(d.getByTestId("review-autopilot")).toHaveTextContent("BERBAHAYA");
    expect(d.getByTestId("review-autopilot")).not.toHaveTextContent("UANG SUNGGUHAN");
    expect(d.getByTestId("review-melonggarkan")).toHaveTextContent("Autopilot menyala");
  });

  it("switching it off is not called dangerous in the review", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/pengaturan/demo");
    const section = within(await screen.findByRole("region", { name: /^Autopilot/ }));
    await user.click(section.getByRole("checkbox", { name: /Autopilot menyala/ }));
    await user.click(screen.getByRole("button", { name: /Tinjau perubahan/ }));
    const d = within(await screen.findByRole("dialog", { name: /TERAPKAN PENGATURAN/ }));
    expect(d.queryByTestId("review-autopilot")).toBeNull();
    expect(d.getByTestId("review-memperketat")).toHaveTextContent("Autopilot menyala");
  });
});
