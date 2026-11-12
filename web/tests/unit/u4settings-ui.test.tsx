import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { handleMock } from "../../mock/handler";
import type { Settings } from "../../src/api/typesU4";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import { outcomeText, u3 } from "../../src/i18n/u3";
import { u4 } from "../../src/i18n/u4settings";
import { jar, server } from "./setup";

let client: QueryClient;
function wrap(ui: ReactNode, path: string) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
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

async function openSettings(profile: string) {
  const user = userEvent.setup();
  wrap(<App />, `/pengaturan/${profile}`);
  await screen.findByRole("heading", { name: /Batas risiko/ });
  await screen.findAllByText(/bertindak sebagai/);
  return user;
}

function fieldInput(path: string): HTMLInputElement {
  const row = document.querySelector(`[data-path="${path}"]`) as HTMLElement;
  return within(row).getAllByRole("textbox")[0] as HTMLInputElement;
}

describe("Pengaturan: edit → review → apply", () => {
  it("live_micro: loosening is staged 30 min, tightening written now; the review groups and warns", async () => {
    const user = await openSettings("hl-micro");
    await user.clear(fieldInput("risk.max_order_pct"));
    await user.type(fieldInput("risk.max_order_pct"), "3");
    await user.clear(fieldInput("risk.daily_loss_pct"));
    await user.type(fieldInput("risk.daily_loss_pct"), "1.5");
    const bar = screen.getByTestId("review-bar");
    expect(bar).toHaveTextContent("2 perubahan");
    await user.click(within(bar).getByRole("button", { name: /Tinjau perubahan/ }));
    const d = within(await screen.findByRole("dialog", { name: /TERAPKAN PENGATURAN/ }));
    expect(d.getByTestId("review-melonggarkan")).toHaveTextContent(/Ukuran order maks\s*2 → 3/);
    expect(d.getByTestId("review-melonggarkan")).toHaveTextContent("ditahan 30 menit");
    expect(d.getByTestId("review-memperketat")).toHaveTextContent(/Rugi harian maks\s*2 → 1\.5/);
    expect(d.getByTestId("review-memperketat")).toHaveTextContent("ditulis sekarang");
    expect(d.getByTestId("review-delay")).toHaveTextContent(/DITAHAN 30 menit/);
    expect(d.getByTestId("review-comments")).toHaveTextContent(/AKAN HILANG/);
    expect(d.getByTestId("live-band")).toHaveTextContent("LIVE_MICRO");
    const confirm = d.getByRole("button", { name: u4.review.confirm });
    expect(confirm).toBeDisabled();
    await user.type(d.getByLabelText(/ketik nama profil/), "hl-micro");
    await user.click(confirm);
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("settings-apply", "applied_and_staged"));
    expect(posts).toHaveLength(1);
    expect(Object.keys(posts[0]?.body ?? {}).sort()).toEqual(["base_hash", "changes", "confirm", "idempotency_key"]);
    expect(posts[0]?.body.changes).toEqual([
      { path: "risk.max_order_pct", value: "3" },
      { path: "risk.daily_loss_pct", value: "1.5" },
    ]);
    await user.click(d.getByRole("button", { name: /^Tutup/ }));
    expect(await screen.findByTestId("staged-row")).toHaveTextContent(/Ukuran order maks/);
    expect(screen.getByTestId("staged-countdown").textContent).toMatch(/^(30:00|29:5\d)$/);
    expect(screen.queryByTestId("review-bar")).toBeNull();
  });

  it("stale_base: nothing written, edits kept, reload re-reviews against the new file", async () => {
    const user = await openSettings("demo");
    await user.clear(fieldInput("risk.max_order_pct"));
    await user.type(fieldInput("risk.max_order_pct"), "1.5");
    // Someone else writes the file meanwhile.
    const s = (handleMock({ method: "GET", url: "/api/v1/profiles/demo/settings", cookie: "taos_auth=tailnet" }).body as { data: Settings }).data;
    handleMock({
      method: "POST",
      url: "/api/v1/profiles/demo/actions/settings-apply",
      cookie: "taos_auth=tailnet",
      contentType: "application/json",
      headers: { "x-taos-action": "1" },
      body: JSON.stringify({ idempotency_key: "other-device-000001", confirm: "demo", base_hash: s.file.file_hash, changes: [{ path: "agent.max_iterations", value: 10 }] }),
    });
    await user.click(screen.getByRole("button", { name: /Tinjau perubahan/ }));
    const dialog = await screen.findByRole("dialog", { name: /TERAPKAN PENGATURAN/ });
    const d = within(dialog);
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await d.findByTestId("outcome")).toHaveTextContent("[FAIL]");
    expect(d.getByTestId("outcome")).toHaveTextContent(/config\.yaml berubah/);
    await user.click(d.getByRole("button", { name: /^Tutup|^Batal/ }));
    const banner = await screen.findByTestId("stale-banner");
    expect(fieldInput("risk.max_order_pct").value).toBe("1.5");
    await user.click(within(banner).getByRole("button", { name: u4.stale.reload }));
    await waitFor(() => expect(screen.queryByTestId("stale-banner")).toBeNull());
    expect(fieldInput("risk.max_order_pct").value).toBe("1.5");
    await user.click(screen.getByRole("button", { name: /Tinjau perubahan/ }));
    const again = within(await screen.findByRole("dialog", { name: /TERAPKAN PENGATURAN/ }));
    await user.type(again.getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await again.findByTestId("outcome")).toHaveTextContent(outcomeText("settings-apply", "applied"));
    const keys = posts.map((p) => p.body.idempotency_key);
    expect(new Set(keys).size).toBe(2);
  });

  it("invalid input blocks the review with a reason", async () => {
    const user = await openSettings("demo");
    await user.clear(fieldInput("risk.max_order_pct"));
    await user.type(fieldInput("risk.max_order_pct"), "abc");
    const bar = screen.getByTestId("review-bar");
    expect(bar).toHaveTextContent(u4.edits.blockedInvalid);
    expect(within(bar).getByRole("button", { name: /Tinjau perubahan/ })).toBeDisabled();
    await user.click(within(bar).getByRole("button", { name: u4.edits.discard }));
    expect(screen.queryByTestId("review-bar")).toBeNull();
  });
});

