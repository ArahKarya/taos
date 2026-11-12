/**
 * Screenshot matrix for review: every U1 screen, dark (amber) and light (paper), desktop and
 * phone. Run with `pnpm screenshots`; output goes to web/screenshots/.
 */
import { expect, test, type Page } from "@playwright/test";
import { open, setAuth, setScenario } from "./helpers";

const OUT = "screenshots";
const VIEWPORTS = { desktop: { width: 1440, height: 900 }, mobile: { width: 375, height: 812 } } as const;
const SCHEMES = ["amber", "paper"] as const;

async function settle(page: Page) {
  await page.waitForLoadState("networkidle").catch(() => undefined);
  await page.waitForTimeout(700);
}

async function shoot(page: Page, name: string, full: boolean) {
  await settle(page);
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: full, animations: "disabled", caret: "hide" });
}

for (const [vp, size] of Object.entries(VIEWPORTS)) {
  for (const scheme of SCHEMES) {
    test(`screens ${vp} ${scheme}`, async ({ page }) => {
      test.setTimeout(120_000);
      const full = vp === "desktop";
      await page.setViewportSize(size);
      // Token mode only for the login screenshot; everything else runs in tailnet mode.
      await setAuth(page, "token");
      await page.goto("/app/");
      await page.evaluate((sc) => localStorage.setItem("taos.ui.prefs", JSON.stringify({ scheme: sc })), scheme);
      await page.reload();
      await expect(page.getByLabel("token dashboard")).toBeVisible();
      await page.getByLabel("token dashboard").fill("wrong-token");
      await page.getByLabel("token dashboard").press("Enter");
      await expect(page.getByRole("alert")).toBeVisible();
      await shoot(page, `01-login-token-mode-${scheme}-${vp}`, false);

      await setAuth(page, "tailnet");
      await setScenario(page, "forbidden");
      await page.reload();
      await expect(page.getByRole("heading", { name: /AKSES DITOLAK/ })).toBeVisible();
      await shoot(page, `01b-forbidden-403-${scheme}-${vp}`, false);
      await setScenario(page, "normal");

      await open(page);
      await shoot(page, `02-overview-${scheme}-${vp}`, full);

      await page.goto("/app/trading/demo");
      await expect(page.locator("canvas").first()).toBeVisible();
      await shoot(page, `03-trading-${scheme}-${vp}`, full);

      const decisions = page.locator("#decisions");
      await decisions.getByRole("radio", { name: /tolak/ }).click();
      const row = decisions.locator("button[aria-controls^=\"dec-\"]").first();
      await row.click();
      await decisions.scrollIntoViewIfNeeded();
      await row.scrollIntoViewIfNeeded();
      await settle(page);
      await decisions.screenshot({ path: `${OUT}/04-decision-expanded-${scheme}-${vp}.png`, animations: "disabled" });

      await page.goto("/app/risiko/hl-micro");
      await expect(page.getByRole("heading", { name: "Batas risiko" })).toBeVisible();
      await shoot(page, `05-risk-${scheme}-${vp}`, full);

      await page.goto("/app/sistem/demo");
      await expect(page.getByRole("heading", { name: "Job penjadwal" })).toBeVisible();
      await shoot(page, `06-system-${scheme}-${vp}`, full);

      await page.goto("/app/trading/spot-live");
      await expect(page.getByText(/Grafik butuh daemon/)).toBeVisible();
      await shoot(page, `07-live-daemon-down-${scheme}-${vp}`, false);

      await page.goto("/app/strategi");
      await shoot(page, `08-soon-${scheme}-${vp}`, false);

      if (vp === "desktop") {
        await page.goto("/app/");
        await page.keyboard.press("Control+k");
        await page.getByRole("dialog", { name: "Palet perintah" }).getByRole("combobox").fill("profil");
        await shoot(page, `09-palette-${scheme}-${vp}`, false);
        await page.keyboard.press("Escape");
        await page.keyboard.press("?");
        await shoot(page, `10-help-${scheme}-${vp}`, false);
      } else {
        await page.getByRole("button", { name: /Lainnya/ }).click();
        await shoot(page, `09-palette-${scheme}-${vp}`, false);
      }
    });
  }
}

test("screens states", async ({ page }) => {
  await page.setViewportSize(VIEWPORTS.desktop);
  await setScenario(page, "empty");
  await open(page, "amber");
  await page.goto("/app/trading/demo");
  await expect(page.getByText(/Tidak ada posisi terbuka/)).toBeVisible();
  await shoot(page, "11-empty-amber-desktop", true);
  await setScenario(page, "error");
  await page.goto("/app/sistem/demo");
  await expect(page.getByRole("alert").first()).toBeVisible({ timeout: 15_000 });
  await shoot(page, "12-error-amber-desktop", false);
  await setScenario(page, "busy");
  await page.goto("/app/");
  await expect(page.getByText(/Stream tidak tersedia/)).toBeVisible();
  await shoot(page, "13-polling-banner-amber-desktop", false);
  await setScenario(page, "normal");
  await page.evaluate(() => localStorage.setItem("taos.ui.prefs", JSON.stringify({ scheme: "green" })));
  await page.goto("/app/");
  await shoot(page, "14-overview-green-desktop", false);
});
