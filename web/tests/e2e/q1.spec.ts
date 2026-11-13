/** Q1 edge vs acak: panels render under the CSP in every scheme, keyboard reachable, no sideways scroll. */
import { expect, test } from "@playwright/test";
import { noHorizontalOverflow, open, watchConsole } from "./helpers";

for (const scheme of ["amber", "paper"]) {
  test(`strategy + backtest + promotion panels (${scheme})`, async ({ page }) => {
    const problems = watchConsole(page);
    await open(page, scheme);
    await page.goto("/app/strategi/demo/momentum");
    const advisory = page.getByTestId("pause-advisory");
    await expect(advisory).toContainText("PERTIMBANGKAN JEDA");
    await expect(advisory.getByRole("button")).toHaveCount(0);
    const live = page.getByRole("region", { name: /Edge vs acak \(journal\)/ });
    await expect(live.getByTestId("sig-chip")).toHaveCount(2);
    const edge = page.getByTestId("backtest-edge").first();
    await expect(edge.getByTestId("sig-chip")).toContainText("MIRIP ACAK");
    const toggle = edge.getByRole("button", { name: /Edge vs acak/ });
    await toggle.focus();
    await page.keyboard.press("Enter");
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await page.keyboard.press("Enter");
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await noHorizontalOverflow(page);

    await page.goto("/app/sistem/hl-shadow/promosi");
    await expect(page.getByTestId("strategy-warning").first()).toContainText("entry acak");
    await noHorizontalOverflow(page);
    expect(problems).toEqual([]);
  });
}
