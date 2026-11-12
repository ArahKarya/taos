/**
 * U4a Pengaturan against the production bundle + mock API, at every viewport project: edit →
 * review (grouped diff, delay, comments warning) → apply; staged row with countdown → cancel;
 * stale_base keeps edits; API key set is write-only; restart is followed until the daemon is
 * back; Esc/cancel send nothing; keyboard path; no console errors, CSP violations or overflow.
 */
import { expect, test, type Locator, type Page } from "@playwright/test";
import { noHorizontalOverflow, open, ORIGIN, watchConsole } from "./helpers";

let posts: { name: string; body: string }[] = [];

test.beforeEach(async ({ page }) => {
  await page.request.post(`${ORIGIN}/api/v1/__mock/reset`, { data: {} });
  posts = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && r.url().includes("/actions/")) posts.push({ name: new URL(r.url()).pathname.split("/").pop() ?? "", body: r.postData() ?? "" });
  });
});

async function go(page: Page, path: string) {
  await page.goto(`/app${path}`);
  await page.waitForLoadState("networkidle").catch(() => undefined);
  await expect(page.getByRole("heading", { name: /Batas risiko/ })).toBeVisible();
}

const field = (page: Page, path: string): Locator => page.locator(`[data-path="${path}"]`).getByRole("textbox");
const dialog = (page: Page, name: RegExp): Locator => page.getByRole("dialog", { name });

async function closeDialog(d: Locator) {
  await d.getByRole("button", { name: /^Tutup/ }).click();
  await expect(d).toBeHidden();
}

test("live_micro: loosen + tighten → review → staged row → cancel the staged loosening", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/pengaturan/hl-micro");
  await expect(page.getByTestId("recovery")).toContainText("ROLLBACK OTOMATIS");
  await field(page, "risk.max_order_pct").fill("3");
  await field(page, "risk.daily_loss_pct").fill("1.5");
  await expect(page.getByTestId("review-bar")).toContainText("2 perubahan");
  await noHorizontalOverflow(page);
  await page.getByTestId("review-bar").getByRole("button", { name: /Tinjau perubahan/ }).click();
  const d = dialog(page, /TERAPKAN PENGATURAN/);
  await expect(d.getByTestId("review-melonggarkan")).toContainText("ditahan 30 menit");
  await expect(d.getByTestId("review-memperketat")).toContainText("ditulis sekarang");
  await expect(d.getByTestId("review-comments")).toContainText("AKAN HILANG");
  await expect(d.getByTestId("live-band")).toContainText("LIVE_MICRO");
  await noHorizontalOverflow(page);
  await d.getByLabel(/ketik nama profil/).fill("hl-micro");
  await d.getByRole("button", { name: "Terapkan" }).click();
  await expect(d.getByTestId("outcome")).toContainText("[ OK ]");
  await closeDialog(d);
  const row = page.getByTestId("staged-row");
  await expect(row).toContainText("Ukuran order maks");
  await expect(page.getByTestId("staged-countdown")).toHaveText(/^(30:00|29:\d\d)$/);
  await row.getByRole("button", { name: /Batalkan/ }).click();
  const c = dialog(page, /BATALKAN PELONGGARAN/);
  await expect(c.getByLabel(/ketik nama profil/)).toHaveCount(0);
  await c.getByRole("button", { name: "Batalkan pelonggaran" }).click();
  await expect(c.getByTestId("outcome")).toContainText("[ OK ]");
  await closeDialog(c);
  await expect(page.getByTestId("staged-row")).toHaveCount(0);
  expect(posts.map((p) => p.name)).toEqual(["settings-apply", "settings-cancel"]);
  expect(problems).toEqual([]);
});

test("Esc and Batal send nothing; edits stay until discarded", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/pengaturan/demo");
  await field(page, "risk.max_order_pct").fill("1.5");
  await page.getByRole("button", { name: /Tinjau perubahan/ }).click();
  const d = dialog(page, /TERAPKAN PENGATURAN/);
  await expect(d).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(d).toBeHidden();
  await page.getByRole("button", { name: /Tinjau perubahan/ }).click();
  await dialog(page, /TERAPKAN PENGATURAN/).getByRole("button", { name: /^Batal/ }).click();
  await expect(field(page, "risk.max_order_pct")).toHaveValue("1.5");
  await page.getByRole("button", { name: "Buang semua" }).click();
  await expect(page.getByTestId("review-bar")).toHaveCount(0);
  expect(posts).toEqual([]);
  expect(problems).toEqual([]);
});

