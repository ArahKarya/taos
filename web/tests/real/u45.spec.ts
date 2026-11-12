/**
 * U4 (settings, keys, restart, strategy editor) and U5 (promotion) against the REAL dashboard.
 * Same constraint as tests/real/u3.spec.ts: a macOS dev box cannot privilege-separate the
 * dashboard, so `can_act` is false (fail closed). These cover the real reads (contract shapes,
 * no secret values ever), the real refusals of every new action, POST strategies/validate (which
 * needs no `can_act`), and the UI's disabled-with-reason states. Successful writes are covered
 * against the mock (tests/e2e/u45-*.spec.ts) and by the Linux rehearsal.
 */
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const AUTH = process.env.TAOS_REAL_AUTH ?? "tailnet";
const REASON = process.env.TAOS_REAL_U3_REASON ?? "not_privilege_separated";
const BASE = process.env.TAOS_REAL_URL ?? "http://127.0.0.1:18787";
const SHOTS = "screenshots/real";
const SAME = { Origin: BASE, "X-TAOS-Action": "1" };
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

let n = 0;
function action(req: APIRequestContext, name: string, body: Record<string, unknown>) {
  n += 1;
  return req.post(`/api/v1/profiles/demo/actions/${name}`, { data: { idempotency_key: `real-u45-${Date.now()}-${n}`.slice(0, 64), ...body }, headers: { "Content-Type": "application/json", ...SAME } });
}

async function json<T>(r: Promise<{ status(): number; json(): Promise<unknown> }>): Promise<{ status: number; body: T }> {
  const res = await r;
  return { status: res.status(), body: (await res.json()) as T };
}

