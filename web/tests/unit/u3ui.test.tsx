import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useActionRunner } from "../../src/actions/useActionRunner";
import { ApiError } from "../../src/api/client";
import type { ActionArgs } from "../../src/api/endpointsU3";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import { cannotActText, errorText, outcomeText, u3 } from "../../src/i18n/u3";
import { jar, server } from "./setup";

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

/** Every action POST the app sends: path, header and body. */
const posts: { path: string; header: string | null; body: Record<string, unknown> }[] = [];
function onRequest({ request }: { request: Request }) {
  if (request.method !== "POST" || !request.url.includes("/actions/")) return;
  void request
    .clone()
    .json()
    .then((body: Record<string, unknown>) => posts.push({ path: new URL(request.url).pathname, header: request.headers.get("X-TAOS-Action"), body }));
}
beforeEach(() => {
  posts.length = 0;
  server.events.on("request:start", onRequest);
});
afterEach(() => server.events.removeAllListeners());

async function openKill(path = "/risiko/demo") {
  const user = userEvent.setup();
  wrap(<App />, path);
  await screen.findByTestId("kill-row-global");
  await screen.findAllByText(/bertindak sebagai/);
  await user.keyboard("{Shift>}K{/Shift}");
  const dialog = await screen.findByRole("dialog", { name: /KILL SWITCH · SEMUA VENUE/ });
  return { user, dialog };
}

describe("kill switch confirmation", () => {
  it("Shift+K opens it with profile, mode, scope; confirm stays disabled until the name is typed; sends only the schema keys", async () => {
    const { user, dialog } = await openKill();
    const d = within(dialog);
    expect(d.getByText("demo", { selector: "dd" })).toBeInTheDocument();
    expect(d.getByText("PAPER")).toBeInTheDocument();
    expect(d.getByText(/global · semua venue/)).toBeInTheDocument();
    expect(d.getByText(/bertindak sebagai operator@example\.com · mock-laptop/)).toBeInTheDocument();
    expect(d.queryByLabelText(/^alasan$/)).toBeNull();
    const confirm = d.getByRole("button", { name: u3.kill.confirm });
    expect(confirm).toBeDisabled();
    const name = d.getByLabelText(/ketik nama profil/);
    expect(name).toHaveFocus();
    await user.type(name, "dem");
    expect(confirm).toBeDisabled();
    expect(d.getByText(u3.dialog.typeMismatch)).toBeInTheDocument();
    await user.type(name, "o{Enter}");
    expect(await d.findByTestId("outcome")).toHaveTextContent(`[ OK ] ${outcomeText("kill", "kill_on")}`);
    expect(d.getByRole("link", { name: /lihat audit/ })).toHaveAttribute("href", expect.stringMatching(/^\/audit\/demo\?id=web_action%3Aa-/));
    expect(posts).toHaveLength(1);
    expect(posts[0]?.path).toBe("/api/v1/profiles/demo/actions/kill");
    expect(posts[0]?.header).toBe("1");
    expect(Object.keys(posts[0]?.body ?? {}).sort()).toEqual(["confirm", "idempotency_key"]);
    expect(String(posts[0]?.body.idempotency_key)).toMatch(/^[A-Za-z0-9_-]{16,64}$/);
    expect(await screen.findByText(/KILL SWITCH KILL AKTIF untuk seluruh profil demo/)).toBeInTheDocument();
    expect(screen.getByTestId("outcome-bar")).toHaveTextContent(outcomeText("kill", "kill_on"));
  });

  it("a double click sends exactly one request", async () => {
    const { user, dialog } = await openKill();
    const d = within(dialog);
    await user.type(d.getByLabelText(/ketik nama profil/), "demo");
    const confirm = d.getByRole("button", { name: u3.kill.confirm });
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    fireEvent.submit(confirm.closest("form") as HTMLFormElement);
    expect(await d.findByTestId("outcome")).toHaveTextContent("[ OK ]");
    expect(posts).toHaveLength(1);
  });

  it("Esc (dialog cancel) closes without sending anything", async () => {
    const { dialog } = await openKill();
    fireEvent(dialog, new Event("cancel", { cancelable: true }));
    await waitFor(() => expect(screen.queryByRole("dialog", { name: /KILL SWITCH/ })).toBeNull());
    expect(posts).toHaveLength(0);
    expect(screen.queryByTestId("outcome-bar")).toBeNull();
  });

  it("the status bar KILL segment opens the same confirmation (touch path)", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/");
    await user.click(await screen.findByRole("button", { name: /Kill switch off\. Aktifkan/ }));
    expect(await screen.findByRole("dialog", { name: /KILL SWITCH · SEMUA VENUE/ })).toBeInTheDocument();
  });

  it("an unknown outcome offers a resend with the SAME key; the daemon answers the stored result", async () => {
    jar.extra = "taos_act_fault=timeout";
    const { user, dialog } = await openKill();
    const d = within(dialog);
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await d.findByTestId("outcome")).toHaveTextContent(`[FAIL] ${errorText("daemon_unavailable")}`);
    await user.click(d.getByRole("button", { name: u3.dialog.retry }));
    expect(await d.findByTestId("outcome")).toHaveTextContent("[ OK ]");
    expect(d.getByText(u3.dialog.replayed)).toBeInTheDocument();
    expect(posts).toHaveLength(2);
    expect(posts[0]?.body.idempotency_key).toBe(posts[1]?.body.idempotency_key);
  });

  it("panic that cannot close everything says so loudly", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/risiko/hl-micro");
    const row = await screen.findByTestId("kill-row-hl");
    await screen.findAllByText(/bertindak sebagai/);
    await user.click(within(row).getByRole("button", { name: "PANIC" }));
    const d = within(await screen.findByRole("dialog", { name: /PANIC · VENUE hl/ }));
    expect(d.getByTestId("live-band")).toHaveTextContent("LIVE_MICRO");
    await user.type(d.getByLabelText(/ketik nama profil/), "hl-micro{Enter}");
    expect(await d.findByTestId("panic-remaining")).toHaveTextContent(/1 posisi BELUM tertutup/);
    expect(posts[0]?.body).toMatchObject({ venue: "hl", confirm: "hl-micro" });
  });
});

