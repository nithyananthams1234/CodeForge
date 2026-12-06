import { expect, test } from "@playwright/test";

const repositoryId = "9c93ae95-a20c-4c79-8f91-29b8f1403f50";
const taskPackage = {
  schema_version: "codeforge.task.v1",
  task_id: "8a379971-7856-4f2b-9f4f-4e1590fb7fea",
  repository: {
    version: "snapshot:sha256:0123456789abcdef",
    snapshot_sha256: "0123456789abcdef".repeat(4),
    project_root: ".",
    language: "python",
  },
  runtime: {
    language: "python",
    version: "3.12",
    framework: "pytest",
    project_root: ".",
  },
  task: {
    title: "Add bounded retry behavior",
    summary: "Retry transient requests with a finite attempt limit.",
    difficulty: "Easy",
    requirements: ["Retry only transient failures."],
    acceptance_criteria: ["The retry count never exceeds the configured limit."],
    evidence: ["client.py"],
    distinctive_angle: "Retries preserve the original operation context.",
  },
  implementation: {
    affected_files: ["client.py"],
  },
  tests: {
    feature_files: ["test_feature.py"],
    regression_files: ["test_regression.py"],
  },
  reference_patch: "diff --git a/client.py b/client.py",
};

const candidate = {
  candidate_id: "candidate-retry",
  title: "Add bounded retry behavior",
  problem: "Transient request failures currently abort the operation.",
  why_here: "The HTTP client has a single request path.",
  difficulty: "Easy",
  evidence: ["client.py"],
  acceptance_criteria: ["Transient failures are retried at most three times."],
  distinctive_angle: "Retries preserve the original operation context.",
};

const validationReport = {
  status: "passed",
  score: 100,
  passed_checks: 6,
  total_checks: 6,
  repository: { version: taskPackage.repository.version },
  checks: [
    {
      id: "feature-detects-missing-behavior",
      label: "Feature tests fail on the untouched starting version",
      status: "passed",
      passed: true,
      explanation: "The new behavior was detected.",
    },
    {
      id: "reference-satisfies-feature-tests",
      label: "Reference implementation passes the feature tests",
      status: "passed",
      passed: true,
      explanation: "The reference implementation passed.",
    },
  ],
  warnings: [],
};

test("consent, task validation, and standalone export follow the full workflow", async ({ page }) => {
  const observed = {
    candidates: null,
    package: null,
    validation: null,
    exports: 0,
    downloads: 0,
  };

  await page.route("http://127.0.0.1:8001/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const corsHeaders = {
      "access-control-allow-origin": "http://localhost:5173",
      "access-control-allow-headers": "content-type",
      "access-control-allow-methods": "GET, POST, DELETE, OPTIONS",
    };

    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers: corsHeaders });
      return;
    }

    let response;
    if (url.pathname === "/api/health") {
      response = {
        success: true,
        authentication_required: false,
        docker_available: true,
        docker_engine_available: true,
        docker_ready: true,
        ai_configured: true,
      };
    } else if (url.pathname === "/api/repository/upload") {
      response = {
        success: true,
        repository_id: repositoryId,
        filename: "demo.zip",
        file_count: 2,
        languages: { Python: 2 },
      };
    } else if (url.pathname === `/api/repository/${repositoryId}/analyze`) {
      response = { success: true, analysis: { languages: ["Python"] } };
    } else if (url.pathname.endsWith("/task-factory/source-preview")) {
      response = {
        file_count: 1,
        max_characters_per_file: 5000,
        max_files: 20,
        files: [{ path: "client.py", preview: "def request(): pass" }],
        omitted_files: [],
      };
    } else if (url.pathname.endsWith("/task-factory/candidates")) {
      observed.candidates = request.postDataJSON();
      response = {
        candidates: [candidate],
        repository: {
          version: taskPackage.repository.version,
          snapshot_sha256: taskPackage.repository.snapshot_sha256,
        },
      };
    } else if (url.pathname.endsWith("/task-factory/package")) {
      observed.package = request.postDataJSON();
      response = {
        task_package: taskPackage,
        repository: taskPackage.repository,
      };
    } else if (url.pathname.endsWith("/task-factory/validate")) {
      observed.validation = request.postDataJSON();
      response = validationReport;
    } else if (url.pathname.endsWith("/task-factory/export")) {
      observed.exports += 1;
      response = {
        message: "Validated task package exported successfully.",
        export: {
          filename: "codeforge_task_retry.zip",
          file_size_bytes: 4096,
          omitted_path_count: 0,
        },
      };
    } else if (url.pathname.endsWith("/download")) {
      observed.downloads += 1;
      await route.fulfill({
        status: 200,
        headers: {
          ...corsHeaders,
          "content-type": "application/zip",
        },
        body: Buffer.from("mock-zip"),
      });
      return;
    } else {
      await route.fulfill({
        status: 404,
        headers: corsHeaders,
        json: { success: false, detail: "Not mocked." },
      });
      return;
    }

    await route.fulfill({ status: 200, headers: corsHeaders, json: response });
  });

  await page.goto("/");
  await page.getByRole("button", { name: /Repositories/ }).first().click();
  await expect(page.getByRole("heading", { name: "Start with the code." })).toBeVisible();
  await page.locator('input[type="file"]').setInputFiles({
    name: "demo.zip",
    mimeType: "application/zip",
    buffer: Buffer.from("mock zip"),
  });
  await page.getByRole("button", { name: /Analyse repository/ }).click();

  await expect(
    page.getByRole("button", { name: /Review & consent first/ }).first(),
  ).toBeDisabled();
  await page.getByRole("checkbox", {
    name: /I reviewed these files and consent/,
  }).check();
  const generateButton = page.getByRole("button", { name: /Generate candidates/ }).first();
  await expect(generateButton).toBeEnabled();
  await generateButton.click();

  await page.getByRole("button", { name: /Build this task/ }).click();
  await page.getByRole("button", { name: /Validate this task/ }).click();
  await page.getByRole("button", { name: "Validate task" }).click();
  await expect(page.getByRole("heading", { name: "This task is proven." })).toBeVisible();
  await expect(page.getByRole("button", { name: /Review package/ })).toBeVisible();
  await page.getByRole("button", { name: /Review package/ }).click();
  await expect(page.getByRole("button", { name: "Export standalone ZIP" })).toBeVisible();
  await page.getByRole("button", { name: "Export standalone ZIP" }).click();
  await expect(page.getByText("Package ready")).toBeVisible();

  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: /Package ready/ }).click();
  const download = await downloadPromise;

  expect(download.suggestedFilename()).toBe("codeforge_task_retry.zip");
  expect(observed.candidates.source_consent).toBe(true);
  expect(observed.package.source_consent).toBe(true);
  expect(observed.validation.task_package.task_id).toBe(taskPackage.task_id);
  expect(observed.exports).toBe(1);
  expect(observed.downloads).toBe(1);
});