describe("Kunci API: write-only", () => {
  it("the value is sent once, cleared at once, never shown or stored", async () => {
    const secret = "Z".repeat(64);
    const user = await openSettings("demo");
    const row = await screen.findByTestId("secret-BINANCE_API_KEY");
    await user.click(within(row).getByRole("button", { name: /Isi…/ }));
    const dialog = await screen.findByRole("dialog", { name: /ISI KUNCI · BINANCE_API_KEY/ });
    const d = within(dialog);
    const input = d.getByTestId("secret-input") as HTMLInputElement;
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("autocomplete", "new-password");
    expect(input).toHaveAttribute("data-1p-ignore");
    expect(input).toHaveAttribute("data-lpignore", "true");
    expect(input).toHaveFocus();
    const confirm = d.getByRole("button", { name: "Isi" });
    await user.type(input, secret);
    expect(confirm).toBeDisabled();
    await user.type(d.getByLabelText(/ketik nama profil/), "demo");
    await user.click(confirm);
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("secret-set", "secret_set"));
    expect(posts[0]?.body).toMatchObject({ name: "BINANCE_API_KEY", value: secret, confirm: "demo" });
    expect(d.queryByTestId("secret-input")).toBeNull();
    expect(d.getByText(/Perlu restart daemon/)).toBeInTheDocument();
    expect(document.body.innerHTML).not.toContain(secret);
    await user.click(d.getByRole("button", { name: /^Tutup/ }));
    expect(document.body.innerHTML).not.toContain(secret);
    expect(JSON.stringify({ ...window.localStorage })).not.toContain(secret);
    expect(JSON.stringify({ ...window.sessionStorage })).not.toContain(secret);
    expect(JSON.stringify(client.getQueryCache().getAll().map((q) => q.state.data))).not.toContain(secret);
    await user.click(within(await screen.findByTestId("secret-BINANCE_API_KEY")).getByRole("button", { name: /Ganti…/ }));
    const again = within(await screen.findByRole("dialog", { name: /ISI KUNCI/ }));
    expect((again.getByTestId("secret-input") as HTMLInputElement).value).toBe("");
  });

  it("a bad format is refused by name of the rule; the field is empty for the next try", async () => {
    const user = await openSettings("demo");
    await user.click(within(await screen.findByTestId("secret-BINANCE_API_KEY")).getByRole("button", { name: /Isi…/ }));
    const d = within(await screen.findByRole("dialog", { name: /ISI KUNCI/ }));
    await user.type(d.getByTestId("secret-input"), "short");
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await d.findByTestId("outcome")).toHaveTextContent(u3.errors.bad_secret_format ?? "");
    expect((d.getByTestId("secret-input") as HTMLInputElement).value).toBe("");
  });

  it("venue keys in live/live_micro: no set button, the CLI instruction instead; unset stays (review L3)", async () => {
    await openSettings("hl-micro");
    const row = await screen.findByTestId("secret-HYPERLIQUID_API_WALLET_KEY");
    expect(within(row).queryByRole("button", { name: /Isi…|Ganti…/ })).toBeNull();
    expect(within(row).getByText(u4.keys.venueCliOnly)).toBeInTheDocument();
    expect(within(row).getByRole("button", { name: /Hapus…/ })).toBeInTheDocument();
    expect(within(screen.getByTestId("secret-ANTHROPIC_API_KEY")).getByRole("button", { name: /Ganti…/ })).toBeInTheDocument();
    const r = handleMock({
      method: "POST",
      url: "/api/v1/profiles/hl-micro/actions/secret-set",
      cookie: "taos_auth=tailnet",
      contentType: "application/json",
      headers: { "x-taos-action": "1" },
      body: JSON.stringify({ idempotency_key: "venue-key-live-0001", confirm: "hl-micro", name: "HYPERLIQUID_API_WALLET_KEY", value: "a".repeat(64) }),
    });
    expect((r.body as { error: { result_code: string } }).error.result_code).toBe("venue_key_live_cli_only");
  });

  it("unset asks for the name and warns when the config requires the key", async () => {
    const user = await openSettings("demo");
    await user.click(within(await screen.findByTestId("secret-ANTHROPIC_API_KEY")).getByRole("button", { name: /Hapus…/ }));
    const d = within(await screen.findByRole("dialog", { name: /HAPUS KUNCI · ANTHROPIC_API_KEY/ }));
    expect(d.getByText(u4.keys.requiredWarn)).toBeInTheDocument();
    expect(d.queryByTestId("secret-input")).toBeNull();
    await user.keyboard("{Escape}");
    expect(posts).toEqual([]);
  });

  it("cannot act: buttons visible but disabled with the reason", async () => {
    jar.extra = "taos_act=off";
    wrap(<App />, "/pengaturan/demo");
    const row = await screen.findByTestId("secret-BINANCE_API_KEY");
    expect(within(row).getByRole("button", { name: /Isi…/ })).toBeDisabled();
    expect((await screen.findAllByText(/tidak terdaftar sebagai operator/)).length).toBeGreaterThan(0);
  });
});

