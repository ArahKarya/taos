import { defineConfig, devices } from "@playwright/test";

/**
 * Runs the SPA against a REAL `taos dashboard` (no mocks). Start the server yourself, then:
 *   TAOS_REAL_URL=http://127.0.0.1:18787 pnpm exec playwright test -c playwright.real.config.ts
 * Env: TAOS_REAL_DAEMON=up|down (which daemon state to expect), TAOS_REAL_AUTH=tailnet|token,
 * TAOS_REAL_TOKEN=<dashboard.token> for token mode.
 */
export default defineConfig({
  testDir: "tests/real",
  timeout: 60_000,
  workers: 1,
  reporter: [["list"]],
  // Dark system preference = the default amber scheme for the screenshots.
  use: { baseURL: process.env.TAOS_REAL_URL ?? "http://127.0.0.1:18787", trace: "retain-on-failure", colorScheme: "dark" },
  projects: [
    { name: "desktop", use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } },
    { name: "mobile", use: { ...devices["Pixel 7"], viewport: { width: 375, height: 812 } } },
    { name: "tablet", use: { ...devices["Desktop Chrome"], viewport: { width: 768, height: 1024 } } },
    { name: "wide", use: { ...devices["Desktop Chrome"], viewport: { width: 1920, height: 1080 } } },
  ],
});
