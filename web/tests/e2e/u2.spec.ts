/**
 * U2 screens against the production bundle + mock API, at every viewport project: they render,
 * nothing scrolls sideways, no console errors / CSP violations, keyboard and touch both work.
 */
import { expect, test, type Page } from "@playwright/test";
import { noHorizontalOverflow, open, setScenario, watchConsole } from "./helpers";

async function go(page: Page, path: string) {
  await page.goto(`/app${path}`);
  await page.waitForLoadState("networkidle").catch(() => undefined);
}

test("U2 screens render without overflow or console errors", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  const screens: [string, string][] = [
    ["/log/demo", "Log langsung"],
    ["/audit/demo", "Jejak audit"],
    ["/strategi/demo", "Daftar strategi"],
    ["/strategi/demo/momentum", "Playbook"],
    ["/riset/demo", "Papan pipeline"],
    ["/agent/demo", "Sesi agent"],
  ];
  for (const [path, heading] of screens) {
    await go(page, path);
    await expect(page.getByRole("heading", { name: heading })).toBeVisible();
    await noHorizontalOverflow(page);
  }
  expect(problems).toEqual([]);
});

test("log: live tail appends, pause holds lines, the jump marker appears when scrolled up", async ({ page }) => {
  const problems = watchConsole(page);
  await open(page);
  await go(page, "/log/demo");
  const log = page.getByRole("log", { name: "Log langsung" });
  await expect(page.locator("#log").getByText("[LIVE]")).toBeVisible();
  const count = () => log.locator(".logline").count();
  const before = await count();
  await expect.poll(count, { timeout: 12_000 }).toBeGreaterThan(before);
  await page.getByRole("button", { name: /Jeda/ }).click();
  await expect(page.locator("#log").getByText("[JEDA]")).toBeVisible();
  const frozen = await count();
  await expect(page.getByText(/[1-9]\d* baris tertahan/)).toBeVisible({ timeout: 12_000 });
  expect(await count()).toBe(frozen);
  await page.getByRole("button", { name: /Lanjut/ }).click();
  await expect.poll(count).toBeGreaterThan(frozen);
  await log.evaluate((el) => {
    el.scrollTop = 0;
  });
  const jump = page.getByRole("button", { name: /baris baru/ });
  await expect(jump).toBeVisible({ timeout: 12_000 });
  await jump.click();
  await expect(jump).toBeHidden();
  // Level toggle: ERROR off hides error lines.
  const errorToggle = page.getByRole("group", { name: "Level" }).getByRole("button", { name: "ERROR", exact: true });
  await errorToggle.click();
  await expect(errorToggle).toHaveAttribute("aria-pressed", "false");
  await expect(log.locator('.logline[data-level="ERROR"]')).toHaveCount(0);
  expect(problems).toEqual([]);
});

test("audit: expand a row and follow its link", async ({ page }) => {
  await open(page);
  await go(page, "/audit/demo");
  const row = page.locator("#audit button[aria-expanded]").first();
  await row.click();
  await expect(row).toHaveAttribute("aria-expanded", "true");
  await page.getByRole("link", { name: /riwayat kill switch/ }).click();
  await expect(page).toHaveURL(/\/app\/risiko\/demo#kill-history$/);
  await expect(page.getByRole("heading", { name: "Riwayat kill switch" })).toBeVisible();
});

test("strategy: playbook renders as text only, list row opens the detail", async ({ page }) => {
  await open(page);
  await go(page, "/strategi/demo");
  await page.getByRole("link", { name: "momentum" }).click();
  await expect(page).toHaveURL(/\/app\/strategi\/demo\/momentum$/);
  const playbook = page.locator("#playbook");
  await expect(playbook.getByText('<script>alert("x")</script>', { exact: false })).toBeVisible();
  await expect(playbook.locator("script, a, b, img")).toHaveCount(0);
  await expect(page.locator("#overrides").getByText("[KETAT]").first()).toBeVisible();
  // U3: persisted backtests replace the old "tidak disimpan" note.
  await expect(page.getByText(/Hasil backtest tidak disimpan/)).toHaveCount(0);
  await expect(page.locator("#backtest").getByTestId("backtest-job").first()).toContainText("[DONE]");
});

test("research: pick a run, the DAG and the proposal label show", async ({ page }) => {
  await open(page);
  await go(page, "/riset/demo");
  await page.getByRole("button", { name: /r-202/ }).click();
  await expect(page).toHaveURL(/run=r-202/);
  await expect(page.getByRole("list", { name: "DAG tugas" }).getByRole("listitem")).toHaveCount(5);
  await expect(page.getByText("[USULAN, BUKAN ORDER]")).toBeVisible();
  await expect(page.locator("#events a")).toHaveCount(0);
});

test("keyboard: 0/9/5/6/7 and g+letter reach the U2 screens; j/k + Enter open rows", async ({ page, isMobile }) => {
  test.skip(isMobile, "hardware keyboard only");
  await open(page);
  await page.keyboard.press("0");
  await expect(page).toHaveURL(/\/app\/log\/demo$/);
  await page.keyboard.press("9");
  await expect(page).toHaveURL(/\/app\/audit\/demo$/);
  const first = page.locator("#audit button[aria-expanded]").first();
  await first.focus();
  await page.keyboard.press("j");
  await page.keyboard.press("Enter");
  await expect(page.locator("#audit button[aria-expanded]").nth(1)).toHaveAttribute("aria-expanded", "true");
  await page.keyboard.press("g");
  await page.keyboard.press("p");
  await expect(page).toHaveURL(/\/app\/riset\/demo$/);
  await page.keyboard.press("6");
  await expect(page).toHaveURL(/\/app\/agent\/demo$/);
  await page.keyboard.press("5");
  await expect(page).toHaveURL(/\/app\/strategi\/demo$/);
  const row = page.locator("#strategies tbody tr").first();
  await row.focus();
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/\/app\/strategi\/demo\/[a-z-]+$/);
});

test("touch: U2 screens reachable from the palette on a phone", async ({ page, isMobile }) => {
  test.skip(!isMobile, "phone only");
  await open(page);
  await page.getByRole("button", { name: /Lainnya/ }).click();
  const combo = page.getByRole("dialog", { name: "Palet perintah" }).getByRole("combobox");
  await combo.fill("log");
  await combo.press("Enter");
  await expect(page).toHaveURL(/\/app\/log\/demo$/);
  await expect(page.getByRole("log", { name: "Log langsung" })).toBeVisible();
});

test("empty and unavailable states", async ({ page }) => {
  await setScenario(page, "empty");
  await open(page);
  await go(page, "/log/demo");
  await expect(page.getByText(/taos.log belum ada/)).toBeVisible();
  await go(page, "/riset/demo");
  await expect(page.getByText(/klasifikasi event belum pernah disimpan/)).toBeVisible();
  await go(page, "/agent/demo");
  await expect(page.getByText(/belum ada sesi agent yang tersimpan/)).toBeVisible();
  await go(page, "/audit/demo");
  await expect(page.getByText(/Belum ada catatan audit/)).toBeVisible();
});
