import { defineConfig } from "@playwright/test";

/**
 * One run in one order against the running demo (`make console-e2e`): every test goes on where the
 * one before it stopped, so nothing is repeated and nothing runs beside it. No trace, no video, no
 * HAR and no stored browser state: all of them would hold the session cookie.
 */
export default defineConfig({
  testDir: "./tests",
  outputDir: "/tmp/results", // gone with the container: a page kept after a fault may hold anything
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: true,
  timeout: 240_000,
  expect: { timeout: 20_000 },
  reporter: [["list"]],
  use: { trace: "off", video: "off", screenshot: "off" },
});