describe("cannot act", () => {
  it("buttons stay visible but disabled, with the translated reason", async () => {
    jar.extra = "taos_act=off; taos_act_reason=not_privilege_separated";
    wrap(<App />, "/risiko/demo");
    const row = await screen.findByTestId("kill-row-global");
    expect(within(row).getByRole("button", { name: "KILL" })).toBeDisabled();
    expect(within(row).getByRole("button", { name: "PANIC" })).toBeDisabled();
    expect((await screen.findAllByText(cannotActText("not_privilege_separated"))).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/\[HANYA-BACA\]/).length).toBeGreaterThan(0);
  });

  it("a daemon without UI socket disables actions on that profile", async () => {
    jar.extra = "taos_daemon_ui=off";
    wrap(<App />, "/risiko/demo");
    expect((await screen.findAllByText(cannotActText("daemon_no_ui_socket"))).length).toBeGreaterThan(0);
    expect(within(screen.getByTestId("kill-row-global")).getByRole("button", { name: "KILL" })).toBeDisabled();
  });
});

describe("resume", () => {
  it("states the loss-limit rule (CLI rule: allowed) and reports loss_limit_trip after resuming", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/risiko/hl-micro");
    const row = await screen.findByTestId("kill-row-hl");
    await screen.findAllByText(/bertindak sebagai/);
    await user.click(within(row).getByRole("button", { name: /Resume/ }));
    const d = within(await screen.findByRole("dialog", { name: /RESUME · VENUE hl/ }));
    expect(d.getByText(u3.resume.lossRule)).toBeInTheDocument();
    const confirm = d.getByRole("button", { name: u3.resume.confirm });
    await user.type(d.getByLabelText(/ketik nama profil/), "hl-micro");
    expect(confirm).toBeDisabled();
    expect(d.getByText(u3.dialog.block.reason as string)).toBeInTheDocument();
    await user.type(d.getByLabelText(/^alasan$/), "loss reviewed");
    await user.click(confirm);
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("resume", "resumed"));
    expect(d.getByTestId("loss-limit-note")).toHaveTextContent(u3.resume.lossCleared);
    expect(posts.at(-1)?.body).toMatchObject({ venue: "hl", confirm: "hl-micro", reason: "loss reviewed" });
  });
});