describe("review fixes L2/L3", () => {
  it("secret-set with an unknown outcome: resend stays disabled with a hint until the value is typed again", async () => {
    jar.extra = "taos_act_fault=timeout";
    const user = await openSettings("demo");
    await user.click(within(await screen.findByTestId("secret-BINANCE_API_KEY")).getByRole("button", { name: /Isi…/ }));
    const d = within(await screen.findByRole("dialog", { name: /ISI KUNCI/ }));
    await user.type(d.getByTestId("secret-input"), "Z".repeat(64));
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    const resend = await d.findByRole("button", { name: u3.dialog.retry });
    expect(resend).toBeDisabled();
    expect(d.getAllByText(u3.dialog.secretRetype).length).toBeGreaterThan(0);
    await user.type(d.getByTestId("secret-input"), "Z".repeat(64));
    expect(resend).toBeEnabled();
    await user.click(resend);
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("secret-set", "secret_set"));
    expect(new Set(posts.map((p) => p.body.idempotency_key)).size).toBe(1);
  });

  it("a route change closes an open action dialog; Ctrl+K does not open the palette over it", async () => {
    const user = await openSettings("demo");
    await user.click(within(await screen.findByTestId("secret-GITHUB_TOKEN")).getByRole("button", { name: /Hapus…/ }));
    const dialog = await screen.findByRole("dialog", { name: /HAPUS KUNCI/ });
    await user.keyboard("{Control>}k{/Control}");
    expect(document.querySelectorAll("dialog[open]")).toHaveLength(1);
    await user.type(within(dialog).getByLabelText(/ketik nama profil/), "demo{Enter}");
    await within(dialog).findByTestId("outcome");
    await user.click(within(dialog).getByRole("link", { name: /lihat audit/ }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: /HAPUS KUNCI/ })).toBeNull());
    expect(await screen.findByRole("heading", { name: /Jejak audit/ })).toBeInTheDocument();
  });
});

describe("restart daemon", () => {
  it("typed confirmation, then follows the daemon until it is back on the new hash", async () => {
    const user = await openSettings("demo");
    await user.click(screen.getByRole("button", { name: u4.restart.button }));
    const d = within(await screen.findByRole("dialog", { name: /RESTART DAEMON/ }));
    expect(d.getByText(u4.restart.guard)).toBeInTheDocument();
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("daemon-restart", "restarting"));
    await user.click(d.getByRole("button", { name: /^Tutup/ }));
    await waitFor(() => expect(screen.getByTestId("restart-progress")).toHaveAttribute("data-phase", "back"), { timeout: 12_000 });
    expect(screen.getByTestId("restart-progress")).toHaveTextContent(u4.restart.noRollback);
  }, 20_000);
});
