/**
 * U5 mode promotion against the production bundle + mock API, at every viewport project:
 * stage (profile AND mode typed) → cool-off countdown → commit → restart notice; cancel / Esc
 * send nothing; demote refusal translated; keyboard path; no console errors, CSP violations or
 * sideways scrolling (also with a dialog open). `taos_mock_cooloff` shortens the cool-off.
 */
import { expect, test, type Locator, type Page } from "@playwright/test";
import { noHorizontalOverflow, open, ORIGIN, watchConsole } from "./helpers";

let posts: string[] = [];

test.beforeEach(async ({ page }) => {
  await page.request.post(`${ORIGIN}/api/v1/__mock/reset`, { data: {} });
  posts = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && r.url().includes("/actions/")) posts.push(new URL(r.url()).pathname.split("/").pop() ?? "");
  });
});

async function go(page: Page, path: string) {
  await page.goto(`/app${path}`);
  await page.waitForLoadState("networkidle").catch(() => undefined);
}

const dialog = (page: Page, name: RegExp): Locator => page.getByRole("dialog", { name });

async function withPaper(page: Page) {
  await page.getByLabel(/profil paper pembanding/).fill("demo");
  await page.getByRole("button", { name: "Evaluasi ulang" }).click();
  await expect(page.getByTestId("next-ready")).toHaveText("SIAP");
}

async function typeBoth(d: Locator, profile: string, mode: string) {
  await d.getByLabel(/ketik nama profil/).fill(profile);
  await d.getByLabel(/ketik juga mode tujuan/).fill(mode);
}

test("shadow → live_micro: stage, cool-off countdown, commit, restart notice", async ({ page }) => {
  const problems = watchConsole(page);
  await page.context().addCookies([{ name: "taos_mock_cooloff", value: "3", url: ORIGIN }]);
  await open(page);
  await go(page, "/sistem/hl-shadow/promosi");
  await expect(page.getByTestId("next-live-band")).toContainText("UANG SUNGGUHAN");
  await noHorizontalOverflow(page);
  await withPaper(page);

  await page.getByRole("button", { name: /Promosikan ke live_micro/ }).click();
  const d = dialog(page, /PROMOSI · shadow → live_micro/);
  await expect(d.getByTestId("live-band")).toContainText("LIVE_MICRO");
  await noHorizontalOverflow(page);
  const stage = d.getByRole("button", { name: "Tahap promosi" });
  await d.getByLabel(/ketik nama profil/).fill("hl-shadow");
  await expect(stage).toBeDisabled();
  await d.getByLabel(/ketik juga mode tujuan/).fill("live_micro");
  await stage.click();
  await expect(d.getByTestId("outcome")).toContainText("[ OK ]");
  await d.getByRole("button", { name: /^Tutup/ }).click();
  await expect(d).toBeHidden();

  await expect(page.getByTestId("stage-countdown")).toContainText(/Commit bisa dalam|Jendela commit/);
  const commit = page.getByRole("button", { name: /Commit ke live_micro/ });
  await expect(commit).toBeEnabled({ timeout: 10_000 });
  await commit.click();
  const c = dialog(page, /COMMIT PROMOSI/);
  await typeBoth(c, "hl-shadow", "live_micro");
  await c.getByRole("button", { name: "Commit promosi" }).click();
  await expect(c.getByTestId("outcome")).toContainText("[ OK ]");
  await c.getByRole("button", { name: /^Tutup/ }).click();
  await expect(page.getByTestId("restart-notice")).toContainText("RESTART DIBUTUHKAN");
  await expect(page.getByTestId("promo-event").first()).toContainText("shadow → live_micro");
  await noHorizontalOverflow(page);
  expect(posts).toEqual(["promote", "promote-commit"]);
  expect(problems).toEqual([]);
});

test("cancel paths send nothing; a staged promotion can be cancelled without typing", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/sistem/hl-shadow/promosi");
  await withPaper(page);
  await page.getByRole("button", { name: /Promosikan ke live_micro/ }).click();
  const d = dialog(page, /PROMOSI/);
  await d.getByRole("button", { name: /^Batal/ }).click();
  await expect(d).toBeHidden();
  expect(posts).toEqual([]);

  await page.getByRole("button", { name: /Promosikan ke live_micro/ }).click();
  await typeBoth(d, "hl-shadow", "live_micro");
  await d.getByRole("button", { name: "Tahap promosi" }).click();
  await expect(d.getByTestId("outcome")).toContainText("[ OK ]");
  await d.getByRole("button", { name: /^Tutup/ }).click();
  await expect(page.getByRole("button", { name: /Commit ke live_micro/ })).toBeDisabled();
  await expect(page.getByText(/masa tenang masih berjalan/)).toBeVisible();
  await page.getByRole("button", { name: /Batalkan tahap/ }).click();
  const c = dialog(page, /BATALKAN TAHAP PROMOSI/);
  await c.getByRole("button", { name: "Batalkan tahap" }).click();
  await expect(c.getByTestId("outcome")).toContainText("[ OK ]");
  expect(posts).toEqual(["promote", "promote-cancel"]);
  expect(problems).toEqual([]);
});

test("keyboard: open promote, Esc closes without sending", async ({ page, isMobile }) => {
  test.skip(isMobile, "hardware keyboard flow");
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/sistem/hl-shadow/promosi");
  await withPaper(page);
  const btn = page.getByRole("button", { name: /Promosikan ke live_micro/ });
  await btn.focus();
  await page.keyboard.press("Enter");
  const d = dialog(page, /PROMOSI/);
  await expect(d.getByLabel(/ketik nama profil/)).toBeFocused();
  await page.keyboard.type("hl-shadow");
  await page.keyboard.press("Tab");
  await page.keyboard.press("Escape");
  await expect(d).toBeHidden();
  expect(posts).toEqual([]);
  expect(problems).toEqual([]);
});

test("live_micro: loud band, demote refused with open positions; paper and daemon-down states", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/sistem/hl-micro/promosi");
  await expect(page.getByTestId("current-live-band")).toContainText("UANG SUNGGUHAN");
  await page.getByRole("button", { name: /Turunkan ke shadow/ }).click();
  const d = dialog(page, /TURUNKAN MODE/);
  await d.getByLabel(/ketik nama profil/).fill("hl-micro");
  await d.getByRole("button", { name: "Turunkan mode" }).click();
  await expect(d.getByTestId("outcome")).toContainText("[FAIL]");
  await expect(d.getByTestId("outcome")).toContainText(/posisi terbuka/);
  await page.keyboard.press("Escape");

  await go(page, "/sistem/demo/promosi");
  await expect(page.getByText("PROFIL BARU (lewat CLI)")).toBeVisible();
  await go(page, "/sistem/spot-live/promosi");
  await expect(page.getByTestId("not-evaluated")).toContainText("Daemon tidak berjalan");
  await noHorizontalOverflow(page);
  await go(page, "/sistem/hl-shadow");
  await expect(page.getByRole("link", { name: /Buka promosi/ })).toBeVisible();
  // The demote refusal is an expected 409 in the console.
  expect(problems.filter((p) => !/status of 409/.test(p))).toEqual([]);
});
