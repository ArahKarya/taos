import { expect, test } from "@playwright/test";
import { login, noHorizontalOverflow, setScenario, watchConsole } from "./helpers";

test("login → overview → trading → decision → theme → palette", async ({ page, isMobile }) => {
  const problems = watchConsole(page);

  // Login: wrong token first, then the right one.
  await page.goto("/app/");
  const input = page.getByLabel("token dashboard");
  await input.fill("not-the-token");
  await input.press("Enter");
  await expect(page.getByRole("alert")).toContainText("Token ditolak");
  await login(page);
  await expect(page.locator("header.statusline")).toContainText("TAOS");
  await noHorizontalOverflow(page);

  // Overview → Trading
  if (isMobile) {
    await page.getByRole("navigation", { name: "Navigasi utama" }).getByRole("link", { name: /Trading/ }).click();
  } else {
    await page.keyboard.press("2");
  }
  await expect(page).toHaveURL(/\/app\/trading\/demo$/);
  await expect(page.getByRole("heading", { name: "Posisi terbuka" })).toBeVisible();
  await expect(page.locator("canvas").first()).toBeVisible();
  await noHorizontalOverflow(page);

  // Expand a rejected decision and read why
  const decisions = page.locator("#decisions");
  await decisions.getByRole("radio", { name: /tolak/ }).click();
  const row = decisions.locator("button[aria-controls^=\"dec-\"]").first();
  await row.click();
  await expect(row).toHaveAttribute("aria-expanded", "true");
  await expect(decisions.getByText(/Kenapa ditolak/).first()).toBeVisible();
  await expect(decisions.getByRole("list", { name: "Pemeriksaan" }).first().getByRole("listitem")).toHaveCount(19);

  // Theme toggle
  const before = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  if (isMobile) {
    await page.getByRole("button", { name: /Lainnya/ }).click();
    await page.getByRole("combobox").fill("ganti tema");
    await page.getByRole("combobox").press("Enter");
  } else {
    await page.keyboard.press("t");
  }
  await expect.poll(() => page.evaluate(() => getComputedStyle(document.body).backgroundColor)).not.toBe(before);

  // Command palette → Risiko
  if (isMobile) {
    await page.getByRole("button", { name: /Lainnya/ }).click();
  } else {
    await page.keyboard.press("Control+k");
  }
  const palette = page.getByRole("dialog", { name: "Palet perintah" });
  await expect(palette).toBeVisible();
  await page.getByRole("combobox").fill("risiko");
  await page.getByRole("combobox").press("Enter");
  await expect(page).toHaveURL(/\/app\/risiko\/demo$/);
  await expect(page.getByRole("heading", { name: "Batas risiko" })).toBeVisible();

  expect(problems).toEqual([]);
});

test("help overlay and keyboard view switching", async ({ page, isMobile }) => {
  test.skip(isMobile, "hardware keyboard only");
  await login(page);
  await page.keyboard.press("?");
  await expect(page.getByRole("dialog", { name: "Bantuan tombol" })).toBeVisible();
  await page.keyboard.press("Escape");
  await page.keyboard.press("g");
  await page.keyboard.press("s");
  await expect(page).toHaveURL(/\/app\/sistem/);
});

test("stream refused → polling banner; 401 later → login", async ({ page }) => {
  await setScenario(page, "busy");
  await login(page);
  await expect(page.getByText(/Stream tidak tersedia/)).toBeVisible();
  await page.context().clearCookies({ name: "taos_dash" });
  await page.reload();
  await expect(page.getByLabel("token dashboard")).toBeVisible();
});

test("SPA deep link and empty states", async ({ page }) => {
  await setScenario(page, "empty");
  await login(page);
  await page.goto("/app/trading/demo");
  await expect(page.getByText(/Tidak ada posisi terbuka/)).toBeVisible();
  await expect(page.getByText(/Belum ada order intent/)).toBeVisible();
});
