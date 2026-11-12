/**
 * Screenshots of the U3 dialogs and screens for review: amber desktop + phone, paper desktop.
 * `pnpm screenshots`; output in web/screenshots/u3/ (gitignored).
 */
import { expect, test, type Page } from "@playwright/test";
import { open, ORIGIN } from "./helpers";

const OUT = "screenshots/u3";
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
  test(`u3 screens ${scheme} ${vp}`, async ({ page }) => {
    test.setTimeout(150_000);
    await page.request.post(`${ORIGIN}/api/v1/__mock/reset`, { data: {} });
    await page.setViewportSize(size);
    await page.addInitScript((sc) => localStorage.setItem("taos.ui.prefs", JSON.stringify({ scheme: sc })), scheme);
    const tag = `${scheme}-${vp}`;
    await open(page);

    // Kill on the LIVE profile: the dialog must look unmistakable.
    await go(page, "/risiko/spot-live");
    await page.getByTestId("kill-seg").click();
    const kill = page.getByRole("dialog", { name: /KILL SWITCH/ });
    await expect(kill).toBeVisible();
    await kill.getByLabel(/ketik nama profil/).fill("spot-li");
    await shoot(page, `30-kill-live-dialog-${tag}`);
    await page.keyboard.press("Escape");

    // Resume blocked by the loss-limit rule.
    await go(page, "/risiko/hl-micro");
    await shoot(page, `31-risk-kill-controls-${tag}`, true);
    await page.getByTestId("kill-row-hl").getByRole("button", { name: /Resume/ }).click();
    const resume = page.getByRole("dialog", { name: /RESUME/ });
    await resume.getByLabel(/ketik nama profil/).fill("hl-micro");
    await resume.getByLabel(/^alasan$/).fill("loss reviewed");
    await shoot(page, `32-resume-loss-rule-${tag}`);
    await page.keyboard.press("Escape");

    // Kill outcome on paper profile: dialog outcome + outcome bar + banner.
    await go(page, "/risiko/demo");
    await page.getByTestId("kill-seg").click();
    const k2 = page.getByRole("dialog", { name: /KILL SWITCH/ });
    await k2.getByLabel(/ketik nama profil/).fill("demo");
    await k2.getByRole("button", { name: "Aktifkan kill" }).click();
    await expect(k2.getByTestId("outcome")).toContainText("[ OK ]");
    await shoot(page, `33-kill-outcome-${tag}`);
    await k2.getByRole("button", { name: /^Tutup/ }).click();
    await shoot(page, `34-risk-after-kill-${tag}`, true);

    // Backtest with a finished result and a running job.
    await go(page, "/strategi/demo/momentum");
    await page.getByRole("button", { name: "Mulai backtest…" }).click();
    await page.getByRole("dialog", { name: /BACKTEST/ }).getByRole("button", { name: "Mulai backtest" }).click();
    await page.getByRole("dialog", { name: /BACKTEST/ }).getByRole("button", { name: /^Tutup/ }).click();
    await expect(page.getByTestId("backtest-job").first()).toContainText("[JALAN]", { timeout: 10_000 });
    await page.locator("#backtest").scrollIntoViewIfNeeded();
    await shoot(page, `35-backtest-${tag}`);
    await page.getByRole("button", { name: "Lanjutkan strategi…" }).count();

    // Agent: chat streaming + proposals.
    await go(page, "/agent/demo");
    const box = page.getByRole("textbox", { name: "tulis pesan ke agent" });
    await box.fill("ringkas posisi dan risiko hari ini");
    await box.press("Enter");
    await page.waitForTimeout(700);
    await shoot(page, `36-chat-streaming-${tag}`);
    await expect(page.getByRole("button", { name: "Kirim" })).toBeVisible({ timeout: 10_000 });
    await shoot(page, `37-agent-${tag}`, true);

    // Pengaturan placeholder.
    await go(page, "/pengaturan");
    await shoot(page, `38-settings-${tag}`);

    // Cannot act.
    await page.context().addCookies([{ name: "taos_act", value: "off", url: ORIGIN }]);
    await go(page, "/risiko/demo");
    await shoot(page, `39-cannot-act-${tag}`);
    await page.context().clearCookies({ name: "taos_act" });
  });
}
