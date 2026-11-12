import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { App } from "../../src/app/App";
import { PrefsProvider } from "../../src/app/prefs";
import { errorText } from "../../src/i18n/u3";
import { reasonText } from "../../src/i18n/u5";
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

const dialog = () => screen.getByRole("dialog");

async function evaluateWithPaper(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByLabelText(/profil paper pembanding/), "demo");
  await user.click(screen.getByRole("button", { name: "Evaluasi ulang" }));
  await waitFor(() => expect(screen.getByTestId("next-ready")).toHaveTextContent("SIAP"));
}

describe("Promosi mode screen", () => {
  it("shadow → live_micro: promote with profile AND mode typed, then commit after the cool-off", async () => {
    jar.extra = "taos_mock_cooloff=0";
    const user = userEvent.setup();
    wrap(<App />, "/sistem/hl-shadow/promosi");
    expect(await screen.findByTestId("next-live-band")).toHaveTextContent("UANG SUNGGUHAN");
    expect(screen.getByTestId("next-ready")).toHaveTextContent("BELUM SIAP");
    expect(screen.getByTestId("check-compared_with_paper")).toHaveTextContent("[FAIL]");
    await evaluateWithPaper(user);

    await user.click(screen.getByRole("button", { name: /Promosikan ke live_micro/ }));
    const d = dialog();
    expect(within(d).getByTestId("live-band")).toHaveTextContent("LIVE_MICRO");
    const confirm = within(d).getByRole("button", { name: "Tahap promosi" });
    await user.type(within(d).getByLabelText(/ketik nama profil/), "hl-shadow");
    expect(confirm).toBeDisabled();
    await user.type(within(d).getByLabelText(/ketik juga mode tujuan/), "live_micro");
    await user.click(confirm);
    await waitFor(() => expect(within(d).getByTestId("outcome")).toHaveTextContent("[ OK ]"));
    expect(posts[0]).toMatchObject({ path: "/api/v1/profiles/hl-shadow/actions/promote", body: { target: "live_micro", confirm: "hl-shadow", confirm_mode: "live_micro", paper_profile: "demo" } });
    await user.click(within(d).getByRole("button", { name: /^Tutup/ }));

    const commit = await screen.findByRole("button", { name: /Commit ke live_micro/ });
    await waitFor(() => expect(commit).toBeEnabled());
    await user.click(commit);
    const c = dialog();
    await user.type(within(c).getByLabelText(/ketik nama profil/), "hl-shadow");
    await user.type(within(c).getByLabelText(/ketik juga mode tujuan/), "live_micro");
    await user.click(within(c).getByRole("button", { name: "Commit promosi" }));
    await waitFor(() => expect(within(c).getByTestId("outcome")).toHaveTextContent("[ OK ]"));
    expect(posts[1]?.body).toMatchObject({ confirm: "hl-shadow", confirm_mode: "live_micro" });
    await user.click(within(c).getByRole("button", { name: /^Tutup/ }));
    expect(await screen.findByTestId("restart-notice")).toHaveTextContent("RESTART DIBUTUHKAN");
    expect(screen.getByRole("link", { name: /Restart daemon di Pengaturan/ })).toHaveAttribute("href", "/pengaturan/hl-shadow#restart");
  });

  it("commit stays disabled with the reason during the cool-off; cancel needs no typing", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/sistem/hl-shadow/promosi");
    await evaluateWithPaper(user);
    await user.click(screen.getByRole("button", { name: /Promosikan ke live_micro/ }));
    await user.type(within(dialog()).getByLabelText(/ketik nama profil/), "hl-shadow");
    await user.type(within(dialog()).getByLabelText(/ketik juga mode tujuan/), "live_micro");
    await user.click(within(dialog()).getByRole("button", { name: "Tahap promosi" }));
    await waitFor(() => expect(within(dialog()).getByTestId("outcome")).toHaveTextContent("[ OK ]"));
    await user.click(within(dialog()).getByRole("button", { name: /^Tutup/ }));

    expect(await screen.findByTestId("stage-countdown")).toHaveTextContent(/Commit bisa dalam 1[45]:\d\d/);
    expect(screen.getByRole("button", { name: /Commit ke live_micro/ })).toBeDisabled();
    expect(screen.getByText(/masa tenang masih berjalan/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Batalkan tahap/ }));
    await user.click(within(dialog()).getByRole("button", { name: "Batalkan tahap" }));
    await waitFor(() => expect(within(dialog()).getByTestId("outcome")).toHaveTextContent("[ OK ]"));
    expect(posts.map((p) => p.path.split("/").pop())).toEqual(["promote", "promote-cancel"]);
  });

  it("Esc cancels the promote dialog without sending", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/sistem/hl-shadow/promosi");
    await evaluateWithPaper(user);
    await user.click(screen.getByRole("button", { name: /Promosikan ke live_micro/ }));
    // jsdom has no native Esc for <dialog>: the browser fires `cancel` (covered in e2e).
    fireEvent(dialog(), new Event("cancel", { cancelable: true }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(posts).toEqual([]);
  });

  it("paper: next step needs a new profile (no promote button), CLI guidance shown", async () => {
    wrap(<App />, "/sistem/demo/promosi");
    expect(await screen.findByText("PROFIL BARU (lewat CLI)")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Promosikan/ })).toBeNull();
    expect(screen.getByText(/needs a NEW profile/)).toBeInTheDocument();
  });

  it("live_micro: demote is refused while positions are open, translated", async () => {
    const user = userEvent.setup();
    wrap(<App />, "/sistem/hl-micro/promosi");
    expect(await screen.findByTestId("current-live-band")).toHaveTextContent("UANG SUNGGUHAN");
    await user.click(await screen.findByRole("button", { name: /Turunkan ke shadow/ }));
    await user.type(within(dialog()).getByLabelText(/ketik nama profil/), "hl-micro");
    await user.click(within(dialog()).getByRole("button", { name: "Turunkan mode" }));
    await waitFor(() => expect(within(dialog()).getByTestId("outcome")).toHaveTextContent(errorText("refused", "positions_open")));
  });

  it("daemon down: not evaluated, reason and CLI hint", async () => {
    wrap(<App />, "/sistem/spot-live/promosi");
    expect(await screen.findByTestId("not-evaluated")).toHaveTextContent(reasonText("daemon_down"));
    expect(screen.queryByRole("button", { name: /Promosikan/ })).toBeNull();
  });

  it("cannot act: promote and demote visible but disabled with the reason", async () => {
    jar.extra = "taos_act=off";
    wrap(<App />, "/sistem/hl-micro/promosi");
    expect(await screen.findByRole("button", { name: /Turunkan ke shadow/ })).toBeDisabled();
    expect(screen.getAllByText(/tidak terdaftar sebagai operator/).length).toBeGreaterThan(0);
  });
});
