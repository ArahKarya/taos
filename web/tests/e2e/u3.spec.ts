/**
 * U3 write actions against the production bundle + mock API, at every viewport project: each
 * action goes confirm -> outcome; Esc / cancel paths send nothing; keyboard flow for the kill
 * switch; no console errors, CSP violations or sideways scrolling (also with a dialog open).
 */
import { expect, test, type Locator, type Page } from "@playwright/test";
import { noHorizontalOverflow, open, ORIGIN, watchConsole } from "./helpers";

let posts: string[] = [];

test.beforeEach(async ({ page }) => {
  await page.request.post(`${ORIGIN}/api/v1/__mock/reset`, { data: {} });
  posts = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && r.url().includes("/actions/")) posts.push(new URL(r.url()).pathname);
  });
});

async function go(page: Page, path: string) {
  await page.goto(`/app${path}`);
  await page.waitForLoadState("networkidle").catch(() => undefined);
}

function dialog(page: Page, name: RegExp): Locator {
  return page.getByRole("dialog", { name });
}

async function typeName(d: Locator, profile: string) {
  await d.getByLabel(/ketik nama profil/).fill(profile);
}

async function expectOk(d: Locator, text: RegExp) {
  await expect(d.getByTestId("outcome")).toContainText("[ OK ]");
  await expect(d.getByTestId("outcome")).toContainText(text);
}

async function closeDialog(page: Page, d: Locator) {
  await d.getByRole("button", { name: /^Tutup/ }).click();
  await expect(d).toBeHidden();
}

test("kill: status bar -> confirm -> outcome -> banner, then resume with reason", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/risiko/demo");
  await page.getByTestId("kill-seg").click();
  const d = dialog(page, /KILL SWITCH · SEMUA VENUE/);
  await expect(d).toBeVisible();
  await noHorizontalOverflow(page);
  await expect(d.getByRole("button", { name: "Aktifkan kill" })).toBeDisabled();
  await typeName(d, "demo");
  await d.getByRole("button", { name: "Aktifkan kill" }).click();
  await expectOk(d, /Kill switch aktif/);
  await closeDialog(page, d);
  await expect(page.getByRole("alert").filter({ hasText: /KILL SWITCH KILL AKTIF/ })).toBeVisible();
  await expect(page.getByTestId("outcome-bar")).toContainText("Kill switch aktif");

  await page.getByTestId("kill-row-global").getByRole("button", { name: /Resume/ }).click();
  const r = dialog(page, /RESUME · GLOBAL \+ SEMUA VENUE/);
  await typeName(r, "demo");
  await expect(r.getByRole("button", { name: "Resume trading" })).toBeDisabled();
  await r.getByLabel(/^alasan$/).fill("false alarm, checked");
  await r.getByRole("button", { name: "Resume trading" }).click();
  await expectOk(r, /Kill switch dimatikan/);
  await closeDialog(page, r);
  await expect(page.getByRole("alert").filter({ hasText: /KILL SWITCH/ })).toHaveCount(0);
  expect(posts).toEqual(["/api/v1/profiles/demo/actions/kill", "/api/v1/profiles/demo/actions/resume"]);
  expect(problems).toEqual([]);
});

test("keyboard: Shift+K, type the name, Enter; Esc cancels without sending", async ({ page, isMobile }) => {
  test.skip(isMobile, "hardware keyboard flow");
  const problems = watchConsole(page);
  await open(page);
  await page.keyboard.press("Shift+K");
  const d = dialog(page, /KILL SWITCH/);
  await expect(d.getByLabel(/ketik nama profil/)).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(d).toBeHidden();
  expect(posts).toEqual([]);
  await page.keyboard.press("Shift+K");
  await expect(d.getByLabel(/ketik nama profil/)).toBeFocused();
  await page.keyboard.type("demo");
  await page.keyboard.press("Enter");
  await expectOk(d, /Kill switch aktif/);
  await expect(d.getByRole("button", { name: /^Tutup/ })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(d).toBeHidden();
  expect(posts).toHaveLength(1);
  expect(problems).toEqual([]);
});

test("panic: cancel sends nothing; confirm on a live_micro venue shows the live band", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/risiko/hl-micro");
  const row = page.getByTestId("kill-row-hl");
  await row.getByRole("button", { name: "PANIC" }).click();
  let d = dialog(page, /PANIC · VENUE hl/);
  await expect(d.getByTestId("live-band")).toContainText("LIVE_MICRO");
  await d.getByRole("button", { name: /^Batal/ }).click();
  await expect(d).toBeHidden();
  expect(posts).toEqual([]);
  await row.getByRole("button", { name: "PANIC" }).click();
  d = dialog(page, /PANIC · VENUE hl/);
  await typeName(d, "hl-micro");
  await d.getByRole("button", { name: "Jalankan panic" }).click();
  await expectOk(d, /Panic dijalankan/);
  await expect(d.getByTestId("panic-remaining")).toContainText("BELUM tertutup");
  await closeDialog(page, d);
  await expect(row.getByText("[PANIC]")).toBeVisible();
  expect(problems).toEqual([]);
});

