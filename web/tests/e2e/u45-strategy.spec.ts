/**
 * U4b strategy editor against the production bundle + mock API, at every viewport project: edit
 * with live validation, save (file and staged), activation with the exact text, create from a
 * template, versions + diff; Esc / cancel send nothing; keyboard save; no console errors, CSP
 * violations or sideways scrolling.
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

const editor = (page: Page) => page.getByTestId("code-area");
const dialog = (page: Page, name: RegExp) => page.getByRole("dialog", { name });

async function expectOk(d: Locator, text: RegExp) {
  await expect(d.getByTestId("outcome")).toContainText("[ OK ]");
  await expect(d.getByTestId("outcome")).toContainText(text);
}

test("draft: detail -> editor, live validation in the gutter, save writes the file", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/strategi/demo/mean-revert");
  await page.getByRole("link", { name: /Edit SKILL\.md/ }).click();
  await expect(editor(page)).toHaveValue(/name: mean-revert/);
  const original = await editor(page).inputValue();
  await editor(page).fill(original.replace("fast: 10", "fast: 90"));
  await expect(page.getByTestId("validation-errors")).toContainText("baris 14");
  await expect(page.locator('[data-line="14"]')).toHaveClass(/code-line-bad/);
  await noHorizontalOverflow(page);
  await editor(page).fill(`${original}Catatan e2e.\n`);
  await expect(page.getByText(/valid: lolos loader/)).toBeVisible();
  await page.getByRole("button", { name: "Simpan…" }).click();
  const d = dialog(page, /SIMPAN STRATEGI · mean-revert/);
  await expect(d).toBeVisible();
  await noHorizontalOverflow(page);
  await d.getByRole("button", { name: "Simpan", exact: true }).click();
  await expectOk(d, /Draft disimpan/);
  expect(posts).toEqual(["/api/v1/profiles/demo/actions/strategy-save"]);
  expect(problems).toEqual([]);
});

test("active: save is staged, activation shows the exact text; Esc cancels without sending", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/strategi/demo/momentum/edit");
  await expect(page.getByTestId("edit-mode")).toContainText("TIDAK menyentuh berkas");
  const text = await editor(page).inputValue();
  await editor(page).fill(text.replace("fast: 20", "fast: 12"));
  await expect(page.getByText(/valid: lolos loader/)).toBeVisible();
  await page.getByRole("button", { name: "Simpan…" }).click();
  const s = dialog(page, /SIMPAN STRATEGI/);
  await expect(s).toContainText("VERSI BERTAHAP");
  await s.getByRole("button", { name: "Simpan", exact: true }).click();
  await expectOk(s, /versi bertahap/i);
  await s.getByRole("button", { name: /^Tutup/ }).click();

  await page.getByRole("button", { name: /Aktifkan versi #\d+/ }).click();
  const a = dialog(page, /AKTIFKAN STRATEGI · momentum/);
  await expect(a.getByTestId("exact-text")).toContainText("fast: 12");
  await noHorizontalOverflow(page);
  await page.keyboard.press("Escape");
  await expect(a).toBeHidden();
  expect(posts).toEqual(["/api/v1/profiles/demo/actions/strategy-save"]);

  await page.getByRole("button", { name: /Aktifkan versi #\d+/ }).click();
  await expect(a.getByRole("button", { name: "Aktifkan", exact: true })).toBeDisabled();
  await a.getByLabel(/ketik nama profil/).fill("demo");
  await a.getByRole("button", { name: "Aktifkan", exact: true }).click();
  await expectOk(a, /diaktifkan/);
  expect(posts).toEqual(["/api/v1/profiles/demo/actions/strategy-save", "/api/v1/profiles/demo/actions/strategy-activate"]);
  expect(problems).toEqual([]);
});

test("keyboard: Ctrl+S in the editor opens the save dialog, Esc cancels, nothing sent", async ({ page, isMobile }) => {
  test.skip(isMobile, "hardware keyboard flow");
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/strategi/demo/mean-revert/edit");
  await editor(page).click();
  await page.keyboard.press("End");
  await page.keyboard.type("x");
  await page.keyboard.press("Control+s");
  const d = dialog(page, /SIMPAN STRATEGI/);
  await expect(d).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(d).toBeHidden();
  // Esc in the editor leaves the field (no keyboard trap).
  await editor(page).focus();
  await page.keyboard.press("Escape");
  await expect(editor(page)).not.toBeFocused();
  expect(posts).toEqual([]);
  expect(problems).toEqual([]);
});

test("new strategy from a template, then versions with a side-by-side diff", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/strategi/demo");
  await page.getByRole("link", { name: /Strategi baru/ }).click();
  await expect(page.getByText("ema-trend-4h")).toBeVisible();
  await page.getByLabel(/nama folder/).fill("trend-e2e");
  await page.getByRole("button", { name: "Buat draft…" }).click();
  const d = dialog(page, /STRATEGI BARU · trend-e2e/);
  await d.getByRole("button", { name: "Buat draft", exact: true }).click();
  await expectOk(d, /dibuat/);
  await d.getByRole("button", { name: /^Tutup/ }).click();
  await expect(editor(page)).toHaveValue(/name: trend-e2e/);
  await noHorizontalOverflow(page);

  await editor(page).fill((await editor(page).inputValue()).replace("fast: 20", "fast: 12"));
  await expect(page.getByText(/valid: lolos loader/)).toBeVisible();
  await page.getByRole("button", { name: "Simpan…" }).click();
  const s = dialog(page, /SIMPAN STRATEGI/);
  await s.getByRole("button", { name: "Simpan", exact: true }).click();
  await expectOk(s, /Draft disimpan/);
  await s.getByRole("button", { name: /^Tutup/ }).click();

  await page.getByRole("link", { name: "Versi", exact: true }).click();
  const rows = page.getByTestId("version-row");
  await expect(rows).toHaveCount(2);
  await rows.first().getByRole("button", { name: "Bandingkan dengan sebelumnya" }).click();
  await expect(page.getByTestId("diff-unified")).toContainText("fast: 12");
  await page.getByRole("button", { name: "berdampingan" }).click();
  await expect(page.getByTestId("diff-split")).toContainText("fast: 20");
  await noHorizontalOverflow(page);
  expect(posts).toEqual(["/api/v1/profiles/demo/actions/strategy-create", "/api/v1/profiles/demo/actions/strategy-save"]);
  expect(problems).toEqual([]);
});

test("backtest this version: the detail's form sends version_id", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/strategi/demo/momentum/versi");
  await page.getByTestId("version-row").first().getByRole("link", { name: "Backtest versi ini" }).click();
  await expect(page.getByTestId("backtest-version")).toBeVisible();
  const req = page.waitForRequest((r) => r.url().endsWith("/actions/backtest"));
  await page.getByRole("button", { name: "Mulai backtest…" }).click();
  await dialog(page, /BACKTEST · momentum/).getByRole("button", { name: "Mulai backtest", exact: true }).click();
  expect((await req).postDataJSON()).toMatchObject({ strategy: "momentum", version_id: expect.any(Number) });
  await noHorizontalOverflow(page);
  expect(problems).toEqual([]);
});