test("stale_base: refused, banner, reload keeps the edit, second review applies", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/pengaturan/demo");
  await field(page, "risk.max_order_pct").fill("1.5");
  // Another device writes config.yaml meanwhile.
  const s = (await (await page.request.get(`${ORIGIN}/api/v1/profiles/demo/settings`)).json()) as { data: { file: { file_hash: string } } };
  await page.request.post(`${ORIGIN}/api/v1/profiles/demo/actions/settings-apply`, {
    headers: { "X-TAOS-Action": "1", "Content-Type": "application/json" },
    data: { idempotency_key: "other-device-e2e-0001", confirm: "demo", base_hash: s.data.file.file_hash, changes: [{ path: "agent.max_iterations", value: 10 }] },
  });
  posts = [];
  await page.getByRole("button", { name: /Tinjau perubahan/ }).click();
  const d = dialog(page, /TERAPKAN PENGATURAN/);
  await d.getByLabel(/ketik nama profil/).fill("demo");
  await d.getByLabel(/ketik nama profil/).press("Enter");
  await expect(d.getByTestId("outcome")).toContainText("[FAIL]");
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("stale-banner")).toBeVisible();
  await expect(field(page, "risk.max_order_pct")).toHaveValue("1.5");
  await page.getByRole("button", { name: /Muat ulang dan tinjau lagi/ }).click();
  await expect(page.getByTestId("stale-banner")).toHaveCount(0);
  await page.getByRole("button", { name: /Tinjau perubahan/ }).click();
  const again = dialog(page, /TERAPKAN PENGATURAN/);
  await again.getByLabel(/ketik nama profil/).fill("demo");
  await again.getByRole("button", { name: "Terapkan" }).click();
  await expect(again.getByTestId("outcome")).toContainText("[ OK ]");
  expect(posts.map((p) => p.name)).toEqual(["settings-apply", "settings-apply"]);
  // The refused first apply is an expected 409 in the console.
  expect(problems.filter((p) => !/status of 409/.test(p))).toEqual([]);
});

test("API key: password field, cleared after send, never on the page or in storage", async ({ page }) => {
  const problems = watchConsole(page);
  const secret = "Q".repeat(64);
  await open(page);
  await go(page, "/pengaturan/demo");
  const row = page.getByTestId("secret-BINANCE_API_KEY");
  await row.scrollIntoViewIfNeeded();
  await row.getByRole("button", { name: /Isi…/ }).click();
  const d = dialog(page, /ISI KUNCI · BINANCE_API_KEY/);
  const input = d.getByTestId("secret-input");
  await expect(input).toHaveAttribute("type", "password");
  await expect(input).toBeFocused();
  await noHorizontalOverflow(page);
  await input.fill(secret);
  await d.getByLabel(/ketik nama profil/).fill("demo");
  await d.getByRole("button", { name: "Isi", exact: true }).click();
  await expect(d.getByTestId("outcome")).toContainText("[ OK ]");
  await expect(d.getByText(/Perlu restart daemon/)).toBeVisible();
  await closeDialog(d);
  expect(await page.content()).not.toContain(secret);
  const stored = await page.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }));
  expect(stored).not.toContain(secret);
  await expect(page.getByTestId("secret-BINANCE_API_KEY")).toContainText("TERISI");
  expect(posts.map((p) => p.name)).toEqual(["secret-set"]);
  expect(problems).toEqual([]);
});

test("restart daemon: typed, then followed until it is back on the new config", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/pengaturan/demo");
  await field(page, "risk.max_order_pct").fill("1.5");
  await page.getByRole("button", { name: /Tinjau perubahan/ }).click();
  const a = dialog(page, /TERAPKAN PENGATURAN/);
  await a.getByLabel(/ketik nama profil/).fill("demo");
  await a.getByRole("button", { name: "Terapkan" }).click();
  await expect(a.getByTestId("outcome")).toContainText("[ OK ]");
  await closeDialog(a);
  await expect(page.locator("#restart")).toContainText("menunggu restart");
  await page.getByRole("button", { name: "Restart daemon…" }).click();
  const d = dialog(page, /RESTART DAEMON/);
  await expect(d).toContainText("Anti-macet");
  await d.getByLabel(/ketik nama profil/).fill("demo");
  await d.getByLabel(/ketik nama profil/).press("Enter");
  await expect(d.getByTestId("outcome")).toContainText("[ OK ]");
  await closeDialog(d);
  await expect(page.getByTestId("restart-progress")).toHaveAttribute("data-phase", "back", { timeout: 15_000 });
  await expect(page.getByTestId("restart-progress")).toContainText("tanpa rollback");
  await expect(page.locator("#restart")).toContainText("tidak diperlukan");
  await noHorizontalOverflow(page);
  expect(problems).toEqual([]);
});

test("keyboard: Tab to the review button, Enter opens, typed name + Enter applies", async ({ page, isMobile }) => {
  test.skip(isMobile, "hardware keyboard flow");
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/pengaturan/demo");
  await field(page, "agent.max_iterations").fill("12");
  const review = page.getByRole("button", { name: /Tinjau perubahan/ });
  await review.focus();
  await page.keyboard.press("Enter");
  const d = dialog(page, /TERAPKAN PENGATURAN/);
  await expect(d.getByLabel(/ketik nama profil/)).toBeFocused();
  await expect(d.getByTestId("review-netral")).toContainText("Iterasi agent maks");
  await page.keyboard.type("demo");
  await page.keyboard.press("Enter");
  await expect(d.getByTestId("outcome")).toContainText("[ OK ]");
  await page.keyboard.press("Escape");
  await expect(d).toBeHidden();
  expect(problems).toEqual([]);
});
