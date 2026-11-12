/**
 * Screenshots of the U2 screens for review: amber desktop + phone, paper desktop. Run with
 * `pnpm screenshots`; output goes to web/screenshots/u2/ (gitignored).
 */
import { expect, test, type Page } from "@playwright/test";
import { open } from "./helpers";

const OUT = "screenshots/u2";
const SHOTS = [
  { scheme: "amber", vp: "desktop", size: { width: 1440, height: 900 } },
  { scheme: "amber", vp: "mobile", size: { width: 375, height: 812 } },
  { scheme: "paper", vp: "desktop", size: { width: 1440, height: 900 } },
] as const;

async function shoot(page: Page, name: string, full = true) {
  await page.waitForLoadState("networkidle").catch(() => undefined);
  await page.waitForTimeout(800);
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: full, animations: "disabled", caret: "hide" });
}

for (const { scheme, vp, size } of SHOTS) {
  test(`u2 screens ${scheme} ${vp}`, async ({ page }) => {
    test.setTimeout(120_000);
    await page.setViewportSize(size);
    // Before any app script runs, so the app cannot overwrite it with its own first save.
    await page.addInitScript((sc) => localStorage.setItem("taos.ui.prefs", JSON.stringify({ scheme: sc })), scheme);
    await open(page);

    await page.goto("/app/log/demo");
    await expect(page.getByRole("log", { name: "Log langsung" })).toBeVisible();
    await shoot(page, `20-log-${scheme}-${vp}`, false);
    await page.getByRole("log", { name: "Log langsung" }).evaluate((el) => {
      el.scrollTop = 0;
    });
    await expect(page.getByText(/baris baru/)).toBeVisible({ timeout: 10_000 });
    await shoot(page, `21-log-scrolled-up-${scheme}-${vp}`, false);

    await page.goto("/app/audit/demo");
    await expect(page.getByRole("heading", { name: "Jejak audit" })).toBeVisible();
    await page.locator("#audit button[aria-expanded]").first().click();
    await shoot(page, `22-audit-${scheme}-${vp}`);

    await page.goto("/app/strategi/demo");
    await expect(page.getByRole("heading", { name: "Daftar strategi" })).toBeVisible();
    await shoot(page, `23-strategies-${scheme}-${vp}`);

    await page.goto("/app/strategi/demo/momentum");
    await expect(page.getByRole("heading", { name: "Playbook" })).toBeVisible();
    await shoot(page, `24-strategy-detail-${scheme}-${vp}`);

    await page.goto("/app/riset/demo?run=r-202");
    await expect(page.getByRole("heading", { name: "Papan pipeline" })).toBeVisible();
    await shoot(page, `25-research-${scheme}-${vp}`);

    await page.goto("/app/agent/demo");
    await expect(page.getByRole("heading", { name: "Sesi agent" })).toBeVisible();
    await page.locator("#sessions button[aria-expanded]").first().click();
    await shoot(page, `26-agent-${scheme}-${vp}`);
  });
}
