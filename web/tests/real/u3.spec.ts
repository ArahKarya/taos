/**
 * U3 against the REAL dashboard + daemon (see playwright.real.config.ts and web/README.md).
 *
 * A local macOS dev box cannot run the dashboard as a separate unix user, so the server answers
 * `can_act: false, act_reason: "not_privilege_separated"` (fail closed, by design; there is no
 * override). These tests therefore cover the REAL refusal paths end to end (UI disabled states
 * with the translated reason, server-side refusals of every check order, refusal audit rows) and
 * the U3 reads; the success paths are covered against the mock (tests/e2e/u3.spec.ts).
 * Identity comes from a fake tailscaled `whois` socket (`dashboard.tailscale_socket`).
 * Env: TAOS_REAL_U3_REASON (expected act_reason, default not_privilege_separated).
 */
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const AUTH = process.env.TAOS_REAL_AUTH ?? "tailnet";
const REASON = process.env.TAOS_REAL_U3_REASON ?? "not_privilege_separated";
const BASE = process.env.TAOS_REAL_URL ?? "http://127.0.0.1:18787";
const SHOTS = "screenshots/real";
const REASON_TEXT: Record<string, RegExp> = {
  not_privilege_separated: /belum dipisah haknya dari daemon/,
  identity_unavailable: /identitas Tailscale perangkat ini tidak terbaca/,
  not_operator: /tidak terdaftar sebagai operator/,
  local_peer: /mesin dashboard itu sendiri \(loopback\)/,
};

