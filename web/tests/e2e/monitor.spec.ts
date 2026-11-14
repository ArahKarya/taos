/**
 * Monitor Live under the production CSP: live over SSE (`/stream?activity=<p>`), the grid without
 * empty cells (4 / 2 / 1 columns), no sideways scroll, filters and pause. `MONITOR_SHOTS_DIR=<dir>`
 * also writes screenshots there.
 */
import { expect, test, type Page } from "@playwright/test";
import { noHorizontalOverflow, open, watchConsole } from "./helpers";

const SHOTS = process.env.MONITOR_SHOTS_DIR;

async function shot(page: Page, name: string): Promise<void> {
  if (!SHOTS) return;
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${SHOTS}/${name}-${page.viewportSize()?.width ?? 0}.png`, fullPage: true, animations: "disabled", caret: "hide" });
}

/** Each grid row is filled: the column spans of every row add up to the column count. */
async function gridIsFull(page: Page): Promise<void> {
  const rows = await page.locator(".mon-grid").evaluate((grid) => {
    const cols = getComputedStyle(grid).gridTemplateColumns.split(" ").length;
    const byTop = new Map<number, number>();
    for (const child of Array.from(grid.children)) {
      const r = child.getBoundingClientRect();
      const top = Math.round(r.top);
      byTop.set(top, (byTop.get(top) ?? 0) + Math.round((r.width / grid.getBoundingClientRect().width) * cols));
    }
    return { cols, widths: [...byTop.values()] };
  });
  for (const w of rows.widths) expect(w).toBe(rows.cols);
}

for (const scheme of ["amber", "paper"]) {
  test(`monitor live: stream, full grid, filters, pause (${scheme})`, async ({ page }) => {
    const problems = watchConsole(page);
    await open(page, scheme);
    await page.goto("/app/monitor/demo");

    await expect(page.getByTestId("monitor-live")).toHaveAttribute("data-transport", "stream");
    await expect(page.getByTestId("running-card").first()).toBeVisible();
    await expect(page.getByTestId("cycle-stage")).toHaveCount(5);
    await expect(page.getByTestId("feed-row").first()).toBeVisible();
    await gridIsFull(page);
    await noHorizontalOverflow(page);
    await shot(page, `monitor-${scheme}`);

    const feed = page.getByRole("region", { name: /aliran aktivitas/i });
    await feed.getByRole("button", { name: "RISIKO" }).click();
    await expect(feed.getByRole("button", { name: "RISIKO" })).toHaveAttribute("aria-pressed", "true");
    for (const kind of await feed.getByTestId("feed-row").evaluateAll((rows) => rows.map((r) => (r as HTMLElement).dataset.kind))) expect(kind).toBe("risk");
    await feed.getByTestId("feed-pause").click();
    await expect(feed.getByTestId("feed-pause")).toContainText("LANJUT");
    await noHorizontalOverflow(page);
    expect(problems).toEqual([]);
  });
}

test("monitor: stopped daemon keeps the schedule", async ({ page }) => {
  await open(page);
  await page.goto("/app/monitor/spot-live");
  await expect(page.getByText(/Daemon tidak berjalan/)).toBeVisible();
  await expect(page.getByTestId("schedule-row").first()).toBeVisible();
  await gridIsFull(page);
  await noHorizontalOverflow(page);
});
