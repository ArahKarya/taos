import { defineConfig, devices } from "@playwright/test";

const PORT = 4317;

/**
 * E2E runs against the production bundle (`vite build` output, the files committed for the Pi)
 * served by `vite preview` with the mock API middleware and the production CSP header.
 */
export default defineConfig({
  testDir: "tests/e2e",
  timeout: 45_000,
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: { baseURL: `http://localhost:${PORT}`, trace: "retain-on-failure" },
  webServer: {
    command: `pnpm build && TAOS_MOCK=1 pnpm exec vite preview --port ${PORT} --strictPort`,
    url: `http://localhost:${PORT}/app/`,
    reuseExistingServer: !process.env.CI,
    timeout: 180_000,
  },
  projects: [
    { name: "desktop", testMatch: /(smoke|u2|u3|q1|a1|monitor|u45-[a-z]+)\.spec\.ts/, use: { ...devices["Desktop Chrome"], viewport: { width: 1280, height: 800 } } },
    { name: "mobile", testMatch: /(smoke|u2|u3|q1|a1|monitor|u45-[a-z]+)\.spec\.ts/, use: { ...devices["Pixel 7"], viewport: { width: 375, height: 812 } } },
    { name: "tablet", testMatch: /(u[23]|q1|a1|monitor|u45-[a-z]+)\.spec\.ts/, use: { ...devices["Desktop Chrome"], viewport: { width: 768, height: 1024 } } },
    { name: "wide", testMatch: /(u[23]|q1|a1|monitor|u45-[a-z]+)\.spec\.ts/, use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } } },
    { name: "xwide", testMatch: /(u[23]|q1|a1|monitor|u45-[a-z]+)\.spec\.ts/, use: { ...devices["Desktop Chrome"], viewport: { width: 1920, height: 1080 } } },
    { name: "screens", testMatch: /screens(-u[23]|-u45)?\.spec\.ts/, use: { ...devices["Desktop Chrome"] } },
  ],
});
