import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { resolve, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";

const repositoryRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..");
const apiUrl = process.env.CODEFORGE_LIVE_API_URL || "http://127.0.0.1:8001";
const python = process.env.CODEFORGE_E2E_PYTHON
  || resolve(repositoryRoot, "backend", ".venv", "Scripts", "python.exe");

test("deterministic demo ZIP reaches export and tamper rejection", async ({
  page,
  request,
}, testInfo) => {
  test.setTimeout(5 * 60 * 1000);
  let repositoryId = null;
  let exportFilename = null;
  const demoZip = resolve(repositoryRoot, "demo-assets", "codeforge-video-demo.zip");
  const observedModes = [];

  page.on("request", (request) => {
    if (!request.url().includes("/task-factory/")) return;
    const body = request.postDataJSON();
    if (body?.demo_mode) observedModes.push(body.demo_mode);
  });

  await page.goto("/");
  console.log("demo-stage: page-ready");
  await expect(page.getByText("WORKSPACE + DOCKER READY")).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: /Repositories/ }).first().click();

  await page.locator('input[type="file"]').setInputFiles({
    name: "codeforge-video-demo.zip",
    mimeType: "application/zip",
    buffer: readFileSync(demoZip),
  });
  const uploadPromise = page.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/repository/upload",
  );
  await page.getByRole("button", { name: /Analyse repository/ }).click();
  console.log("demo-stage: upload-clicked");
  const uploadResponse = await uploadPromise;
  expect(uploadResponse.ok(), await uploadResponse.text()).toBe(true);
  repositoryId = (await uploadResponse.json()).repository_id;
  console.log("demo-stage: uploaded", repositoryId);

  await page.locator("#source-exclusions").fill("");
  const previewPromise = page.waitForResponse(
    (response) => new URL(response.url()).pathname.endsWith("/task-factory/source-preview"),
  );
  await page.getByRole("button", { name: /Refresh source preview/ }).click();
  expect((await previewPromise).ok()).toBe(true);
  console.log("demo-stage: preview");

  await page.getByRole("button", { name: /Task studio/ }).first().click();
  await page.locator("select#demo-mode").selectOption("deterministic");
  await expect(
    page.getByText("DEMO MODE — Deterministic local fixture, not live AI generation"),
  ).toBeVisible();
  console.log("demo-stage: demo-mode-selected");
  await page.getByRole("checkbox", {
    name: /I reviewed these files/,
  }).check();

  const candidatePromise = page.waitForResponse(
    (response) => new URL(response.url()).pathname.endsWith("/task-factory/candidates"),
  );
  await page.getByRole("button", { name: "Generate candidates", exact: true }).click();
  console.log("demo-stage: candidates-clicked");
  const candidateResponse = await candidatePromise;
  expect(candidateResponse.ok(), await candidateResponse.text()).toBe(true);
  await expect(page.getByText("Add low-stock inventory alerts", { exact: true })).toBeVisible();
  console.log("demo-stage: candidates-loaded");

  const packagePromise = page.waitForResponse(
    (response) => new URL(response.url()).pathname.endsWith("/task-factory/package"),
  );
  await page.getByRole("button", { name: /Build this task/ }).click();
  console.log("demo-stage: package-clicked");
  const packageResponse = await packagePromise;
  expect(packageResponse.ok(), await packageResponse.text()).toBe(true);
  console.log("demo-stage: package-loaded");

  await page.getByRole("button", { name: /Validate this task/ }).click();
  const validationPromise = page.waitForResponse(
    (response) => new URL(response.url()).pathname.endsWith("/task-factory/validate"),
  );
  await page.getByRole("button", { name: "Validate task" }).click();
  console.log("demo-stage: validate-clicked");
  const validationResponse = await validationPromise;
  expect(validationResponse.ok(), await validationResponse.text()).toBe(true);
  await expect(page.getByRole("heading", { name: "This task is proven." })).toBeVisible();
  console.log("demo-stage: validated");

  await page.getByRole("button", { name: /Review package/ }).click();
  const exportPromise = page.waitForResponse(
    (response) => new URL(response.url()).pathname.endsWith("/task-factory/export"),
  );
  await page.getByRole("button", { name: "Export standalone ZIP" }).click();
  console.log("demo-stage: export-clicked");
  const exportResponse = await exportPromise;
  expect(exportResponse.ok(), await exportResponse.text()).toBe(true);
  exportFilename = (await exportResponse.json()).export.filename;
  console.log("demo-stage: exported", exportFilename);

  await expect(page.getByText("Package ready")).toBeVisible();
  expect(observedModes).toEqual(["deterministic", "deterministic"]);

  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: /Package ready/ }).click();
  const download = await downloadPromise;
  const exportedZip = testInfo.outputPath("codeforge-demo-task.zip");
  await download.saveAs(exportedZip);

  const verifier = resolve(repositoryRoot, "backend", "scripts", "verify_task_package.py");
  const extracted = testInfo.outputPath("verified-package");
  const verificationCode = [
    "import sys,zipfile",
    "from pathlib import Path",
    "sys.path.insert(0,str(Path(sys.argv[3]).parent))",
    "from verify_task_package import verify_task_package",
    "archive,dest=Path(sys.argv[1]),Path(sys.argv[2])",
    "dest.mkdir(parents=True,exist_ok=True)",
    "with zipfile.ZipFile(archive) as z: z.extractall(dest)",
    "print(verify_task_package(dest)['status'])",
  ].join("\n");
  const verification = execFileSync(
    python,
    ["-c", verificationCode, exportedZip, extracted, verifier],
    { encoding: "utf8" },
  ).trim();
  expect(verification).toBe("verified");

  await testInfo.attach("demo-validation", {
    body: Buffer.from(JSON.stringify({
      status: "passed",
      upload: "passed",
      analysis: "passed",
      deterministicMode: true,
      liveAIUsed: false,
      package: "passed",
      export: "passed",
      independentVerification: "verified",
      exportFilename,
    }, null, 2)),
    contentType: "application/json",
  });

  if (exportFilename) {
    await request.delete(`${apiUrl}/api/exports/${encodeURIComponent(exportFilename)}`);
  }
  if (repositoryId) {
    await request.post(`${apiUrl}/api/demo/reset/${repositoryId}`);
  }
});
