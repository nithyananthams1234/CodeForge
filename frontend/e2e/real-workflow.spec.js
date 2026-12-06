import { execFileSync } from "node:child_process";
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";
import { expect, test } from "@playwright/test";

const enabled = process.env.CODEFORGE_LIVE_E2E === "1";
const apiUrl = process.env.CODEFORGE_LIVE_API_URL || "http://127.0.0.1:8001";
const python = process.env.CODEFORGE_E2E_PYTHON || "python";
const repositoryRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
let liveRepositoryId = null;
let liveExportFilename = null;

test.skip(
  !enabled,
  "Set CODEFORGE_LIVE_E2E=1 to run the real OpenRouter and Docker workflow.",
);

test.afterEach(async ({ request, context, page }, testInfo) => {
  try {
    if (liveExportFilename) {
      const response = await request.delete(
        `${apiUrl}/api/exports/${encodeURIComponent(liveExportFilename)}`,
      );
      expect(response.ok(), "remove the live-test export").toBe(true);
      liveExportFilename = null;
    }
    if (liveRepositoryId) {
      const response = await request.delete(
        `${apiUrl}/api/repository/${encodeURIComponent(liveRepositoryId)}`,
      );
      expect(response.ok(), "remove the live-test repository").toBe(true);
      liveRepositoryId = null;
    }
  } finally {
    if (enabled) {
      const video = page.video();
      expect(video, "live Playwright video recording is enabled").not.toBeNull();
      await context.close();
      const timestamp = new Date().toISOString().replace(/[:.]/g, "-");
      const videoPath = testInfo.outputPath(
        `codeforge-live-workflow-${timestamp}.webm`,
      );
      await video.saveAs(videoPath);
      const videoBytes = statSync(videoPath).size;
      expect(videoBytes, `non-empty WebM recording at ${videoPath}`).toBeGreaterThan(0);
      appendFileSync(
        testInfo.outputPath("live-workflow.log"),
        `${JSON.stringify({
          stage: "recording-finalized",
          video: videoPath,
          bytes: videoBytes,
          testStatus: testInfo.status,
        })}\n`,
      );
      const tracePath = testInfo.outputPath("trace.zip");
      const screenshotPaths = [
        "01-upload-analysis.png",
        "02-preview-consent.png",
        "03-candidates.png",
        "04-task-package.png",
        "05-docker-validation.png",
        "06-export.png",
      ]
        .map((filename) => testInfo.outputPath(filename))
        .filter((path) => existsSync(path));
      writeFileSync(
        testInfo.outputPath("playwright-run-report.json"),
        JSON.stringify(
          {
            title: testInfo.title,
            status: testInfo.status,
            expectedStatus: testInfo.expectedStatus,
            durationMs: testInfo.duration,
            errors: testInfo.errors.map((error) => ({
              message: error.message,
              location: error.location,
            })),
            artifacts: {
              video: videoPath,
              workflowLog: testInfo.outputPath("live-workflow.log"),
              trace: existsSync(tracePath) ? tracePath : null,
              screenshots: screenshotPaths,
            },
          },
          null,
          2,
        ),
      );
    }
  }
});