test.describe("U4/U5 on the real server", () => {
  test.skip(AUTH !== "tailnet", "U4/U5 actions exist only in tailnet mode");

  test("settings and secrets: the structured model, names only, never a value", async ({ request }) => {
    const s = await json<{ data: { file: { file_hash: string; comments_preserved: boolean }; sections: { fields: { path: string; kind: string; value: unknown }[] }[]; loosen_delay_s: number; cli_only: string[] } }>(request.get("/api/v1/profiles/demo/settings"));
    expect(s.status).toBe(200);
    expect(s.body.data.file.file_hash).toMatch(/^[0-9a-f]{64}$/);
    expect(s.body.data.file.comments_preserved).toBe(false);
    expect(s.body.data.loosen_delay_s).toBe(1800);
    const fields = s.body.data.sections.flatMap((x) => x.fields);
    expect(fields.map((f) => f.path)).toEqual(expect.arrayContaining(["risk.max_order_pct", "risk.daily_loss_pct"]));
    for (const f of fields.filter((x) => x.kind === "decimal")) expect(typeof f.value, f.path).toBe("string");
    expect(s.body.data.cli_only).toEqual(expect.arrayContaining(["mode", "dashboard"]));
    const sec = await json<{ data: { items: Record<string, unknown>[] } }>(request.get("/api/v1/profiles/demo/secrets"));
    expect(sec.status).toBe(200);
    for (const item of sec.body.data.items) expect(Object.keys(item).sort()).toEqual(["changed_at", "features", "format", "name", "required", "set"]);
  });

  test("strategy editor reads and validate (no can_act needed)", async ({ request }) => {
    const list = await json<{ data: { name: string }[] }>(request.get("/api/v1/profiles/demo/strategies"));
    const name = list.body.data[0]?.name;
    test.skip(!name, "profile has no strategy");
    const src = await json<{ data: { sha256: string; content: string | null; edit_mode: string } }>(request.get(`/api/v1/profiles/demo/strategies/${name}/source`));
    expect(src.status).toBe(200);
    expect(src.body.data.sha256).toMatch(/^[0-9a-f]{64}$/);
    expect(["file", "staged", "refused"]).toContain(src.body.data.edit_mode);
    const v = await request.get(`/api/v1/profiles/demo/strategies/${name}/versions`);
    expect([200, 503]).toContain(v.status());
    expect((await request.get("/api/v1/profiles/demo/strategy-templates")).status()).toBe(200);
    const ok = await json<{ data: { valid: boolean; sha256: string; errors: unknown[] } }>(
      request.post("/api/v1/profiles/demo/strategies/validate", { data: { content: src.body.data.content ?? "", name }, headers: { "Content-Type": "application/json", ...SAME } }),
    );
    expect(ok.status).toBe(200);
    expect(ok.body.data.sha256).toBe(src.body.data.sha256);
    const broken = await json<{ data: { valid: boolean; errors: { code: string; line: number | null }[] } }>(
      request.post("/api/v1/profiles/demo/strategies/validate", { data: { content: "no frontmatter here\n", name }, headers: { "Content-Type": "application/json", ...SAME } }),
    );
    expect(broken.body.data.valid).toBe(false);
    expect(broken.body.data.errors.length).toBeGreaterThan(0);
    const noHeader = await request.post("/api/v1/profiles/demo/strategies/validate", { data: { content: "x" }, headers: { "Content-Type": "application/json", Origin: BASE } });
    expect(noHeader.status()).toBe(403);
  });

  test("promotion and history read; every new action is refused with the act reason", async ({ request }) => {
    const p = await json<{ data: { evaluated: boolean; current_mode: string | null; checklist: unknown[] } }>(request.get("/api/v1/profiles/demo/promotion"));
    expect(p.status).toBe(200);
    expect(typeof p.body.data.evaluated).toBe("boolean");
    expect([200, 503]).toContain((await request.get("/api/v1/profiles/demo/promotion/history")).status());
    const bodies: Record<string, Record<string, unknown>> = {
      "settings-apply": { confirm: "demo", base_hash: "0".repeat(64), changes: [{ path: "risk.max_order_pct", value: "1" }] },
      "settings-cancel": { staged_id: "st-0123456789abcdef" },
      "secret-set": { confirm: "demo", name: "BRAVE_API_KEY", value: "x".repeat(24) },
      "secret-unset": { confirm: "demo", name: "BRAVE_API_KEY" },
      "daemon-restart": { confirm: "demo" },
      "strategy-archive": { confirm: "demo", strategy: "ema-trend-4h" },
      promote: { confirm: "demo", target: "shadow", confirm_mode: "shadow" },
      demote: { confirm: "demo", target: "shadow" },
    };
    for (const [name, body] of Object.entries(bodies)) {
      const r = await json<{ error: { code: string; message: string } }>(action(request, name, body));
      expect([r.status, r.body.error.code], name).toEqual([403, REASON]);
      expect(JSON.stringify(r.body)).not.toContain("x".repeat(24));
    }
  });

  test("UI: Pengaturan, Kunci API, restart, editor and promotion disabled with the reason", async ({ page }) => {
    const problems = watch(page);
    await page.addInitScript(() => localStorage.setItem("taos.ui.prefs", JSON.stringify({ scheme: "amber" })));
    const why = REASON_TEXT[REASON] ?? new RegExp(REASON);
    await page.goto("/app/pengaturan/demo");
    await expect(page.getByRole("heading", { name: /Batas risiko/ })).toBeVisible();
    await expect(page.getByRole("button", { name: "Restart daemon…" })).toBeDisabled();
    for (const b of await page.locator("#kunci").getByRole("button").all()) await expect(b).toBeDisabled();
    await expect(page.getByText(why).first()).toBeVisible();
    await page.locator('[data-path="risk.max_order_pct"]').getByRole("textbox").fill("1.5");
    await expect(page.getByRole("button", { name: /Tinjau perubahan/ })).toBeDisabled();
    await shoot(page, "50-u4-settings-cannot-act");

    const list = (await (await page.request.get("/api/v1/profiles/demo/strategies")).json()) as { data: { name: string }[] };
    const first = list.data[0]?.name;
    if (first) {
      await page.goto(`/app/strategi/demo/${first}/edit`);
      await expect(page.getByRole("textbox", { name: /SKILL\.md/ })).toBeVisible();
      await shoot(page, "51-u4-editor-cannot-act");
    }

    await page.goto("/app/sistem/demo/promosi");
    await expect(page.locator("main h1")).toBeVisible();
    await shoot(page, "52-u5-promotion-cannot-act");
    expect(problems).toEqual([]);
  });
});
