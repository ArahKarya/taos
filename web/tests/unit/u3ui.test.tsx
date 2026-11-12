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
import { cannotActText, errorText, outcomeText, ruleText, u3 } from "../../src/i18n/u3";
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

/** Every action POST the app sends: path, headers and body. */
const posts: { path: string; key: string | null; header: string | null; body: Record<string, unknown> }[] = [];
function onRequest({ request }: { request: Request }) {
  if (request.method !== "POST" || !request.url.includes("/actions/")) return;
  void request
    .clone()
    .json()
    .then((body: Record<string, unknown>) => posts.push({ path: new URL(request.url).pathname, key: request.headers.get("Idempotency-Key"), header: request.headers.get("X-TAOS-Action"), body }));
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
  await user.keyboard("{Shift>}K{/Shift}");
  const dialog = await screen.findByRole("dialog", { name: /KILL SWITCH · SEMUA VENUE/ });
  return { user, dialog };
}

describe("kill switch confirmation", () => {
  it("Shift+K opens it with profile, mode, scope and positions; confirm stays disabled until the name is typed", async () => {
    const { user, dialog } = await openKill();
    const d = within(dialog);
    expect(d.getByText("demo", { selector: "dd" })).toBeInTheDocument();
    expect(d.getByText("PAPER")).toBeInTheDocument();
    expect(d.getByText(/global · semua venue/)).toBeInTheDocument();
    expect(d.getByText(/bertindak sebagai operator@example\.com · mock-laptop/)).toBeInTheDocument();
    const confirm = d.getByRole("button", { name: u3.kill.confirm });
    expect(confirm).toBeDisabled();
    const name = d.getByLabelText(/ketik nama profil/);
    expect(name).toHaveFocus();
    await user.type(name, "dem");
    expect(confirm).toBeDisabled();
    expect(d.getByText(u3.dialog.typeMismatch)).toBeInTheDocument();
    await user.type(name, "o{Enter}");
    expect(await d.findByTestId("outcome")).toHaveTextContent(`[ OK ] ${outcomeText("kill_on")}`);
    expect(d.getByRole("link", { name: /lihat audit/ })).toHaveAttribute("href", expect.stringMatching(/^\/audit\/demo\?id=kill_switch%3Au3-/));
    expect(posts).toHaveLength(1);
    expect(posts[0]).toMatchObject({ path: "/api/v1/profiles/demo/actions/kill", header: "1", body: { scope: "global", confirm: "demo" } });
    expect(posts[0]?.key).toBe(posts[0]?.body.idempotency_key);
    // The kill banner and status line follow from the refreshed overview.
    expect(await screen.findByText(/KILL SWITCH KILL AKTIF untuk seluruh profil demo/)).toBeInTheDocument();
    expect(screen.getByTestId("outcome-bar")).toHaveTextContent(outcomeText("kill_on"));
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
    const seg = await screen.findByRole("button", { name: /Kill switch off\. Aktifkan/ });
    await user.click(seg);
    expect(await screen.findByRole("dialog", { name: /KILL SWITCH · SEMUA VENUE/ })).toBeInTheDocument();
  });

  it("an unknown outcome offers a resend with the SAME key; the server answers once", async () => {
    jar.extra = "taos_act_fault=timeout";
    const { user, dialog } = await openKill();
    const d = within(dialog);
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await d.findByTestId("outcome")).toHaveTextContent(`[FAIL] ${errorText("rpc_timeout")}`);
    await user.click(d.getByRole("button", { name: u3.dialog.retry }));
    expect(await d.findByTestId("outcome")).toHaveTextContent("[ OK ]");
    expect(d.getByText(u3.dialog.replayed)).toBeInTheDocument();
    expect(posts).toHaveLength(2);
    expect(posts[0]?.key).toBe(posts[1]?.key);
  });
});

describe("cannot act", () => {
  it("buttons stay visible but disabled, with the reason", async () => {
    jar.extra = "taos_act=off";
    wrap(<App />, "/risiko/demo");
    const row = await screen.findByTestId("kill-row-global");
    expect(within(row).getByRole("button", { name: "KILL" })).toBeDisabled();
    expect(within(row).getByRole("button", { name: "PANIC" })).toBeDisabled();
    expect((await screen.findAllByText(cannotActText("not_operator"))).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/\[HANYA-BACA\]/).length).toBeGreaterThan(0);
  });
});

