/**
 * A1 autopilot: panel on Strategi (ON / HALTED / OFF / not available), the typed off action, and
 * the BERBAHAYA settings group, under the production CSP in amber and paper, at every viewport
 * project, without sideways scroll. `A1_SHOTS_DIR=<dir>` also writes screenshots there.
 */
import { expect, test, type Page } from "@playwright/test";
import { noHorizontalOverflow, open, watchConsole } from "./helpers";

const SHOTS = process.env.A1_SHOTS_DIR;

async function shot(page: Page, name: string): Promise<void> {
  if (!SHOTS) return;
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${SHOTS}/${name}-${page.viewportSize()?.width ?? 0}.png`, fullPage: true, animations: "disabled", caret: "hide" });
}

for (const scheme of ["amber", "paper"]) {
  test(`autopilot panel + off action + settings warning (${scheme})`, async ({ page }) => {
    test.setTimeout(90_000);
    const problems = watchConsole(page);
    await open(page, scheme);

    await page.goto("/app/strategi/demo");
    const pane = page.getByRole("region", { name: /^Autopilot/ });
    await expect(pane.getByTestId("autopilot-state")).toContainText("ON");
    await expect(pane.getByTestId("decision-row").first()).toBeVisible();
    await expect(pane.getByRole("meter")).toHaveCount(2);
    await noHorizontalOverflow(page);

    // Keyboard: the first decision opens with Enter, j moves on.
    const first = pane.getByTestId("decision-row").first().locator("xpath=ancestor::button[1]");
    await first.focus();
    await page.keyboard.press("Enter");
    await expect(first).toHaveAttribute("aria-expanded", "true");
    await expect(pane.getByTestId("decision-detail").first()).toContainText("daemon-restart: restarting");
    const restartRow = pane.locator('[data-testid="decision-row"][data-system="true"]').first();
    await expect(restartRow).toContainText("restart daemon");
    await expect(pane.locator('[data-testid="decision-row"]:not([data-system])').first()).toContainText("tune");
    await noHorizontalOverflow(page);
    await pane.scrollIntoViewIfNeeded();
    await shot(page, `a1-panel-on-${scheme}`);

    // Off: typed name, then the chip turns OFF and the button is gone.
    await pane.getByRole("button", { name: /Matikan autopilot/ }).click();
    const dialog = page.getByRole("dialog", { name: /MATIKAN AUTOPILOT/ });
    await expect(dialog.getByRole("button", { name: "Matikan autopilot" })).toBeDisabled();
    await dialog.getByLabel(/ketik nama profil/).fill("demo");
    await shot(page, `a1-off-dialog-${scheme}`);
    await dialog.getByRole("button", { name: "Matikan autopilot" }).click();
    await expect(dialog.getByTestId("outcome")).toContainText("[ OK ]");
    await dialog.getByRole("button", { name: /^Tutup/ }).click();
    await expect(pane.getByTestId("autopilot-state")).toContainText("OFF");
    await expect(pane.getByRole("button", { name: /Matikan autopilot/ })).toHaveCount(0);

    await page.goto("/app/strategi/hl-micro");
    const halted = page.getByRole("region", { name: /^Autopilot/ });
    await expect(halted.getByTestId("autopilot-state")).toContainText("HALTED");
    await expect(halted.getByTestId("autopilot-reason")).toContainText("daily loss");
    await noHorizontalOverflow(page);
    await halted.scrollIntoViewIfNeeded();
    await shot(page, `a1-panel-halted-${scheme}`);

    // hl-shadow is an "older daemon": its 404 is the expected answer (the browser logs it).
    const before = problems.length;
    await page.goto("/app/strategi/hl-shadow");
    await expect(page.getByRole("region", { name: /^Autopilot/ })).toContainText("belum tersedia");
    await noHorizontalOverflow(page);
    const unexpected = problems.splice(before).filter((p) => !/status of 404/.test(p));
    expect(unexpected).toEqual([]);

    await page.goto("/app/pengaturan/demo");
    const section = page.getByRole("region", { name: /^Autopilot/ });
    await expect(section.getByTestId("autopilot-danger")).toContainText("BERBAHAYA");
    await section.scrollIntoViewIfNeeded();
    await noHorizontalOverflow(page);
    await shot(page, `a1-settings-${scheme}`);
    expect(problems).toEqual([]);
  });
}
