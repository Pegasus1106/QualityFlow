import { defineConfig } from "@playwright/test";

// Runs against a running stack (make dev-core && make seed-demo). Not started automatically.
export default defineConfig({
  testDir: "e2e",
  timeout: 60_000,
  retries: 0,
  use: { baseURL: process.env.QF_WEB_URL ?? "http://127.0.0.1:5173", trace: "retain-on-failure" },
  reporter: [["list"], ["json", { outputFile: "test-results/e2e.json" }]],
});
