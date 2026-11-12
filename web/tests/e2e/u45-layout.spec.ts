/** Every U4/U5 screen at every viewport project: no sideways page scroll, no console errors. */
import { expect, test } from "@playwright/test";
import { noHorizontalOverflow, open, ORIGIN, watchConsole } from "./helpers";

const PAGES = ["/pengaturan/demo", "/pengaturan/hl-micro", "/pengaturan/spot-live", "/strategi/demo", "/strategi/demo/momentum", "/strategi/demo/momentum/edit", "/strategi/demo/mean-revert/edit", "/strategi/demo/momentum/versi", "/strategi/demo/_baru", "/sistem/hl-shadow", "/sistem/hl-shadow/promosi", "/sistem/hl-micro/promosi", "/sistem/spot-live/promosi", "/sistem/demo/promosi"];

test("U4/U5 screens fit the viewport", async ({ page }) => {
  test.setTimeout(120_000);
  const problems = watchConsole(page);
  await page.request.post(`${ORIGIN}/api/v1/__mock/reset`, { data: {} });
  await open(page);
  for (const path of PAGES) {
    await page.goto(`/app${path}`);
    await page.waitForLoadState("networkidle").catch(() => undefined);
    await expect(page.locator("main h1")).toBeVisible();
    await noHorizontalOverflow(page);
  }
  expect(problems).toEqual([]);
});
