/**
 * SPA against the REAL Python dashboard (see playwright.real.config.ts). No mocks: every request
 * goes to `taos dashboard`. Also takes the screenshots in web/screenshots/real/.
 */
import { expect, test, type Page } from "@playwright/test";

const DAEMON = process.env.TAOS_REAL_DAEMON ?? "up";
const AUTH = process.env.TAOS_REAL_AUTH ?? "tailnet";
const TOKEN = process.env.TAOS_REAL_TOKEN ?? "";
/** 1 = the profile was filled by tests/integration/dashboard/u2_seed.py (synthetic journal rows, not Risk Engine output). */
const SEEDED = process.env.TAOS_REAL_SEEDED === "1";
const SHOTS = "screenshots/real";

interface Watch {
  problems: string[];
}

/** Console errors, CSP violations (DOM event), failed requests and HTTP >= 400 responses. */
async function watch(page: Page, extra: RegExp[] = []): Promise<Watch> {
  const allow = [...extra];
  const w: Watch = { problems: [] };
  await page.addInitScript(() => {
    document.addEventListener("securitypolicyviolation", (e) => {
      console.error(`CSP violation: ${e.violatedDirective} ${e.blockedURI}`);
    });
  });
  const allowed = (text: string) => allow.some((re) => re.test(text));
  page.on("console", (m) => {
    if (m.type() === "error" && !allowed(m.text())) w.problems.push(`console: ${m.text()}`);
  });
  page.on("pageerror", (e) => w.problems.push(`pageerror: ${e.message}`));
  page.on("requestfailed", (r) => {
    // Requests cancelled by our own navigation (and EventSource closing) are not failures.
    if (r.url().includes("/api/v1/stream") || r.failure()?.errorText === "net::ERR_ABORTED") return;
    w.problems.push(`requestfailed: ${r.url()} ${r.failure()?.errorText ?? ""}`);
  });
  page.on("response", (r) => {
    if (r.status() >= 400 && !allowed(`${r.status()} ${r.url()}`)) w.problems.push(`http ${r.status()} ${r.url()}`);
  });
  return w;
}

async function shoot(page: Page, name: string, full = true) {
  await page.waitForTimeout(800);
  const w = page.viewportSize()?.width ?? 0;
  const vp = w <= 400 ? "mobile-375" : w <= 800 ? "tablet-768" : w >= 1900 ? "wide-1920" : "desktop-1440";
  await page.screenshot({ path: `${SHOTS}/${name}-${vp}.png`, fullPage: full, animations: "disabled", caret: "hide" });
}

async function setAmber(page: Page) {
  await page.goto("/app/");
  await page.evaluate(() => localStorage.setItem("taos.ui.prefs", JSON.stringify({ scheme: "amber" })));
}

