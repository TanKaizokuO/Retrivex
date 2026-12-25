import { defineConfig, devices } from "@playwright/test";

/**
 * The smoke test of a running stack (`make e2e` starts a fresh one). It is not part of
 * `pnpm test` or `make check`.
 */
export default defineConfig({
  testDir: "./e2e",
  workers: 1,
  timeout: 90_000,
  expect: { timeout: 20_000 },
  reporter: "list",
  outputDir: "test-results",
  use: {
    baseURL: process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:3000",
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: {
        ...devices["Desktop Chrome"],
        // An installed browser (`chrome`) instead of Playwright's own build.
        channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
      },
    },
  ],
});