function watch(page: Page): string[] {
  const problems: string[] = [];
  page.on("console", (m) => {
    if (m.type() === "error") problems.push(`console: ${m.text()}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  page.on("response", (r) => {
    if (r.status() >= 400 && !r.url().includes("/api/v1/stream")) problems.push(`http ${r.status()} ${r.url()}`);
  });
  return problems;
}

async function shoot(page: Page, name: string) {
  await page.waitForTimeout(800);
  const w = page.viewportSize()?.width ?? 0;
  const vp = w <= 400 ? "mobile-375" : w <= 800 ? "tablet-768" : w >= 1900 ? "wide-1920" : "desktop-1440";
  await page.screenshot({ path: `${SHOTS}/${name}-${vp}.png`, fullPage: true, animations: "disabled", caret: "hide" });
}

async function amber(page: Page) {
  await page.addInitScript(() => localStorage.setItem("taos.ui.prefs", JSON.stringify({ scheme: "amber" })));
}

let n = 0;
function action(req: APIRequestContext, name: string, body: Record<string, unknown>, headers: Record<string, string>) {
  n += 1;
  return req.post(`/api/v1/profiles/demo/actions/${name}`, {
    data: { idempotency_key: `real-u3-${Date.now()}-${n}`.slice(0, 64), ...body },
    headers: { "Content-Type": "application/json", ...headers },
  });
}
const SAME = { Origin: BASE, "X-TAOS-Action": "1" };

test.describe("U3 on the real server", () => {
  test.skip(AUTH !== "tailnet", "U3 actions exist only in tailnet mode");

  test("session states identity and why acting is off; actions info agrees", async ({ request }) => {
    const s = (await (await request.get("/api/v1/session")).json()) as { data: Record<string, unknown> };
    expect(s.data).toMatchObject({ can_act: false, act_reason: REASON });
    // A loopback peer (any request from the Mac itself) is refused before whois is asked.
    if (REASON === "local_peer") expect(s.data.identity).toBeNull();
    else expect(s.data.identity).toMatchObject({ source: "tailscale_whois" });
    const a = (await (await request.get("/api/v1/profiles/demo/actions")).json()) as { data: { available: boolean; reason: string; actions: { name: string }[]; daemon: { ui_socket: boolean } } };
    expect(a.data.available).toBe(false);
    expect(a.data.reason).toBe(REASON);
    expect(a.data.actions.map((x) => x.name)).toEqual(expect.arrayContaining(["kill", "panic", "resume", "chat"]));
  });

  test("server refuses in the contract's order and audits refusals", async ({ request }) => {
    const code = async (r: Promise<{ status(): number; json(): Promise<unknown> }>) => {
      const res = await r;
      return [res.status(), ((await res.json()) as { error?: { code: string } }).error?.code] as const;
    };
    expect(await code(action(request, "kill", { confirm: "demo" }, { "X-TAOS-Action": "1" }))).toEqual([403, "forbidden"]);
    expect(await code(action(request, "kill", { confirm: "demo" }, { ...SAME, "Sec-Fetch-Site": "cross-site" }))).toEqual([403, "forbidden"]);
    expect(await code(action(request, "kill", { confirm: "demo" }, { Origin: BASE }))).toEqual([403, "missing_action_header"]);
    expect(await code(action(request, "nope", {}, SAME))).toEqual([404, "not_found"]);
    expect(await code(action(request, "kill", { confirm: "demo" }, SAME))).toEqual([403, REASON]);
    const res = await request.post("/api/v1/profiles/demo/actions/kill", { data: "x", headers: { ...SAME, "Content-Type": "text/plain" } });
    expect(res.status()).toBe(415);
    const audit = (await (await request.get("/api/v1/profiles/demo/audit?kind=web_action")).json()) as { data: { summary_code: string; fields: { result_code: string } }[] };
    expect(audit.data.some((e) => e.summary_code === "web_action_refused" && e.fields.result_code === REASON)).toBe(true);
  });

  test("U3 reads answer with the contract shapes", async ({ request }) => {
    // Web chat history is per login: without an identity (local_peer) it is refused, not empty.
    for (const path of ["backtests", "agent/memory/proposals", ...(REASON === "local_peer" ? [] : ["chat/turns"])]) {
      const r = await request.get(`/api/v1/profiles/demo/${path}`);
      expect(r.status(), path).toBe(200);
      expect(Array.isArray(((await r.json()) as { data: unknown }).data), path).toBe(true);
    }
  });

  test("chat history without an identity is refused", async ({ request }) => {
    test.skip(REASON !== "local_peer", "only for a loopback peer");
    expect((await request.get("/api/v1/profiles/demo/chat/turns")).status()).toBe(403);
  });

  test("UI: every action visible but disabled with the translated reason; kill dialog refuses to send", async ({ page }) => {
    const problems = watch(page);
    await amber(page);
    await page.goto("/app/risiko/demo");
    const row = page.getByTestId("kill-row-global");
    await expect(row.getByRole("button").first()).toBeVisible();
    // Whatever the kill state, every action button there is shown and disabled.
    for (const b of await row.getByRole("button").all()) await expect(b).toBeDisabled();
    await expect(page.getByText(REASON_TEXT[REASON] ?? new RegExp(REASON)).first()).toBeVisible();
    await expect(page.locator("#fees")).toContainText("taos dex waive-fee");
    await shoot(page, "40-u3-risk-cannot-act");

    // The status bar KILL is still one tap away (when the kill is off); the dialog says why it cannot send.
    const killOff = /off/i.test((await page.getByTestId("kill-seg").getAttribute("aria-label")) ?? "");
    test.info().annotations.push({ type: "kill", description: killOff ? "kill off: dialog path checked" : "kill already on: status bar links to Risiko" });
    if (killOff) {
      await page.getByTestId("kill-seg").click();
      const d = page.getByRole("dialog", { name: /KILL SWITCH · SEMUA VENUE/ });
      await expect(d).toBeVisible();
      await d.getByLabel(/ketik nama profil/).fill("demo");
      await expect(d.getByRole("button", { name: "Aktifkan kill" })).toBeDisabled();
      await expect(d.getByText(REASON_TEXT[REASON] ?? new RegExp(REASON)).first()).toBeVisible();
      await shoot(page, "41-u3-kill-dialog-cannot-act");
      await page.keyboard.press("Escape");
      await expect(d).toBeHidden();
    }

    await page.goto("/app/agent/demo");
    await expect(page.getByText(/Chat web = chat operator/)).toBeVisible();
    await expect(page.getByRole("textbox", { name: "tulis pesan ke agent" })).toBeDisabled();
    await shoot(page, "42-u3-agent-cannot-act");

    await page.goto("/app/riset/demo");
    await expect(page.getByRole("heading", { name: "Papan pipeline" })).toBeVisible();
    // Disabled button when a pipeline is scheduled; otherwise the "none scheduled" line.
    const run = page.getByRole("button", { name: "Jalankan pipeline…" });
    if (await run.count()) await expect(run).toBeDisabled();
    else await expect(page.getByText(/Tidak ada pipeline terjadwal|board not created|belum/).first()).toBeVisible();

    await page.goto("/app/audit/demo");
    // A loopback peer has no whois login, so the refusal row names no operator.
    await expect(page.getByText(REASON === "local_peer" ? /Aksi web kill oleh .* ditolak/ : /Aksi web kill oleh operator@example\.com ditolak/).first()).toBeVisible();
    await shoot(page, "43-u3-audit-refusals");
    expect(problems).toEqual([]);
  });

  test("UI: strategy detail shows persisted backtests (no 'tidak disimpan') and the run form disabled", async ({ page }) => {
    const problems = watch(page);
    await amber(page);
    await page.goto("/app/strategi/demo");
    await page.getByRole("link").filter({ hasText: /ema-trend/ }).first().click();
    await expect(page.getByRole("heading", { name: "Backtest" })).toBeVisible();
    await expect(page.getByText(/tidak disimpan/)).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Mulai backtest…" })).toBeDisabled();
    await shoot(page, "44-u3-strategy-backtest");
    expect(problems).toEqual([]);
  });
});
