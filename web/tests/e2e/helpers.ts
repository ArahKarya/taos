import { expect, type Page } from "@playwright/test";

export const TOKEN = "demo-token-not-a-secret";

/** Collects console errors and CSP violations; the expected 401 on the first /session is ignored. */
export function watchConsole(page: Page): string[] {
  const problems: string[] = [];
  page.on("console", (m) => {
    const text = m.text();
    if (m.type() !== "error" && !/Content Security Policy/i.test(text)) return;
    if (/status of 401/.test(text)) return;
    problems.push(`${m.type()}: ${text}`);
  });
  page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
  return problems;
}

export const ORIGIN = "http://localhost:4317";

export async function setScenario(page: Page, scenario: string): Promise<void> {
  await page.context().addCookies([{ name: "taos_mock", value: scenario, url: ORIGIN }]);
}

export async function setAuth(page: Page, auth: "tailnet" | "token"): Promise<void> {
  await page.context().addCookies([{ name: "taos_auth", value: auth, url: ORIGIN }]);
}

/** Tailnet mode (default): opening the app goes straight to the overview. */
export async function open(page: Page, scheme?: string): Promise<void> {
  // The mock keeps U3 action state in memory (kill, audit rows): start every test from scratch.
  await page.request.post(`${ORIGIN}/api/v1/__mock/reset`, { data: {} });
  await page.goto("/app/");
  if (scheme) {
    await page.evaluate((sc) => localStorage.setItem("taos.ui.prefs", JSON.stringify({ scheme: sc })), scheme);
    await page.reload();
  }
  await expect(page.getByRole("heading", { name: /perlu perhatian/i })).toBeVisible();
}

/** Token mode: the login screen first. */
export async function login(page: Page, scheme?: string): Promise<void> {
  await setAuth(page, "token");
  await page.goto("/app/");
  if (scheme) {
    await page.evaluate((sc) => localStorage.setItem("taos.ui.prefs", JSON.stringify({ scheme: sc })), scheme);
    await page.reload();
  }
  const input = page.getByLabel("token dashboard");
  await expect(input).toBeVisible();
  await input.fill(TOKEN);
  await input.press("Enter");
  await expect(page.getByRole("heading", { name: /perlu perhatian/i })).toBeVisible();
}

export async function noHorizontalOverflow(page: Page): Promise<void> {
  // Mobile emulation widens the layout viewport to fit wide content, so compare with the
  // device's own width, not window.innerWidth.
  const device = page.viewportSize()?.width ?? Number.POSITIVE_INFINITY;
  const { scroll, inner } = await page.evaluate(() => ({ scroll: document.documentElement.scrollWidth, inner: window.innerWidth }));
  const width = Math.min(device, inner);
  expect(scroll, "page must not scroll sideways").toBeLessThanOrEqual(width);
}
