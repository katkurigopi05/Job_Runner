import { defineConfig, devices } from "@playwright/test";

const WEB_URL = process.env.LIVE_E2E_WEB_URL ?? "http://127.0.0.1:3101";

/**
 * Playwright configuration for the real-stack live interview E2E test.
 * Never starts mock servers; expects the real API (port 8100) and real
 * dashboard (port 3101) to be running already, and runs only when LIVE_E2E=1.
 */
export default defineConfig({
  testDir: "./e2e",
  testMatch: /interview-live-real\.spec\.ts/,
  outputDir: `test-results/real-e2e-${Date.now()}-${process.pid}`,
  timeout: 150_000,
  expect: {
    timeout: 30_000,
  },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: {
    baseURL: WEB_URL,
    trace: "off",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium-real",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
});
