import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { handleMock } from "../../mock/handler";
import { cliEdit } from "../../mock/u4strategy";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import { outcomeText } from "../../src/i18n/u3";
import { u4s } from "../../src/i18n/u4strategy";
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

const area = () => screen.getByTestId("code-area") as HTMLTextAreaElement;
const SLOW = { timeout: 4000 };

async function openEditor(path: string) {
  const user = userEvent.setup();
  wrap(<App />, path);
  await waitFor(() => expect(area().value).toContain("---"), SLOW);
  return user;
}

describe("strategy editor", () => {
  it("draft: live validation marks the line in the gutter, holds save, then saves with the loaded sha256", async () => {
    const user = await openEditor("/strategi/demo/mean-revert/edit");
    expect(screen.getByTestId("edit-mode")).toHaveTextContent(/Draft/);
    const original = area().value;
    fireEvent.change(area(), { target: { value: original.replace("fast: 10", "fast: 90") } });
    await waitFor(() => expect(screen.getByTestId("validation-errors")).toHaveTextContent(/baris 14/), SLOW);
    expect(document.querySelector('[data-line="14"]')).toHaveClass("code-line-bad");
    await user.click(screen.getByRole("button", { name: `${u4s.actions.save}…` }));
    let dialog = await screen.findByRole("dialog", { name: /SIMPAN STRATEGI/ });
    expect(within(dialog).getByRole("button", { name: u4s.actions.save })).toBeDisabled();
    expect(within(dialog).getByText(u4s.actions.invalidHold)).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: /^Batal/ }));
    expect(posts).toHaveLength(0);

    fireEvent.change(area(), { target: { value: `${original}Catatan tambahan.\n` } });
    await waitFor(() => expect(screen.getByText(u4s.validation.ok)).toBeInTheDocument(), SLOW);
    await user.click(screen.getByRole("button", { name: `${u4s.actions.save}…` }));
    dialog = await screen.findByRole("dialog", { name: /SIMPAN STRATEGI/ });
    await user.click(within(dialog).getByRole("button", { name: u4s.actions.save }));
    expect(await within(dialog).findByTestId("outcome")).toHaveTextContent(outcomeText("strategy-save", "saved"));
    expect(posts[0]?.path).toBe("/api/v1/profiles/demo/actions/strategy-save");
    expect(Object.keys(posts[0]?.body ?? {}).sort()).toEqual(["base_sha256", "content", "idempotency_key", "strategy"]);
    expect(String(posts[0]?.body.base_sha256)).toMatch(/^[0-9a-f]{64}$/);
    expect(posts[0]?.body.content).toContain("Catatan tambahan.");
  });

  it("active: save becomes a staged version; activation shows the exact text + sha256 and needs the typed name", async () => {
    const user = await openEditor("/strategi/demo/momentum/edit");
    expect(screen.getByTestId("edit-mode")).toHaveTextContent(/TIDAK menyentuh berkas/);
    fireEvent.change(area(), { target: { value: area().value.replace("fast: 20", "fast: 12") } });
    await waitFor(() => expect(screen.getByText(u4s.validation.ok)).toBeInTheDocument(), SLOW);
    await user.click(screen.getByRole("button", { name: `${u4s.actions.save}…` }));
    let dialog = await screen.findByRole("dialog", { name: /SIMPAN STRATEGI/ });
    expect(dialog).toHaveTextContent(/VERSI BERTAHAP/);
    await user.click(within(dialog).getByRole("button", { name: u4s.actions.save }));
    expect(await within(dialog).findByTestId("outcome")).toHaveTextContent(outcomeText("strategy-save", "staged"));
    await user.click(within(dialog).getByRole("button", { name: /^Tutup/ }));

    const activate = await screen.findByRole("button", { name: /Aktifkan versi #\d+/ }, SLOW);
    await user.click(activate);
    dialog = await screen.findByRole("dialog", { name: /AKTIFKAN STRATEGI/ }, SLOW);
    expect(within(dialog).getByTestId("exact-text")).toHaveTextContent("fast: 12");
    const confirm = within(dialog).getByRole("button", { name: u4s.actions.activate });
    expect(confirm).toBeDisabled();
    await user.type(within(dialog).getByLabelText(/ketik nama profil/), "demo");
    await user.click(confirm);
    expect(await within(dialog).findByTestId("outcome")).toHaveTextContent(outcomeText("strategy-activate", "activated"));
    const act = posts.find((p) => p.path.endsWith("/strategy-activate"));
    expect(act?.body).toMatchObject({ strategy: "momentum", confirm: "demo" });
    expect(typeof act?.body.version_id).toBe("number");
    expect(String(act?.body.sha256)).toMatch(/^[0-9a-f]{64}$/);
  });

  it("base_changed keeps the operator's text and offers a reload of the base", async () => {
    const user = await openEditor("/strategi/demo/mean-revert/edit");
    const mine = `${area().value}Teks saya.\n`;
    fireEvent.change(area(), { target: { value: mine } });
    cliEdit("demo", "mean-revert", `${area().value}Diubah dari shell.\n`);
    await waitFor(() => expect(screen.getByText(u4s.validation.ok)).toBeInTheDocument(), SLOW);
    await user.click(screen.getByRole("button", { name: `${u4s.actions.save}…` }));
    const dialog = await screen.findByRole("dialog", { name: /SIMPAN STRATEGI/ });
    await user.click(within(dialog).getByRole("button", { name: u4s.actions.save }));
    expect(await within(dialog).findByTestId("outcome")).toHaveTextContent("[FAIL]");
    await user.click(within(dialog).getByRole("button", { name: /^Batal/ }));
    expect(await screen.findByTestId("stale-banner")).toBeInTheDocument();
    expect(area().value).toBe(mine);
    await user.click(screen.getByRole("button", { name: u4s.actions.reload }));
    await waitFor(() => expect(screen.getByTestId("stale-banner")).toHaveTextContent(/Dasar dimuat ulang/));
    expect(area().value).toBe(mine);
  });

  it("cannot act: editing and validation work, every write is disabled with the reason", async () => {
    jar.extra = "taos_act=off";
    await openEditor("/strategi/demo/mean-revert/edit");
    fireEvent.change(area(), { target: { value: `${area().value}x\n` } });
    expect(screen.getByRole("button", { name: `${u4s.actions.save}…` })).toBeDisabled();
    expect(screen.getAllByText(/tidak terdaftar sebagai operator/).length).toBeGreaterThan(0);
    await waitFor(() => expect(screen.getByText(u4s.validation.ok)).toBeInTheDocument(), SLOW);
  });

  it("archived: read-only with the reason; restore offers draft or watch, never active", async () => {
    const user = await openEditor("/strategi/demo/momentum/edit");
    await user.click(screen.getByRole("button", { name: `${u4s.actions.archive}…` }));
    const dialog = await screen.findByRole("dialog", { name: /ARSIPKAN STRATEGI/ });
    await user.type(within(dialog).getByLabelText(/ketik nama profil/), "demo{Enter}");
    expect(await within(dialog).findByTestId("outcome")).toHaveTextContent(outcomeText("strategy-archive", "archived"));
    await user.click(within(dialog).getByRole("button", { name: /^Tutup/ }));
    await waitFor(() => expect(area()).toHaveAttribute("readonly"), SLOW);
    expect(screen.getByTestId("edit-mode")).toHaveTextContent(u4s.editReason.archived ?? "");
    expect(screen.getByRole("button", { name: `${u4s.actions.restoreDraft}…` })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: `${u4s.actions.restoreWatch}…` })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: `${u4s.actions.activate}…` })).toBeNull();
  });
});