describe("strategy pause", () => {
  it("pause is one confirm; un-pause needs the typed name (no reason key)", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/strategi/demo/momentum");
    await screen.findAllByText(/bertindak sebagai/);
    await user.click(await screen.findByRole("button", { name: `${u3.strategy.pause}…` }));
    let d = within(await screen.findByRole("dialog", { name: /JEDA STRATEGI · momentum/ }));
    expect(d.queryByLabelText(/ketik nama profil/)).toBeNull();
    await user.click(d.getByRole("button", { name: u3.strategy.pause }));
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("strategy-pause", "paused"));
    await user.click(d.getByRole("button", { name: /Tutup/ }));
    await user.click(await screen.findByRole("button", { name: `${u3.strategy.unpause}…` }));
    d = within(await screen.findByRole("dialog", { name: /LANJUTKAN STRATEGI/ }));
    expect(d.queryByLabelText(/^alasan$/)).toBeNull();
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("strategy-unpause", "unpaused"));
    expect(posts.at(-1)?.body).toMatchObject({ strategy: "momentum", confirm: "demo" });
    expect(Object.keys(posts.at(-1)?.body ?? {})).not.toContain("reason");
  });
});

describe("memory proposals", () => {
  it("accept sends the content check code", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/agent/demo");
    const first = (await screen.findAllByTestId("proposal"))[0] as HTMLElement;
    await screen.findAllByText(/bertindak sebagai/);
    await user.click(within(first).getByRole("button", { name: "Terima…" }));
    const d = within(await screen.findByRole("dialog", { name: /TERIMA USULAN MEMORI #4/ }));
    await user.click(d.getByRole("button", { name: "Terima" }));
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("memory-accept", "accepted"));
    expect(posts[0]?.body).toMatchObject({ proposal_id: 4, check: "a1b2c3" });
  });
});

describe("operator chat", () => {
  it("states its powers, sends on Enter, keeps Shift+Enter as a newline, then shows the reply", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/agent/demo");
    expect(await screen.findByText(u3.chat.notice)).toBeInTheDocument();
    const box = await screen.findByRole("textbox", { name: u3.chat.placeholder });
    await waitFor(() => expect(box).toBeEnabled());
    await user.type(box, "baris satu{Shift>}{Enter}{/Shift}baris dua");
    expect(box).toHaveValue("baris satu\nbaris dua");
    expect(posts).toHaveLength(0);
    await user.type(box, "{Enter}");
    expect(box).toHaveValue("");
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ path: "/api/v1/profiles/demo/actions/chat", header: "1", body: { text: "baris satu\nbaris dua" } });
    expect(await screen.findByText(/Diterima: "baris satu/, {}, { timeout: 8000 })).toBeInTheDocument();
  }, 15_000);

  it("is disabled with the reason when the session cannot act", async () => {
    jar.extra = "taos_act=off";
    wrap(<App />, "/agent/demo");
    const box = await screen.findByRole("textbox", { name: u3.chat.placeholder });
    await waitFor(() => expect(box).toHaveAttribute("placeholder", cannotActText("not_operator")));
    expect(box).toBeDisabled();
  });
});

describe("useActionRunner keys", () => {
  function hook(run: (a: ActionArgs) => Promise<never>) {
    const client = new QueryClient();
    return renderHook(() => useActionRunner(run, []), { wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider> });
  }
  it("keeps the key after an unknown outcome and rotates it after a definitive refusal", async () => {
    const seen: string[] = [];
    let fail = new ApiError(503, "daemon_unavailable", "x");
    const { result } = hook((a) => {
      seen.push(a.idempotencyKey);
      return Promise.reject(fail);
    });
    await act(() => result.current.send({}));
    await act(() => result.current.send({}));
    expect(seen[0]).toBe(seen[1]);
    fail = new ApiError(409, "refused", "x", null, { result_code: "not_paused" });
    await act(() => result.current.send({}));
    await act(() => result.current.send({}));
    expect(seen[3]).not.toBe(seen[2]);
    expect(result.current.phase).toMatchObject({ s: "fail", unknown: false });
  });
});