test.describe("tailnet mode", () => {
  test.skip(AUTH !== "tailnet", "tailnet server only");

  test("/ redirects to /app/ and the overview opens without login", async ({ page }) => {
    const w = await watch(page);
    const res = await page.request.get("/", { maxRedirects: 0 });
    expect(res.status()).toBe(302);
    expect(res.headers().location).toMatch(/\/app\/$/);
    await setAmber(page);
    await page.goto("/");
    await expect(page).toHaveURL(/\/app\/$/);
    await expect(page.getByRole("heading", { name: /perlu perhatian/i })).toBeVisible();
    await expect(page.getByLabel("token dashboard")).toHaveCount(0);
    await expect(page.locator("header.statusline")).toContainText("demo");
    await shoot(page, `01-overview-daemon-${DAEMON}`);
    expect(w.problems).toEqual([]);
  });

  test("trading: positions, orders, decisions with all checks, trades filter, chart", async ({ page }) => {
    const w = await watch(page, DAEMON === "down" ? [/503 .*\/candles/, /status of 503/] : []);
    await setAmber(page);
    await page.goto("/app/trading/demo");
    await page.reload(); // hard reload on a client route: server must serve index.html
    await expect(page.getByRole("heading", { name: "Posisi terbuka" })).toBeVisible();
    await expect(page.locator("#positions tbody tr").first()).toBeVisible();
    await expect(page.locator("#orders tbody tr").first()).toBeVisible();

    // A decision produced by the real Risk Engine: every check row in engine order.
    const decisions = page.locator("#decisions");
    await decisions.getByRole("radio", { name: /tolak/ }).click();
    const row = decisions.locator('button[aria-controls^="dec-"]').first();
    await row.click();
    await expect(row).toHaveAttribute("aria-expanded", "true");
    const checks = decisions.getByRole("list", { name: "Pemeriksaan" }).first().getByRole("listitem");
    expect(await checks.count()).toBeGreaterThanOrEqual(SEEDED ? 1 : 19);

    // Server-side trade filter: the request carries symbol=.
    const req = page.waitForRequest((r) => r.url().includes("/trades") && r.url().includes("symbol=BTC%2FUSDT"));
    await page.locator("#trades select").first().selectOption("BTC/USDT");
    await req;
    await expect(page.locator("#trades tbody tr").first()).toBeVisible();

    const chart = page.locator("#chart");
    if (DAEMON === "down") {
      await expect(chart.getByText(/Grafik butuh daemon/)).toBeVisible();
    } else {
      await expect(chart.locator("canvas").first().or(chart.getByText(/belum menyimpan candle/))).toBeVisible();
    }
    await shoot(page, `02-trading-daemon-${DAEMON}`);
    await decisions.scrollIntoViewIfNeeded();
    await shoot(page, `03-decision-expanded-daemon-${DAEMON}`, false);
    expect(w.problems).toEqual([]);
  });

  test("risiko and sistem", async ({ page }) => {
    const w = await watch(page);
    await setAmber(page);
    await page.goto("/app/risiko/demo");
    await expect(page.getByRole("heading", { name: "Batas risiko" })).toBeVisible();
    await expect(page.locator("#kill-history tbody tr").first()).toBeVisible();
    await shoot(page, `04-risk-daemon-${DAEMON}`);
    await page.goto("/app/sistem/demo");
    await expect(page.getByRole("heading", { name: "Job penjadwal" })).toBeVisible();
    await expect(page.locator("#server")).toContainText("tailnet");
    await expect(page.getByRole("link", { name: "/legacy" })).toHaveAttribute("href", "/legacy");
    await shoot(page, `05-system-daemon-${DAEMON}`);
    expect(w.problems).toEqual([]);
  });

  test("SSE stream goes live and pushes overview events", async ({ page }) => {
    const w = await watch(page);
    const stream = page.waitForResponse((r) => r.url().endsWith("/api/v1/stream"));
    await page.goto("/app/");
    const res = await stream;
    expect(res.status()).toBe(200);
    expect(res.headers()["content-type"]).toContain("text/event-stream");
    await expect(page.locator("header.statusline")).toContainText("LIVE", { timeout: 20_000 });
    expect(w.problems).toEqual([]);
  });

  test("quick reloads and a second tab stay LIVE (no empty responses, no POLL)", async ({ page, context }) => {
    // Daemon down: the trading chart's candles answer 503 by design (contract U1 §3.16).
    const w = await watch(page, DAEMON === "down" ? [/503 .*\/candles/, /status of 503/] : []);
    await page.goto("/app/trading/demo");
    for (let i = 0; i < 3; i += 1) await page.reload();
    await expect(page.locator("header.statusline")).toContainText("LIVE", { timeout: 15_000 });
    const second = await context.newPage();
    const w2 = await watch(second);
    await second.goto("/app/");
    await expect(second.locator("header.statusline")).toContainText("LIVE", { timeout: 15_000 });
    await expect(page.locator("header.statusline")).toContainText("LIVE");
    await expect(page.locator("header.statusline")).not.toContainText("POLL");
    expect([...w.problems, ...w2.problems]).toEqual([]);
    await second.close();
  });

  test("polling fallback when the stream is refused", async ({ page }) => {
    // The real server refuses a 3rd stream per client with 503 stream_busy; simulate that
    // response here so the test does not depend on other open tabs.
    await page.route("**/api/v1/stream", (route) =>
      route.fulfill({ status: 503, headers: { "Retry-After": "30" }, contentType: "application/json", body: '{"ok":false,"error":{"code":"stream_busy"}}' }),
    );
    const polled = page.waitForRequest((r) => r.url().includes("/overview"), { timeout: 40_000 });
    await page.goto("/app/");
    await expect(page.getByText(/Stream tidak tersedia/)).toBeVisible();
    await polled;
  });

  test("hashed assets are immutable, index is no-cache, 403.html is valid", async ({ page, request }) => {
    await page.goto("/app/");
    const index = await request.get("/app/trading/demo");
    expect(index.headers()["cache-control"]).toBe("no-cache");
    expect(index.headers()["content-security-policy"]).toContain("style-src 'self'");
    const html = await index.text();
    const asset = /\/app\/assets\/[^"]+\.js/.exec(html)?.[0];
    expect(asset).toBeTruthy();
    const a = await request.get(asset as string);
    expect(a.status()).toBe(200);
    expect(a.headers()["cache-control"]).toContain("immutable");
    expect(html).not.toMatch(/<base|style="/);
  });
});

test.describe("U2 screens (tailnet)", () => {
  test.skip(AUTH !== "tailnet", "tailnet server only");

  async function noOverflow(page: Page) {
    const { scroll, width } = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, width: window.innerWidth }));
    expect(scroll, "page must not scroll sideways").toBeLessThanOrEqual(width);
  }

  test("log: history from GET /logs, then the SSE tail with ?logs=", async ({ page }) => {
    const w = await watch(page);
    await setAmber(page);
    const history = page.waitForResponse((r) => /\/api\/v1\/profiles\/demo\/logs/.test(r.url()));
    const stream = page.waitForResponse((r) => r.url().includes("/api/v1/stream?logs=demo"), { timeout: 15_000 });
    await page.goto("/app/log/demo");
    expect((await history).status()).toBe(200);
    const log = page.getByRole("log", { name: "Log langsung" });
    const na = page.getByText(/taos.log belum ada/);
    await expect(log.or(na)).toBeVisible();
    if (await log.isVisible()) {
      const res = await stream;
      expect(res.status()).toBe(200);
      await expect(page.locator("#log").getByText("[LIVE]")).toBeVisible({ timeout: 15_000 });
      await page.getByRole("button", { name: /Jeda/ }).click();
      await expect(page.locator("#log").getByText("[JEDA]")).toBeVisible();
    }
    await noOverflow(page);
    await shoot(page, `07-log-daemon-${DAEMON}`, false);
    expect(w.problems).toEqual([]);
  });

  test("audit, strategi (list + detail), riset, agent", async ({ page }) => {
    // events/pipeline/agent answer 503 when state.db does not exist yet: a designed state.
    const w = await watch(page, [/503 .*\/(events|agent\/sessions|pipeline\/runs)/, /status of 503/]);
    await setAmber(page);
    await page.goto("/app/audit/demo");
    await expect(page.getByRole("heading", { name: "Jejak audit" })).toBeVisible();
    await expect(page.locator("#audit button[aria-expanded]").first().or(page.getByText(/Belum ada catatan audit/))).toBeVisible();
    const row = page.locator("#audit button[aria-expanded]").first();
    if (await row.isVisible()) await row.click();
    await noOverflow(page);
    await shoot(page, `08-audit-daemon-${DAEMON}`);

    await page.goto("/app/strategi/demo");
    await expect(page.getByRole("heading", { name: "Daftar strategi" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Gagal dimuat" })).toBeVisible();
    await shoot(page, `09-strategies-daemon-${DAEMON}`);
    const first = page.locator("#strategies tbody tr").first();
    if (await first.isVisible()) {
      await first.click();
      await expect(page.getByRole("heading", { name: "Playbook" })).toBeVisible();
      await expect(page.locator("#playbook script, #playbook a")).toHaveCount(0);
      // U3: backtests are persisted jobs now; the old "not stored" note is gone.
      await expect(page.getByText(/Hasil backtest tidak disimpan/)).toHaveCount(0);
      await expect(page.getByRole("heading", { name: "Backtest" })).toBeVisible();
      await noOverflow(page);
      await shoot(page, `10-strategy-detail-daemon-${DAEMON}`);
    }

    await page.goto("/app/riset/demo");
    await expect(page.getByRole("heading", { name: "Papan pipeline" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Kanal riset" })).toBeVisible();
    await noOverflow(page);
    await shoot(page, `11-research-daemon-${DAEMON}`);

    await page.goto("/app/agent/demo");
    await expect(page.getByRole("heading", { name: "Sesi agent" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Memori", exact: true })).toBeVisible();
    await noOverflow(page);
    await shoot(page, `12-agent-daemon-${DAEMON}`);
    expect(w.problems).toEqual([]);
  });
});

test.describe("token mode", () => {
  test.skip(AUTH !== "token", "token server only");

  test("login against the real POST /api/v1/login", async ({ page }) => {
    const w = await watch(page, [/401/, /status of 401/]);
    await setAmber(page);
    await page.goto("/app/");
    const input = page.getByLabel("token dashboard");
    await expect(input).toBeVisible();
    await input.fill("definitely-not-the-token");
    await input.press("Enter");
    await expect(page.getByRole("alert")).toContainText("Token ditolak");
    await shoot(page, "06-login-token-mode", false);
    await input.fill(TOKEN);
    await input.press("Enter");
    await expect(page.getByRole("heading", { name: /perlu perhatian/i })).toBeVisible();
    await expect(page.locator("header.statusline")).toContainText("LIVE", { timeout: 20_000 });
    // Logout through the palette: POST /api/v1/logout with a JSON body, then back to login.
    const logout = page.waitForResponse((r) => r.url().endsWith("/api/v1/logout"));
    await page.keyboard.press("Control+k");
    await page.getByRole("dialog", { name: "Palet perintah" }).getByRole("combobox").fill("keluar");
    await page.getByRole("dialog", { name: "Palet perintah" }).getByRole("combobox").press("Enter");
    expect((await logout).status()).toBe(200);
    await expect(page.getByLabel("token dashboard")).toBeVisible();
    expect(w.problems).toEqual([]);
  });
});