describe("activation binds the shown text to the sha sent (review M1)", () => {
  it("a file changed after display: no dialog, a stale line, data reloaded; the next try binds the new sha", async () => {
    const user = await openEditor("/strategi/demo/mean-revert/edit");
    const before = area().value;
    cliEdit("demo", "mean-revert", before.replace("# mean-revert", "# mean-revert (cli)"));
    await user.click(screen.getByRole("button", { name: `${u4s.actions.activate}…` }));
    expect(await screen.findByTestId("activate-why")).toHaveTextContent(u4s.actions.bindStale);
    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(area().value).toContain("(cli)"), SLOW);
    await user.click(screen.getByRole("button", { name: `${u4s.actions.activate}…` }));
    const dialog = await screen.findByRole("dialog", { name: /AKTIFKAN/ }, SLOW);
    expect(within(dialog).getByText(/\(cli\)/)).toBeInTheDocument();
    expect(posts.filter((p) => p.path.endsWith("/strategy-activate"))).toEqual([]);
  });
});

describe("new strategy and versions", () => {
  it("creates a draft from a template and opens it in the editor", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/strategi/demo/_baru");
    await screen.findByText("ema-trend-4h", {}, SLOW);
    const name = screen.getByLabelText(u4s.newPage.name);
    await user.type(name, "Bad");
    expect(screen.getByText(u4s.newPage.nameBad)).toBeInTheDocument();
    await user.clear(name);
    await user.type(name, "trend-baru");
    await user.click(screen.getByRole("button", { name: `${u4s.newPage.create}…` }));
    const dialog = await screen.findByRole("dialog", { name: /STRATEGI BARU · trend-baru/ });
    await user.click(within(dialog).getByRole("button", { name: u4s.newPage.create }));
    expect(await within(dialog).findByTestId("outcome")).toHaveTextContent(outcomeText("strategy-create", "created"));
    expect(posts[0]?.body).toMatchObject({ strategy: "trend-baru", template: "ema-trend-4h" });
    await user.click(within(dialog).getByRole("button", { name: /^Tutup/ }));
    await waitFor(() => expect(area().value).toContain("name: trend-baru"), SLOW);
  });

  it("versions: diff side by side, load an old version into the editor", async () => {
    // A staged version made elsewhere, so there is something to compare.
    const src = (handleMock({ method: "GET", url: "/api/v1/profiles/demo/strategies/momentum/source", cookie: "taos_auth=tailnet" }).body as { data: { content: string; sha256: string } }).data;
    handleMock({
      method: "POST",
      url: "/api/v1/profiles/demo/actions/strategy-save",
      cookie: "taos_auth=tailnet",
      contentType: "application/json",
      headers: { "x-taos-action": "1" },
      body: JSON.stringify({ idempotency_key: "ui-test-key-00000001", strategy: "momentum", content: src.content.replace("fast: 20", "fast: 11"), base_sha256: src.sha256 }),
    });
    const user = userEvent.setup();
    wrap(<App />, "/strategi/demo/momentum/versi");
    const rows = await screen.findAllByTestId("version-row", {}, SLOW);
    expect(rows[0]).toHaveTextContent(/TAHAP/);
    expect(rows[1]).toHaveTextContent(u4s.versionsPane.live);
    expect(within(rows[0] as HTMLElement).getByRole("link", { name: u4s.versionsPane.backtest })).toHaveAttribute("href", expect.stringMatching(/\?bt=\d+#backtest$/));
    await user.click(within(rows[0] as HTMLElement).getByRole("button", { name: u4s.versionsPane.diffLive }));
    expect(await screen.findByTestId("diff-unified", {}, SLOW)).toHaveTextContent("fast: 11");
    await user.click(screen.getByRole("button", { name: u4s.diff.split }));
    expect(screen.getByTestId("diff-split")).toHaveTextContent("fast: 20");
    await user.click(within(rows[0] as HTMLElement).getByRole("link", { name: u4s.versionsPane.restore }));
    await waitFor(() => expect(area().value).toContain("fast: 11"), SLOW);
    expect(screen.getByText(/dimuat dari versi #/)).toBeInTheDocument();
  });
});
