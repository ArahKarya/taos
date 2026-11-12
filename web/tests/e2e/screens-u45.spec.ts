/**
 * Screenshots of the U4/U5 screens and dialogs for review: amber desktop + phone, paper desktop.
 * `pnpm screenshots`; output in web/screenshots/u45/ (gitignored).
 */
import { expect, test, type Page } from "@playwright/test";
import { open, ORIGIN } from "./helpers";

const OUT = "screenshots/u45";
const SHOTS = [
  { scheme: "amber", vp: "desktop", size: { width: 1440, height: 900 } },
  { scheme: "amber", vp: "mobile", size: { width: 375, height: 812 } },
  { scheme: "paper", vp: "desktop", size: { width: 1440, height: 900 } },
] as const;

async function shoot(page: Page, name: string, full = false) {
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${OUT}/${name}.png`, fullPage: full, animations: "disabled", caret: "hide" });
}

async function go(page: Page, path: string) {
  await page.goto(`/app${path}`);
  await page.waitForLoadState("networkidle").catch(() => undefined);
}

for (const { scheme, vp, size } of SHOTS) {
  test(`u45 screens ${scheme} ${vp}`, async ({ page }) => {
    test.setTimeout(240_000);
    await page.request.post(`${ORIGIN}/api/v1/__mock/reset`, { data: {} });
    await page.context().addCookies([{ name: "taos_mock_cooloff", value: "4", url: ORIGIN }]);
    await page.setViewportSize(size);
    await page.addInitScript((sc) => localStorage.setItem("taos.ui.prefs", JSON.stringify({ scheme: sc })), scheme);
    const tag = `${scheme}-${vp}`;
    await open(page);

    // Pengaturan on live_micro: rollback banner, edits, review dialog, staged row.
    await go(page, "/pengaturan/hl-micro");
    await expect(page.getByRole("heading", { name: /Batas risiko/ })).toBeVisible();
    await shoot(page, `40-settings-${tag}`);
    await page.locator('[data-path="risk.max_order_pct"]').getByRole("textbox").fill("3");
    await page.locator('[data-path="risk.daily_loss_pct"]').getByRole("textbox").fill("1.5");
    await page.locator('[data-path="risk.allowlist.hl"]').getByRole("textbox").fill("ETH/USDC:USDC, SOL/USDC:USDC");
    await page.locator('[data-path="risk.allowlist.hl"]').scrollIntoViewIfNeeded();
    await shoot(page, `41-settings-edits-${tag}`);
    await page.getByRole("button", { name: /Tinjau perubahan/ }).click();
    const review = page.getByRole("dialog", { name: /TERAPKAN PENGATURAN/ });
    await review.getByLabel(/ketik nama profil/).fill("hl-micro");
    await shoot(page, `42-settings-review-${tag}`);
    await review.getByRole("button", { name: "Terapkan" }).click();
    await expect(review.getByTestId("outcome")).toContainText("[ OK ]");
    await shoot(page, `43-settings-applied-${tag}`);
    await review.getByRole("button", { name: /^Tutup/ }).click();
    await page.locator("#staged").scrollIntoViewIfNeeded();
    await shoot(page, `44-settings-staged-${tag}`);

    // API keys and the secret dialog.
    await page.locator("#kunci").scrollIntoViewIfNeeded();
    await shoot(page, `45-keys-${tag}`);
    await page.getByTestId("secret-BINANCE_API_KEY").getByRole("button", { name: /Isi…/ }).click();
    const key = page.getByRole("dialog", { name: /ISI KUNCI/ });
    await key.getByTestId("secret-input").fill("not-a-real-key-value");
    await key.getByLabel(/ketik nama profil/).fill("hl-micro");
    await shoot(page, `46-key-dialog-${tag}`);
    await page.keyboard.press("Escape");

    // Restart: dialog and the followed result.
    await go(page, "/pengaturan/demo");
    await page.locator('[data-path="risk.max_order_pct"]').getByRole("textbox").fill("1.5");
    await page.getByRole("button", { name: /Tinjau perubahan/ }).click();
    const ap = page.getByRole("dialog", { name: /TERAPKAN PENGATURAN/ });
    await ap.getByLabel(/ketik nama profil/).fill("demo");
    await ap.getByRole("button", { name: "Terapkan" }).click();
    await expect(ap.getByTestId("outcome")).toContainText("[ OK ]");
    await ap.getByRole("button", { name: /^Tutup/ }).click();
    await page.getByRole("button", { name: "Restart daemon…" }).click();
    const rs = page.getByRole("dialog", { name: /RESTART DAEMON/ });
    await rs.getByLabel(/ketik nama profil/).fill("demo");
    await shoot(page, `47-restart-dialog-${tag}`);
    await rs.getByRole("button", { name: "Restart sekarang" }).click();
    await expect(rs.getByTestId("outcome")).toContainText("[ OK ]");
    await rs.getByRole("button", { name: /^Tutup/ }).click();
    await page.locator("#restart").scrollIntoViewIfNeeded();
    await shoot(page, `48-restart-waiting-${tag}`);
    await expect(page.getByTestId("restart-progress")).toHaveAttribute("data-phase", "back", { timeout: 15_000 });
    await shoot(page, `49-restart-back-${tag}`);

    // Strategy editor: draft with an error, staged notice on an active one, versions + diff.
    await go(page, "/strategi/demo/mean-revert/edit");
    await expect(page.getByRole("textbox", { name: /SKILL\.md/ })).toBeVisible();
    await shoot(page, `50-editor-draft-${tag}`);
    await go(page, "/strategi/demo/momentum/edit");
    await expect(page.getByRole("textbox", { name: /SKILL\.md/ })).toBeVisible();
    await shoot(page, `51-editor-active-${tag}`);
    await go(page, "/strategi/demo/momentum/versi");
    await shoot(page, `52-versions-${tag}`);
    await go(page, "/strategi/demo/_baru");
    await shoot(page, `53-new-strategy-${tag}`);

    // Promotion: shadow profile ready → stage → cool-off → commit; live_micro demote.
    await go(page, "/sistem/hl-shadow/promosi");
    await shoot(page, `60-promotion-${tag}`, true);
    await page.getByLabel(/profil paper pembanding/).fill("demo");
    await page.getByRole("button", { name: "Evaluasi ulang" }).click();
    await expect(page.getByTestId("next-ready")).toHaveText("SIAP");
    await page.getByRole("button", { name: /Promosikan ke live_micro/ }).click();
    const pd = page.getByRole("dialog", { name: /PROMOSI/ });
    await pd.getByLabel(/ketik nama profil/).fill("hl-shadow");
    await pd.getByLabel(/ketik juga mode tujuan/).fill("live_micro");
    await shoot(page, `61-promote-dialog-${tag}`);
    await pd.getByRole("button", { name: "Tahap promosi" }).click();
    await expect(pd.getByTestId("outcome")).toContainText("[ OK ]");
    await pd.getByRole("button", { name: /^Tutup/ }).click();
    await shoot(page, `62-promotion-cooloff-${tag}`);
    await go(page, "/sistem/hl-micro/promosi");
    await shoot(page, `63-promotion-live-micro-${tag}`);
    await go(page, "/sistem/spot-live/promosi");
    await shoot(page, `64-promotion-live-down-${tag}`);
  });
}