describe("resume", () => {
  it("shows the server rule and refuses a loss-limit kill until its period ends", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/risiko/hl-micro");
    const row = await screen.findByTestId("kill-row-hl");
    await user.click(within(row).getByRole("button", { name: /Resume/ }));
    const dialog = await screen.findByRole("dialog", { name: /RESUME · VENUE hl/ });
    const d = within(dialog);
    expect(d.getByTestId("live-band")).toHaveTextContent("LIVE_MICRO");
    expect(d.getByText(ruleText("loss_limit_active"))).toBeInTheDocument();
    await user.type(d.getByLabelText(/ketik nama profil/), "hl-micro");
    await user.type(d.getByLabelText(/^alasan$/), "reviewed the loss");
    expect(d.getByRole("button", { name: u3.resume.confirm })).toBeDisabled();
    expect(d.getAllByText(/Server menolak resume sampai/).length).toBeGreaterThan(0);
  });

  it("an operator kill needs the typed name and a reason, then resumes", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/risiko/demo");
    await screen.findByTestId("kill-row-global");
    await user.keyboard("{Shift>}K{/Shift}");
    let d = within(await screen.findByRole("dialog"));
    await user.type(d.getByLabelText(/ketik nama profil/), "demo{Enter}");
    await d.findByTestId("outcome");
    await user.click(d.getByRole("button", { name: /Tutup/ }));
    const row = screen.getByTestId("kill-row-global");
    await user.click(await within(row).findByRole("button", { name: /Resume/ }));
    d = within(await screen.findByRole("dialog", { name: /RESUME · SEMUA VENUE/ }));
    const confirm = d.getByRole("button", { name: u3.resume.confirm });
    await user.type(d.getByLabelText(/ketik nama profil/), "demo");
    expect(confirm).toBeDisabled();
    expect(d.getByText(u3.dialog.block.reason as string)).toBeInTheDocument();
    await user.type(d.getByLabelText(/^alasan$/), "false alarm");
    expect(confirm).toBeEnabled();
    await user.click(confirm);
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("resumed"));
    expect(posts.at(-1)?.body).toMatchObject({ scope: "global", confirm: "demo", reason: "false alarm" });
  });
});

describe("strategy pause", () => {
  it("pause is one confirm (no typing), un-pause needs name and reason", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/strategi/demo/momentum");
    await user.click(await screen.findByRole("button", { name: `${u3.strategy.pause}…` }));
    let d = within(await screen.findByRole("dialog", { name: /JEDA STRATEGI · momentum/ }));
    expect(d.queryByLabelText(/ketik nama profil/)).toBeNull();
    await user.click(d.getByRole("button", { name: u3.strategy.pause }));
    expect(await d.findByTestId("outcome")).toHaveTextContent(outcomeText("strategy_paused"));
    await user.click(d.getByRole("button", { name: /Tutup/ }));
    await user.click(await screen.findByRole("button", { name: `${u3.strategy.resume}…` }));
    d = within(await screen.findByRole("dialog", { name: /LANJUTKAN STRATEGI/ }));
    expect(d.getByLabelText(/ketik nama profil/)).toBeInTheDocument();
    expect(d.getByLabelText(/^alasan$/)).toBeInTheDocument();
  });
});

describe("operator chat", () => {
  it("states its powers, sends on Enter, keeps Shift+Enter as a newline, streams the reply", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/agent/demo");
    expect(await screen.findByText(u3.chat.notice)).toBeInTheDocument();
    const box = await screen.findByRole("textbox", { name: u3.chat.placeholder });
    await user.type(box, "baris satu{Shift>}{Enter}{/Shift}baris dua");
    expect(box).toHaveValue("baris satu\nbaris dua");
    expect(posts).toHaveLength(0);
    await user.type(box, "{Enter}");
    expect(await screen.findByText(/Diterima: "baris satu/)).toBeInTheDocument();
    expect(box).toHaveValue("");
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0]).toMatchObject({ path: "/api/v1/profiles/demo/actions/chat", header: "1", body: { message: "baris satu\nbaris dua" } });
  });

  it("is disabled with the reason when the session cannot act", async () => {
    jar.extra = "taos_act=off";
    wrap(<App />, "/agent/demo");
    const box = await screen.findByRole("textbox", { name: u3.chat.placeholder });
    expect(box).toBeDisabled();
    expect(box).toHaveAttribute("placeholder", cannotActText("not_operator"));
  });
});

describe("useActionRunner keys", () => {
  function hook(run: (a: ActionArgs) => Promise<never>) {
    const client = new QueryClient();
    return renderHook(() => useActionRunner(run, []), { wrapper: ({ children }) => <QueryClientProvider client={client}>{children}</QueryClientProvider> });
  }
  it("keeps the key after an unknown outcome and rotates it after a definitive refusal", async () => {
    const seen: string[] = [];
    let fail = new ApiError(504, "rpc_timeout", "x");
    const { result } = hook((a) => {
      seen.push(a.idempotencyKey);
      return Promise.reject(fail);
    });
    await act(() => result.current.send({}));
    await act(() => result.current.send({}));
    expect(seen[0]).toBe(seen[1]);
    fail = new ApiError(400, "confirm_mismatch", "x");
    await act(() => result.current.send({}));
    await act(() => result.current.send({}));
    expect(seen[3]).not.toBe(seen[2]);
    expect(result.current.phase).toMatchObject({ s: "fail", unknown: false });
  });
});