test("resume of a loss-limit kill states the CLI rule and reports loss_limit_trip", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/risiko/hl-micro");
  await expect(page.getByTestId("kill-row-hl")).toContainText(/R15/);
  await page.getByTestId("kill-row-hl").getByRole("button", { name: /Resume/ }).click();
  const d = dialog(page, /RESUME · VENUE hl/);
  await expect(d.getByText(/Kill ini dari batas rugi \(R15\/R16\)/)).toBeVisible();
  await typeName(d, "hl-micro");
  await expect(d.getByRole("button", { name: "Resume trading" })).toBeDisabled();
  await d.getByLabel(/^alasan$/).fill("loss reviewed, limits unchanged");
  await noHorizontalOverflow(page);
  await d.getByRole("button", { name: "Resume trading" }).click();
  await expectOk(d, /Kill switch dimatikan/);
  await expect(d.getByTestId("loss-limit-note")).toBeVisible();
  await closeDialog(page, d);
  await expect(page.getByTestId("kill-row-hl")).toContainText("[OFF ]");
  expect(problems).toEqual([]);
});

test("strategy pause / continue and a backtest from start to result, plus cancel", async ({ page }) => {
  test.setTimeout(60_000);
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/strategi/demo/momentum");
  await page.getByRole("button", { name: "Jeda strategi…" }).click();
  let d = dialog(page, /JEDA STRATEGI · momentum/);
  await d.getByRole("button", { name: "Jeda strategi" }).click();
  await expectOk(d, /Strategi dijeda/);
  await closeDialog(page, d);
  await expect(page.locator("#strategy-control")).toContainText("Status watch");
  await page.getByRole("button", { name: "Lanjutkan strategi…" }).click();
  d = dialog(page, /LANJUTKAN STRATEGI · momentum/);
  await expect(d.getByLabel(/^alasan$/)).toHaveCount(0);
  await typeName(d, "demo");
  await d.getByRole("button", { name: "Lanjutkan strategi" }).click();
  await expectOk(d, /Strategi aktif lagi/);
  await closeDialog(page, d);

  await page.getByRole("button", { name: "Mulai backtest…" }).click();
  d = dialog(page, /BACKTEST · momentum/);
  await d.getByRole("button", { name: "Mulai backtest" }).click();
  await expectOk(d, /Backtest masuk antrean/);
  await closeDialog(page, d);
  const job = page.getByTestId("backtest-job").first();
  await expect(job).toContainText(/\[(ANTRE|JALAN)\]/);
  await expect(job).toContainText("[DONE]", { timeout: 20_000 });
  await expect(job).toContainText("max drawdown");
  await expect(page.getByText(/tidak disimpan/)).toHaveCount(0);

  await page.getByRole("button", { name: "Mulai backtest…" }).click();
  await dialog(page, /BACKTEST · momentum/).getByRole("button", { name: "Mulai backtest" }).click();
  await closeDialog(page, dialog(page, /BACKTEST · momentum/));
  await page.getByTestId("backtest-job").first().getByRole("button", { name: "Hentikan job…" }).click();
  d = dialog(page, /HENTIKAN BACKTEST/);
  await d.getByRole("button", { name: "Hentikan job", exact: true }).click();
  await expectOk(d, /Backtest dihentikan/);
  await closeDialog(page, d);
  await expect(page.getByTestId("backtest-job").first()).toContainText("[BATAL]");
  await noHorizontalOverflow(page);
  expect(problems).toEqual([]);
});

