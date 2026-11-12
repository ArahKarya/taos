import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it } from "vitest";
import { App } from "../../src/app/App";
import { Login } from "../../src/app/Login";
import { PrefsProvider } from "../../src/app/prefs";
import { ProfileContext } from "../../src/app/profile";
import { DecisionsPane } from "../../src/views/trading/DecisionsPane";
import { api } from "../../src/api/endpoints";
import { jar } from "./setup";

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

describe("entry", () => {
  it("tailnet mode opens straight into the overview, no login", async () => {
    wrap(<App />);
    expect(await screen.findByRole("heading", { name: /perlu perhatian/i })).toBeInTheDocument();
    expect(screen.queryByLabelText("token dashboard")).toBeNull();
    expect(await screen.findByText(/auth tailnet 100\.64\.0\.7/)).toBeInTheDocument();
  });

  it("403 shows the device-not-allowed screen with retry", async () => {
    jar.scenario = "forbidden";
    const user = userEvent.setup();
    wrap(<App />);
    expect(await screen.findByRole("heading", { name: /AKSES DITOLAK/ })).toBeInTheDocument();
    expect(screen.queryByLabelText("token dashboard")).toBeNull();
    jar.scenario = "normal";
    await user.keyboard("r");
    expect(await screen.findByRole("heading", { name: /perlu perhatian/i })).toBeInTheDocument();
  });
});

describe("login (token mode)", () => {
  beforeEach(() => {
    jar.auth = "token";
  });

  it("shows the login screen on 401 and enters after a valid token", async () => {
    const user = userEvent.setup();
    wrap(<App />);
    const input = await screen.findByLabelText("token dashboard");
    expect(input).toHaveAttribute("type", "password");
    await user.type(input, "demo-token-not-a-secret{Enter}");
    expect(await screen.findByRole("heading", { name: /perlu perhatian/i })).toBeInTheDocument();
    expect(window.localStorage.getItem("taos.ui.prefs") ?? "").not.toContain("demo-token");
  });

  it("explains a wrong token and the lockout", async () => {
    const user = userEvent.setup();
    wrap(<Login onSuccess={() => undefined} />);
    const input = screen.getByLabelText("token dashboard");
    await user.type(input, "wrong-token{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent(/Token ditolak/);
    for (let i = 0; i < 9; i += 1) await api.login("still-wrong").catch(() => undefined);
    await user.clear(input);
    await user.type(input, "again{Enter}");
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/dikunci.*5 menit/));
  });

  it("validates an empty token before sending", async () => {
    const user = userEvent.setup();
    wrap(<Login onSuccess={() => undefined} />);
    await user.click(screen.getByRole("button", { name: "Masuk" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Token belum diisi");
  });
});

describe("decisions view", () => {
  async function renderPane() {
    return wrap(
      <ProfileContext.Provider value={{ current: "demo", all: ["demo"], pollS: 15, select: () => undefined }}>
        <DecisionsPane profile="demo" />
      </ProfileContext.Provider>,
    );
  }

  it("expands a rejected intent to every check with the failing reason", async () => {
    const user = userEvent.setup();
    await renderPane();
    const rows = await screen.findAllByRole("button", { expanded: false });
    const rejected = rows.find((r) => r.textContent?.includes("TOLAK"));
    expect(rejected).toBeDefined();
    await user.click(rejected as HTMLElement);
    expect(rejected).toHaveAttribute("aria-expanded", "true");
    const list = screen.getByRole("list", { name: "Pemeriksaan" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(19);
    expect(screen.getByText(/Kenapa ditolak/)).toBeInTheDocument();
  });

  it("keyboard: j moves, Enter toggles", async () => {
    const user = userEvent.setup();
    await renderPane();
    const first = (await screen.findAllByRole("button", { expanded: false }))[0] as HTMLElement;
    first.focus();
    await user.keyboard("j");
    const second = document.activeElement as HTMLElement;
    expect(second).not.toBe(first);
    await user.keyboard("{Enter}");
    expect(second).toHaveAttribute("aria-expanded", "true");
  });

  it("filters to rejected and paginates with the cursor", async () => {
    const user = userEvent.setup();
    await renderPane();
    await user.click(await screen.findByRole("radio", { name: /tolak/ }));
    await waitFor(() => expect(screen.getAllByText("TOLAK").length).toBeGreaterThan(5));
    expect(screen.queryByText("LOLOS")).toBeNull();
    await user.click(screen.getByRole("radio", { name: /semua/ }));
    const more = await screen.findByRole("button", { name: /Muat lagi/ });
    const before = screen.getAllByRole("button", { expanded: false }).length;
    await user.click(more);
    await waitFor(() => expect(screen.getAllByRole("button", { expanded: false }).length).toBeGreaterThan(before));
  });

  it("shows a designed empty state", async () => {
    jar.scenario = "empty";
    await renderPane();
    expect(await screen.findByText(/Belum ada order intent/)).toBeInTheDocument();
  });

  it("shows an error state with retry", async () => {
    jar.scenario = "error";
    await renderPane();
    expect(await screen.findByRole("alert")).toHaveTextContent(/journal is locked/);
    expect(screen.getByRole("button", { name: /Coba lagi/ })).toBeInTheDocument();
  });
});
