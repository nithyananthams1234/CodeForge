import { chromium } from "@playwright/test";
import {
  mkdirSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { resolve } from "node:path";

const timestamp = new Date().toISOString().replace(/[:.]/g, "-");
const outputDir = resolve("..", "artifacts", "demo", `ui-walkthrough-${timestamp}`);
mkdirSync(outputDir, { recursive: true });

const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({
  viewport: { width: 1440, height: 1000 },
  recordVideo: { dir: outputDir, size: { width: 1440, height: 1000 } },
});
const page = await context.newPage();

await page.route("http://127.0.0.1:8001/**", async (route) => {
  const request = route.request();
  const url = new URL(request.url());
  const headers = {
    "access-control-allow-origin": "http://localhost:5173",
    "access-control-allow-headers": "content-type",
    "access-control-allow-methods": "GET, POST, DELETE, OPTIONS",
  };
  if (request.method() === "OPTIONS") {
    await route.fulfill({ status: 204, headers });
    return;
  }
  if (url.pathname === "/api/health") {
    await route.fulfill({
      status: 200,
      headers,
      json: {
        success: true,
        authentication_required: false,
        docker_ready: true,
        docker_engine_available: true,
        ai_configured: true,
      },
    });
    return;
  }
  await route.fulfill({
    status: 200,
    headers,
    json: { success: true, mock: true },
  });
});

await page.goto("http://localhost:5173/");
await page.waitForTimeout(1000);
await page.screenshot({ path: resolve(outputDir, "01-dashboard.png"), fullPage: true });
await page.getByRole("button", { name: /Repositories/ }).first().click();
await page.waitForTimeout(500);
await page.screenshot({ path: resolve(outputDir, "02-repositories.png"), fullPage: true });

const video = page.video();
await context.close();
const videoPath = resolve(outputDir, "codeforge-ui-walkthrough.webm");
await video.saveAs(videoPath);
const videoBytes = statSync(videoPath).size;
const report = {
  kind: "UI walkthrough",
  liveAI: false,
  mockedAPI: true,
  successClaim: false,
  timestamp,
  outputDir,
  video: videoPath,
  videoBytes,
  screenshots: [
    resolve(outputDir, "01-dashboard.png"),
    resolve(outputDir, "02-repositories.png"),
  ],
};
writeFileSync(
  resolve(outputDir, "walkthrough-report.json"),
  JSON.stringify(report, null, 2) + "\n",
);
await browser.close();
