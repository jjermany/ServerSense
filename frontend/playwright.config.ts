import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  forbidOnly: Boolean(process.env.CI),
  // First-run setup can happen only once per installation, so a retry inside Playwright
  // always fails. scripts/run-e2e.mjs retries with a fresh container instead.
  retries: 0,
  // A normal run takes about 12 seconds; leave room for a slow shared CI runner.
  timeout: 180_000,
  expect: { timeout: 15_000 },
  reporter: process.env.CI ? [["github"], ["list"]] : "list",
  use: {
    baseURL: process.env.SERVERSENSE_E2E_BASE_URL,
    screenshot: "only-on-failure",
    // Fail at the stalled step instead of using up the whole test timeout.
    actionTimeout: 20_000,
    navigationTimeout: 30_000,
    trace: "retain-on-failure",
    ...devices["Desktop Chrome"],
  },
});