test("pipeline run, memory accept/reject; outcome links to the audit row; fee waiver stays CLI", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/riset/demo");
  await page.getByRole("button", { name: "Jalankan pipeline…" }).click();
  let d = dialog(page, /JALANKAN PIPELINE/);
  await d.getByRole("button", { name: "Jalankan pipeline" }).click();
  await expectOk(d, /Run pipeline masuk antrean/);
  await closeDialog(page, d);
  await expect(page).toHaveURL(/run=p-[0-9a-f]+/);

  await go(page, "/agent/demo");
  await expect(page.getByTestId("proposal")).toHaveCount(2);
  await page.getByTestId("proposal").first().getByRole("button", { name: "Terima…" }).click();
  d = dialog(page, /TERIMA USULAN MEMORI #4/);
  await expect(d.getByText("a1b2c3").first()).toBeVisible();
  await d.getByRole("button", { name: "Terima" }).click();
  await expectOk(d, /Usulan memori diterima/);
  await closeDialog(page, d);
  await expect(page.getByTestId("proposal")).toHaveCount(1);
  await page.getByTestId("proposal").first().getByRole("button", { name: "Tolak…" }).click();
  d = dialog(page, /TOLAK USULAN MEMORI/);
  await d.getByRole("button", { name: "Tolak" }).click();
  await expectOk(d, /Usulan memori ditolak/);
  await closeDialog(page, d);
  await expect(page.getByText("Tidak ada usulan yang menunggu keputusan.")).toBeVisible();

  // The outcome line under the status bar links to the audit row of the last action.
  await page.getByTestId("outcome-bar").getByRole("link", { name: /lihat audit/ }).click();
  await expect(page).toHaveURL(/\/audit\/demo\?id=web_action/);
  await expect(page.locator("#audit button[aria-expanded='true']").first()).toBeVisible();

  // Fee waiver is CLI-only (needs taos run stopped): an instruction, not a button.
  await go(page, "/risiko/demo");
  await expect(page.locator("#fees")).toContainText("taos dex waive-fee");
  await expect(page.locator("#fees").getByRole("button")).toHaveCount(0);
  expect(problems).toEqual([]);
});

test("operator chat: the reply arrives by long-poll; works without horizontal scroll", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/agent/demo");
  await expect(page.getByText(/Chat web = chat operator/)).toBeVisible();
  const box = page.getByRole("textbox", { name: "tulis pesan ke agent" });
  await box.fill("ringkas posisi");
  await box.press("Enter");
  await expect(page.locator("#chat .cursor-block")).toBeVisible();
  await expect(page.getByRole("log", { name: "Chat operator" })).toContainText(/agent mengerjakan/);
  await expect(page.getByRole("log", { name: "Chat operator" })).toContainText(/Diterima: "ringkas posisi"\. Untuk demo/, { timeout: 10_000 });
  await expect(page.getByRole("button", { name: "Kirim" })).toBeVisible({ timeout: 10_000 });
  await noHorizontalOverflow(page);
  expect(problems).toEqual([]);
});

test("cannot act: every action is visible but disabled with the reason", async ({ page }) => {
  await page.context().addCookies([{ name: "taos_act", value: "off", url: ORIGIN }]);
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/risiko/demo");
  await expect(page.getByTestId("kill-row-global").getByRole("button", { name: "KILL" })).toBeDisabled();
  await expect(page.getByText(/\[HANYA-BACA\]/).first()).toBeVisible();
  await go(page, "/agent/demo");
  await expect(page.getByRole("textbox", { name: "tulis pesan ke agent" })).toBeDisabled();
  await page.getByTestId("kill-seg").click();
  const d = dialog(page, /KILL SWITCH/);
  await expect(d.getByRole("button", { name: "Aktifkan kill" })).toBeDisabled();
  await expect(d.getByText(/tidak terdaftar sebagai operator/).first()).toBeVisible();
  expect(posts).toEqual([]);
  expect(problems).toEqual([]);
});