test("pinned Git import feeds the source review and optional Harbor workflow", async ({ page }) => {
  const gitRepositoryId = "10eb1f84-65b4-4fd0-9666-7243e60653f4";
  const gitCommit = "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1";
  let cloneRequest;
  let harborExportRequest;
  let harborLintRequest;
  const gitTaskPackage = {
    ...taskPackage,
    repository: {
      ...taskPackage.repository,
      version: `git:${gitCommit}`,
      snapshot_sha256: "a".repeat(64),
    },
  };

  await page.route("http://127.0.0.1:8001/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const corsHeaders = {
      "access-control-allow-origin": "http://localhost:5173",
      "access-control-allow-headers": "content-type",
      "access-control-allow-methods": "GET, POST, DELETE, OPTIONS",
    };

    if (request.method() === "OPTIONS") {
      await route.fulfill({ status: 204, headers: corsHeaders });
      return;
    }

    let response;
    if (url.pathname === "/api/health") {
      response = {
        success: true,
        authentication_required: false,
        docker_available: true,
        docker_engine_available: true,
        docker_ready: true,
        ai_configured: true,
      };
    } else if (url.pathname === "/api/repository/clone") {
      cloneRequest = request.postDataJSON();
      response = {
        success: true,
        repository_id: gitRepositoryId,
        filename: "project",
        repository_url: "https://github.com/example/project.git",
        base_commit: gitCommit,
        repository: {
          version: `git:${gitCommit}`,
          snapshot_sha256: "a".repeat(64),
          project_root: ".",
          language: "python",
        },
      };
    } else if (url.pathname === `/api/repository/${gitRepositoryId}/analyze`) {
      response = {
        success: true,
        analysis: {
          total_files: 20,
          total_folders: 4,
          languages: { Python: 15 },
          project_types: ["Python"],
          important_files: ["pyproject.toml"],
          structure_note: "Showing all files.",
        },
      };
    } else if (url.pathname.endsWith("/task-factory/source-preview")) {
      response = {
        file_count: 1,
        max_characters_per_file: 5000,
        max_files: 20,
        files: [{ path: "src/project/core.py", preview: "class Example: pass" }],
        omitted_files: [],
      };
    } else if (url.pathname.endsWith("/task-factory/candidates")) {
      response = {
        candidates: [candidate],
        repository: gitTaskPackage.repository,
      };
    } else if (url.pathname.endsWith("/task-factory/package")) {
      response = {
        task_package: gitTaskPackage,
        repository: gitTaskPackage.repository,
      };
    } else if (url.pathname.endsWith("/task-factory/validate")) {
      response = validationReport;
    } else if (url.pathname.endsWith("/task-factory/export-harbor")) {
      harborExportRequest = request.postDataJSON();
      response = {
        message: "Validated Harbor task exported successfully.",
        export: {
          filename: "harbor_task.zip",
          file_size_bytes: 4096,
          base_commit: gitCommit,
          test_file_count: 15,
        },
      };
    } else if (url.pathname.endsWith("/task-factory/harbor-lint")) {
      harborLintRequest = request.postDataJSON();
      response = {
        status: "passed",
        exit_code: 0,
        command: "harbor lint --json",
        stdout: '{"status":"passed"}',
        stderr: "",
      };
    } else if (url.pathname.endsWith("/download")) {
      await route.fulfill({
        status: 200,
        headers: {
          ...corsHeaders,
          "content-type": "application/zip",
        },
        body: Buffer.from("mock-harbor-zip"),
      });
      return;
    } else {
      await route.fulfill({
        status: 404,
        headers: corsHeaders,
        json: { success: false, detail: "Not mocked." },
      });
      return;
    }

    await route.fulfill({ status: 200, headers: corsHeaders, json: response });
  });

  await page.goto("/");
  await page.getByRole("button", { name: /Repositories/ }).first().click();
  await expect(page.getByRole("heading", { name: "Start with the code." })).toBeVisible();
  await page.locator("#git-repository-url").fill("https://github.com/example/project");
  await page.locator("#git-base-commit").fill(gitCommit);
  await page.getByRole("button", { name: "Import pinned repository" }).click();

  await expect(page.getByRole("heading", { name: "Build from evidence." })).toBeVisible();
  await expect(page.getByText(`git:${gitCommit}`)).toBeVisible();
  expect(cloneRequest).toEqual({
    repository_url: "https://github.com/example/project",
    base_commit: gitCommit,
  });

  await page.getByRole("checkbox", {
    name: /I reviewed these files and consent/,
  }).check();
  await page.getByRole("button", { name: "Generate candidates", exact: true }).click();
  await page.getByRole("button", { name: /Build this task/ }).click();
  await page.getByRole("button", { name: /Validate this task/ }).click();
  await page.getByRole("button", { name: "Validate task" }).click();
  await page.getByRole("button", { name: /Review package/ }).click();
  await page.getByRole("button", { name: "Optional Harbor task ZIP" }).click();
  await expect(page.getByText("Harbor package ready")).toBeVisible();
  await page.getByRole("button", { name: "Lint this package with Harbor" }).click();
  await expect(page.getByText("Harbor lint passed")).toBeVisible();
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: /Harbor package ready/ }).click();
  const download = await downloadPromise;

  expect(download.suggestedFilename()).toBe("harbor_task.zip");
  expect(harborExportRequest.task_package.task_id).toBe(gitTaskPackage.task_id);
  expect(harborLintRequest.task_package.task_id).toBe(gitTaskPackage.task_id);
});

