import { defineConfig, devices } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const liveE2E = process.env.CODEFORGE_LIVE_E2E === "1";
const frontendPort = process.env.CODEFORGE_LIVE_FRONTEND_PORT
  || (liveE2E ? "5174" : "5173");
const projectRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const demoDirectory = liveE2E
  ? resolve(
    projectRoot,
    "artifacts",
    "demo",
    new Date().toISOString().replace(/[:.]/g, "-"),
  )
  : null;

if (demoDirectory) mkdirSync(demoDirectory, { recursive: true });

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  reporter: liveE2E
    ? [
      ["list"],
      ["json", { outputFile: resolve(demoDirectory, "playwright-report.json") }],
    ]
    : "list",
  outputDir: demoDirectory ? resolve(demoDirectory, "test-output") : undefined,
  use: {
    ...devices["Desktop Chrome"],
    baseURL: `http://localhost:${frontendPort}`,
    video: liveE2E ? "on" : "off",
    trace: liveE2E ? "on" : "retain-on-failure",
  },
  webServer: {
    command: `npm run dev -- ${liveE2E ? "--bypass-lock " : ""}--host localhost --port ${frontendPort} --strictPort`,
    url: `http://localhost:${frontendPort}`,
    env: liveE2E
      ? { VITE_API_URL: process.env.CODEFORGE_LIVE_API_URL || "http://127.0.0.1:8001" }
      : {},
    reuseExistingServer: !liveE2E && !process.env.CI,
    timeout: 60_000,
  },
});