test("real ZIP-to-validated-export workflow with independent integrity checks", async ({
  page,
}, testInfo) => {
  test.setTimeout(20 * 60 * 1000);
  const logPath = testInfo.outputPath("live-workflow.log");
  mkdirSync(dirname(logPath), { recursive: true });
  const logStage = (stage, details = {}) => appendFileSync(
    logPath,
    `${JSON.stringify({ timestamp: new Date().toISOString(), stage, ...details })}\n`,
  );
  const captureScreenshot = async (stage) => {
    const screenshotPath = testInfo.outputPath(`${stage}.png`);
    await page.screenshot({ path: screenshotPath, fullPage: true });
    logStage("screenshot", { stage, path: screenshotPath });
  };

  const healthResponse = await page.request.get(`${apiUrl}/api/health`);
  expect(healthResponse.status(), await healthResponse.text()).toBe(200);
  const health = await healthResponse.json();
  expect(health.ai_configured, "backend OpenRouter SDK and key").toBe(true);
  expect(health.docker_ready, "Docker engine and all runner images").toBe(true);
  expect(health.authentication_required, "local test API mode").toBe(false);
  expect(
    health.ai_generation_limits?.candidate_max_tokens,
    "candidate generation output budget",
  ).toBeGreaterThanOrEqual(18_000);
  logStage("health", {
    aiConfigured: health.ai_configured,
    dockerReady: health.docker_ready,
    authenticationRequired: health.authentication_required,
  });

  const sourceZip = testInfo.outputPath("live-source.zip");
  execFileSync(
    python,
    [
      "-c",
      [
        "import sys, zipfile",
        "with zipfile.ZipFile(sys.argv[1], 'w', zipfile.ZIP_DEFLATED) as archive:",
        "    archive.writestr('calculator.py', 'def add(left, right):\\n    return left + right\\n\\ndef subtract(left, right):\\n    return left - right\\n')",
        "    archive.writestr('test_calculator.py', 'import unittest\\nfrom calculator import add, subtract\\n\\nclass CalculatorTests(unittest.TestCase):\\n    def test_add(self): self.assertEqual(add(2, 3), 5)\\n    def test_subtract(self): self.assertEqual(subtract(5, 2), 3)\\n')",
        "    archive.writestr('excluded.py', 'DO_NOT_SEND_LIVE_E2E_EXCLUDED_SOURCE')",
      ].join("\n"),
      sourceZip,
    ],
    { stdio: "pipe" },
  );

  const observed = { candidates: null, taskPackage: null };
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (!url.pathname.endsWith("/task-factory/candidates")
      && !url.pathname.endsWith("/task-factory/package")) return;
    const body = request.postDataJSON();
    if (url.pathname.endsWith("/task-factory/candidates")) {
      observed.candidates = body;
    } else {
      observed.taskPackage = body;
    }
  });

  await page.goto("/");
  await expect(page.getByText("WORKSPACE + DOCKER READY")).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: /Repositories/ }).first().click();
  await expect(page.getByRole("heading", { name: "Start with the code." })).toBeVisible();
  await page.locator('input[type="file"]').setInputFiles({
    name: "live-source.zip",
    mimeType: "application/zip",
    buffer: readFileSync(sourceZip),
  });
  const uploadResponsePromise = page.waitForResponse((response) =>
    new URL(response.url()).pathname === "/api/repository/upload",
  );
  await page.getByRole("button", { name: /Analyse repository/ }).click();
  const uploadResponse = await uploadResponsePromise;
  expect(uploadResponse.ok(), await uploadResponse.text()).toBe(true);
  liveRepositoryId = (await uploadResponse.json()).repository_id;
  logStage("upload-and-analysis", {
    status: uploadResponse.status(),
    repositoryId: liveRepositoryId,
  });
  await expect(page.getByText("live-source.zip", { exact: true })).toBeVisible();
  await captureScreenshot("01-upload-analysis");

  await page.locator("#source-exclusions").fill("excluded.py");
  const previewResponsePromise = page.waitForResponse(
    (response) => new URL(response.url()).pathname.endsWith("/task-factory/source-preview")
      && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: /Refresh source preview/ }).click();
  const previewResponse = await previewResponsePromise;
  expect(previewResponse.ok(), await previewResponse.text()).toBe(true);
  const preview = await previewResponse.json();
  expect(preview.files.map((file) => file.path)).not.toContain("excluded.py");
  expect(preview.omitted_files).toContainEqual({
    path: "excluded.py",
    category: "user_exclusion",
  });
  expect(JSON.stringify(preview)).not.toContain("DO_NOT_SEND_LIVE_E2E_EXCLUDED_SOURCE");
  await page.locator(".source-omissions summary").click();
  await expect(
    page.locator(".source-omissions").getByText("excluded.py", { exact: true }),
  ).toBeVisible();
  const previewText = await page.locator(".source-preview-list").innerText();
  expect(previewText).not.toContain("DO_NOT_SEND_LIVE_E2E_EXCLUDED_SOURCE");
  await page.getByRole("checkbox", {
    name: /I reviewed these files and consent/,
  }).check();
  logStage("source-preview-consent", {
    excludedPath: "excluded.py",
    omittedFiles: preview.omitted_files,
    consentGiven: true,
  });
  await captureScreenshot("02-preview-consent");
  const candidatesResponsePromise = page.waitForResponse(
    (response) => new URL(response.url()).pathname.endsWith("/task-factory/candidates")
      && response.request().method() === "POST",
    { timeout: 8 * 60 * 1000 },
  );
  await page.getByRole("button", { name: "Generate candidates", exact: true }).click();
  const candidatesResponse = await candidatesResponsePromise;
  const candidatesBody = await candidatesResponse.text();
  logStage("candidate-generation-response", {
    status: candidatesResponse.status(),
    body: candidatesBody,
  });
  expect(candidatesResponse.ok(), candidatesBody).toBe(true);
  const candidatesPayload = JSON.parse(candidatesBody);
  expect(candidatesPayload.candidates).toHaveLength(5);
  logStage("candidate-generation", {
    candidateCount: candidatesPayload.candidates.length,
  });
  await captureScreenshot("03-candidates");
  const buildTaskButton = page.getByRole("button", { name: /Build this task/ }).first();
  await expect(buildTaskButton).toBeVisible();

  const packageResponsePromise = page.waitForResponse(
    (response) => new URL(response.url()).pathname.endsWith("/task-factory/package")
      && response.request().method() === "POST",
    { timeout: 8 * 60 * 1000 },
  );
  await buildTaskButton.click();
  const packageResponse = await packageResponsePromise;
  const packageBody = await packageResponse.text();
  logStage("task-package-response", {
    status: packageResponse.status(),
    body: packageBody,
  });
  expect(packageResponse.ok(), packageBody).toBe(true);
  const generatedPackageResponse = JSON.parse(packageBody);
  expect(generatedPackageResponse.task_package.schema_version).toBe("codeforge.task.v1");
  logStage("task-package-generated", {
    schemaVersion: generatedPackageResponse.task_package.schema_version,
  });
  await expect(page.getByRole("button", { name: /Validate this task/ })).toBeVisible({
    timeout: 10_000,
  });
  await captureScreenshot("04-task-package");
  await page.getByRole("button", { name: /Validate this task/ }).click();
  const validationResponsePromise = page.waitForResponse(
    (response) => new URL(response.url()).pathname.endsWith("/task-factory/validate")
      && response.request().method() === "POST",
    { timeout: 8 * 60 * 1000 },
  );
  await page.getByRole("button", { name: "Validate task" }).click();
  const validationResponse = await validationResponsePromise;
  const validationBody = await validationResponse.text();
  logStage("docker-validation-response", {
    status: validationResponse.status(),
    body: validationBody,
  });
  expect(validationResponse.ok(), validationBody).toBe(true);
  const validationReport = JSON.parse(validationBody);
  logStage("docker-validation-proof", validationReport);
  expect(
    validationReport.status,
    JSON.stringify(validationReport.checks, null, 2),
  ).toBe("passed");
  await expect(page.getByRole("heading", { name: "This task is proven." })).toBeVisible({
    timeout: 10_000,
  });
  await captureScreenshot("05-docker-validation");

  await page.getByRole("button", { name: /Review package/ }).click();
  const exportResponsePromise = page.waitForResponse((response) =>
    new URL(response.url()).pathname.endsWith("/task-factory/export")
      && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Export standalone ZIP" }).click();
  const exportResponse = await exportResponsePromise;
  const exportBody = await exportResponse.text();
  logStage("export-response", { status: exportResponse.status(), body: exportBody });
  expect(exportResponse.ok(), exportBody).toBe(true);
  liveExportFilename = JSON.parse(exportBody).export.filename;
  await expect(page.getByText("Package ready")).toBeVisible();
  logStage("approved-export", { filename: liveExportFilename });
  await captureScreenshot("06-export");
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: /Package ready/ }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toMatch(/\.zip$/i);

  expect(observed.candidates?.source_consent).toBe(true);
  expect(observed.candidates?.excluded_paths).toContain("excluded.py");
  expect(JSON.stringify(observed.candidates)).not.toContain(
    "DO_NOT_SEND_LIVE_E2E_EXCLUDED_SOURCE",
  );
  expect(observed.taskPackage?.source_consent).toBe(true);
  expect(observed.taskPackage?.excluded_paths).toContain("excluded.py");
  expect(JSON.stringify(observed.taskPackage)).not.toContain(
    "DO_NOT_SEND_LIVE_E2E_EXCLUDED_SOURCE",
  );

  const exportedZip = testInfo.outputPath("validated-task.zip");
  await download.saveAs(exportedZip);
  const extractedPackage = testInfo.outputPath("extracted-package");
  const verifier = resolve(repositoryRoot, "backend", "scripts", "verify_task_package.py");
  const verificationScript = [
    "import sys, zipfile",
    "from pathlib import Path",
    "sys.path.insert(0, str(Path(sys.argv[3]).parent))",
    "from verify_task_package import verify_task_package",
    "archive_path, destination = Path(sys.argv[1]), Path(sys.argv[2])",
    "destination.mkdir(parents=True, exist_ok=True)",
    "with zipfile.ZipFile(archive_path) as archive:",
    "    for item in archive.infolist():",
    "        target = (destination / item.filename).resolve()",
    "        target.relative_to(destination.resolve())",
    "    if archive.testzip() is not None: raise ValueError('ZIP CRC check failed')",
    "    archive.extractall(destination)",
    "print(verify_task_package(destination)['status'])",
  ].join("\n");
  const verification = execFileSync(
    python,
    ["-c", verificationScript, exportedZip, extractedPackage, verifier],
    { encoding: "utf8", stdio: "pipe" },
  );
  logStage("independent-verification", { output: verification.trim() });
  expect(verification.trim()).toBe("verified");

  const tamperScript = [
    "import json, sys",
    "from pathlib import Path",
    "sys.path.insert(0, str(Path(sys.argv[2]).parent))",
    "from verify_task_package import verify_task_package",
    "root = Path(sys.argv[1])",
    "manifest = json.loads((root / 'environment/source_manifest.json').read_text(encoding='utf-8'))",
    "source_path = next(iter(manifest['packaged_file_sha256']))",
    "target = root / 'starting_repository' / source_path",
    "target.write_bytes(target.read_bytes() + b'\\n# tampered\\n')",
    "try:",
    "    verify_task_package(root)",
    "except ValueError:",
    "    print('tamper rejected')",
    "else:",
    "    raise SystemExit('tampered package unexpectedly verified')",
  ].join("\n");
  const tamperResult = execFileSync(
    python,
    ["-c", tamperScript, extractedPackage, verifier],
    { encoding: "utf8", stdio: "pipe" },
  );
  logStage("tamper-rejection", { output: tamperResult.trim() });
  expect(tamperResult.trim()).toBe("tamper rejected");
});