test("settings show live backend status without exposing secrets or internal paths", async ({ page }) => {
  await page.route("http://127.0.0.1:8001/**", async (route) => {
    const url = new URL(route.request().url());
    const corsHeaders = {
      "access-control-allow-origin": "http://localhost:5173",
      "access-control-allow-headers": "content-type",
      "access-control-allow-methods": "GET, POST, DELETE, OPTIONS",
    };
    if (url.pathname === "/api/health") {
      await route.fulfill({
        status: 200,
        headers: corsHeaders,
        json: {
          success: true,
          authentication_required: false,
          docker_available: false,
          docker_engine_available: false,
          docker_ready: false,
          docker_message: "Docker engine is not available.",
          harbor_cli_available: false,
        },
      });
      return;
    }
    await route.fulfill({
      status: 404,
      headers: corsHeaders,
      json: { detail: "Not mocked." },
    });
  });

  await page.goto("/");
  await page.locator(".sidebar-link").filter({ hasText: "Settings" }).click();
  await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Backend and runners" })).toBeVisible();
  await expect(page.getByText("Docker engine is not available.").first()).toBeVisible();
  const pageText = await page.locator("body").innerText();
  expect(pageText).not.toContain("OPENROUTER_API_KEY");
  expect(pageText).not.toContain("OpenRouter configured");
  expect(pageText).not.toContain("python_executable");
  expect(pageText).not.toContain("C:\\");
});

test("runner image gaps are distinct from an unavailable Docker engine", async ({ page }) => {
  const dockerMessage = "Docker is running, but one or more task runner images are missing.";
  await page.route("http://127.0.0.1:8001/**", async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/health") {
      await route.fulfill({
        status: 200,
        json: {
          success: true,
          authentication_required: false,
          docker_available: true,
          docker_engine_available: true,
          docker_ready: false,
          docker_state: "runner_images_missing",
          docker_message: dockerMessage,
          ai_configured: true,
        },
      });
      return;
    }
    await route.fulfill({
      status: 404,
      json: { detail: "Not mocked." },
    });
  });

  await page.goto("/");
  await expect(page.getByText("DOCKER RUNNER IMAGES NEEDED")).toBeVisible();
  await expect(page.getByText("Runner images needed", { exact: true })).toBeVisible();
  await page.locator(".sidebar-link").filter({ hasText: "Settings" }).click();
  await expect(page.getByRole("heading", { name: "Backend and runners" })).toBeVisible();
  await expect(page.getByText(dockerMessage).first()).toBeVisible();
});
