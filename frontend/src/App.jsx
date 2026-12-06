import { useEffect, useState } from "react";
import "./App.css";
import {
  createAuthenticatedHeaders,
  createExportPayload,
  createValidationPayload,
} from "./taskPayloads.js";

const API_BASE_URL = (
  import.meta.env.VITE_API_URL || "http://127.0.0.1:8001"
).replace(/\/$/, "");
const AUTH_TOKEN_KEY = "codeforge_access_token";

const WORKSPACE_SECTIONS = [
  { id: "overview", label: "Dashboard", icon: "⌂" },
  { id: "repository", label: "Repositories", icon: "◫" },
  { id: "task", label: "Task studio", icon: "✳" },
  { id: "validation", label: "Validation", icon: "⌁" },
  { id: "package", label: "Exports", icon: "⬡" },
  { id: "settings", label: "Settings", icon: "⚙" },
];

const PIPELINE = [
  { id: "repository", number: "01", label: "Anchor source" },
  { id: "task", number: "02", label: "Design a task" },
  { id: "validation", number: "03", label: "Prove the task" },
  { id: "package", number: "04", label: "Ship the package" },
];

async function requestApi(path, options) {
  const accessToken = sessionStorage.getItem(AUTH_TOKEN_KEY) || "";
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers: createAuthenticatedHeaders(options?.headers, accessToken),
  });
  const responseText = await response.text();
  let data = {};
  try {
    data = responseText ? JSON.parse(responseText) : {};
  } catch {
    data = {};
  }

  if (!response.ok) {
    if (
      response.status === 401
      && path !== "/api/auth/login"
      && path !== "/api/auth/register"
    ) {
      sessionStorage.removeItem(AUTH_TOKEN_KEY);
      window.dispatchEvent(new Event("codeforge:auth-expired"));
    }
    const detail = data.detail;
    const message = typeof detail === "string"
      ? detail
      : Array.isArray(detail)
        ? detail.map((item) => (
          item && typeof item === "object" && typeof item.msg === "string"
            ? item.msg
            : typeof item === "string"
              ? item
              : JSON.stringify(item)
        )).join("; ")
        : typeof data.message === "string"
          ? data.message
          : `The request failed (HTTP ${response.status}).`;
    throw new Error(message);
  }
  if (!data || typeof data !== "object" || Array.isArray(data)) {
    throw new Error(`The server returned an invalid response (HTTP ${response.status}).`);
  }
  return data;
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes)) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function App() {
  const [section, setSection] = useState("overview");
  const [backendStatus, setBackendStatus] = useState("checking");
  const [backendCapabilities, setBackendCapabilities] = useState(null);
  const [authRequired, setAuthRequired] = useState(false);
  const [registrationEnabled, setRegistrationEnabled] = useState(false);
  const [authToken, setAuthToken] = useState(
    () => sessionStorage.getItem(AUTH_TOKEN_KEY) || "",
  );
  const [authUser, setAuthUser] = useState(null);
  const [authModeForm, setAuthModeForm] = useState("login");
  const [authUsername, setAuthUsername] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authError, setAuthError] = useState("");
  const [authBusy, setAuthBusy] = useState(false);
  const [file, setFile] = useState(null);
  const [gitRepositoryUrl, setGitRepositoryUrl] = useState("");
  const [gitBaseCommit, setGitBaseCommit] = useState("");
  const [repository, setRepository] = useState(null);
  const [analysis, setAnalysis] = useState(null);
  const [repositoryIdentity, setRepositoryIdentity] = useState(null);
  const [uploading, setUploading] = useState(false);
  const [importingRepository, setImportingRepository] = useState(false);
  const [refreshingHealth, setRefreshingHealth] = useState(false);
  const [pageError, setPageError] = useState("");
  const [sourcePreview, setSourcePreview] = useState(null);
  const [sourcePreviewError, setSourcePreviewError] = useState("");
  const [sourcePreviewLoading, setSourcePreviewLoading] = useState(false);
  const [excludedPathsText, setExcludedPathsText] = useState("");
  const [previewedExclusions, setPreviewedExclusions] = useState(null);
  const [sourceConsent, setSourceConsent] = useState(false);
  const [demoMode, setDemoMode] = useState("live");

  const [candidates, setCandidates] = useState([]);
  const [selectedCandidate, setSelectedCandidate] = useState(null);
  const [generatingCandidates, setGeneratingCandidates] = useState(false);
  const [taskPackage, setTaskPackage] = useState(null);
  const [buildingPackage, setBuildingPackage] = useState(false);
  const [taskError, setTaskError] = useState("");

  const [validationReport, setValidationReport] = useState(null);
  const [validating, setValidating] = useState(false);
  const [validationError, setValidationError] = useState("");
  const [includeMutationEvidence, setIncludeMutationEvidence] = useState(false);
  const [exportResult, setExportResult] = useState(null);
  const [harborExportResult, setHarborExportResult] = useState(null);
  const [harborLintReport, setHarborLintReport] = useState(null);
  const [harborLintBusy, setHarborLintBusy] = useState(false);
  const [harborLintError, setHarborLintError] = useState("");
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState("");
  const [exportExcludedPathsText, setExportExcludedPathsText] = useState("");
  const [downloadingExport, setDownloadingExport] = useState(false);

  useEffect(() => {
    let active = true;
    requestApi("/api/health")
      .then((health) => {
        if (active) {
          setBackendStatus("connected");
          setBackendCapabilities(health);
          setAuthRequired(health.authentication_required === true);
          setRegistrationEnabled(health.registration_enabled === true);
        }
      })
      .catch(() => {
        if (active) setBackendStatus("offline");
      });
    return () => {
      active = false;
    };
  }, []);

  async function handleRefreshHealth() {
    setRefreshingHealth(true);
    setBackendStatus("checking");
    try {
      const health = await requestApi("/api/health");
      setBackendCapabilities(health);
      setAuthRequired(health.authentication_required === true);
      setRegistrationEnabled(health.registration_enabled === true);
      setBackendStatus("connected");
    } catch {
      setBackendStatus("offline");
    } finally {
      setRefreshingHealth(false);
    }
  }

  useEffect(() => {
    function handleAuthExpired() {
      setAuthToken("");
      setAuthUser(null);
      setRepository(null);
      setAnalysis(null);
      setFile(null);
      resetTaskFlow();
      setAuthError("Your session expired. Sign in again to continue.");
    }
    window.addEventListener("codeforge:auth-expired", handleAuthExpired);
    return () => {
      window.removeEventListener("codeforge:auth-expired", handleAuthExpired);
    };
  }, []);

  function resetTaskFlow() {
    setCandidates([]);
    setSelectedCandidate(null);
    setTaskPackage(null);
    setTaskError("");
    setValidationReport(null);
    setValidationError("");
    setIncludeMutationEvidence(false);
    setExportResult(null);
    setHarborExportResult(null);
    setHarborLintReport(null);
    setHarborLintError("");
    setExportError("");
    setRepositoryIdentity(null);
    setSourcePreview(null);
    setSourcePreviewError("");
    setPreviewedExclusions(null);
    setSourceConsent(false);
    setExcludedPathsText("");
    setExportExcludedPathsText("");
  }

  async function handleAuthSubmit(event) {
    event.preventDefault();
    setAuthBusy(true);
    setAuthError("");
    try {
      const result = await requestApi(`/api/auth/${authModeForm}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: authUsername,
          password: authPassword,
        }),
      });
      sessionStorage.setItem(AUTH_TOKEN_KEY, result.access_token);
      setAuthToken(result.access_token);
      setAuthUser(result.user);
      setAuthPassword("");
    } catch (error) {
      setAuthError(error.message || "Authentication failed.");
    } finally {
      setAuthBusy(false);
    }
  }

  function handleSignOut() {
    sessionStorage.removeItem(AUTH_TOKEN_KEY);
    setAuthToken("");
    setAuthUser(null);
    setRepository(null);
    setAnalysis(null);
    setFile(null);
    resetTaskFlow();
    setSection("overview");
  }

  if (backendStatus === "connected" && authRequired && !authToken) {
    const registering = authModeForm === "register";
    return (
      <main className="auth-screen">
        <section className="auth-card" aria-labelledby="auth-title">
          <div className="auth-mark" aria-hidden="true">CF</div>
          <p className="micro-label">CODEFORGE / SECURE WORKSPACE</p>
          <h1 id="auth-title">{registering ? "Create your account." : "Welcome back."}</h1>
          <p className="small-muted">
            Repository uploads, validation runs, and exports are scoped to your account.
          </p>
          <form className="auth-form" onSubmit={handleAuthSubmit}>
            <label>
              Username
              <input
                autoComplete="username"
                maxLength={32}
                minLength={3}
                onChange={(event) => setAuthUsername(event.target.value)}
                required
                value={authUsername}
              />
            </label>
            <label>
              Password
              <input
                autoComplete={registering ? "new-password" : "current-password"}
                maxLength={128}
                minLength={registering ? 12 : 1}
                onChange={(event) => setAuthPassword(event.target.value)}
                required
                type="password"
                value={authPassword}
              />
            </label>
            {authError && <p className="error-banner" role="alert">{authError}</p>}
            <button
              className="button button-primary button-wide"
              disabled={authBusy}
              type="submit"
            >
              {authBusy ? "Please wait…" : registering ? "Create account" : "Sign in"}
            </button>
          </form>
          {registrationEnabled && (
            <button
              className="text-button auth-switch"
              onClick={() => {
                setAuthModeForm(registering ? "login" : "register");
                setAuthError("");
              }}
              type="button"
            >
              {registering ? "Already registered? Sign in" : "Create an account"}
            </button>
          )}
        </section>
      </main>
    );
  }

  function getExcludedPaths(value = excludedPathsText) {
    return [...new Set(
      value
        .split(/[,\n]/)
        .map((path) => path.trim().replace(/\\/g, "/").replace(/^\/+|\/+$/g, ""))
        .filter(Boolean)
    )];
  }

  function getExportExcludedPaths() {
    return [...new Set(
      exportExcludedPathsText
        .split(/[,\n]/)
        .map((path) => path.trim().replace(/\\/g, "/").replace(/^\/+|\/+$/g, ""))
        .filter(Boolean)
    )];
  }

  async function loadSourcePreview(repositoryId, excludedPaths = getExcludedPaths()) {
    setSourcePreviewLoading(true);
    setSourcePreviewError("");
    setSourcePreview(null);
    setSourceConsent(false);
    setPreviewedExclusions(null);
    try {
      const result = await requestApi(
        `/api/repository/${repositoryId}/task-factory/source-preview`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ excluded_paths: excludedPaths }),
        }
      );
      setSourcePreview(result);
      setPreviewedExclusions(excludedPaths.join("\n"));
    } catch (error) {
      setSourcePreviewError(error.message || "Source preview could not be prepared.");
    } finally {
      setSourcePreviewLoading(false);
    }
  }

  async function handleUpload() {
    if (!file) return;
    setUploading(true);
    setPageError("");
    setRepository(null);
    setAnalysis(null);
    resetTaskFlow();

    try {
      const body = new FormData();
      body.append("file", file);
      const uploaded = await requestApi("/api/repository/upload", {
        method: "POST",
        body,
      });
      setRepository(uploaded);
      const analysed = await requestApi(
        `/api/repository/${uploaded.repository_id}/analyze`
      );
      setAnalysis(analysed.analysis);
      setSection("task");
      await loadSourcePreview(uploaded.repository_id, []);
    } catch (error) {
      setPageError(error.message || "Repository upload or analysis failed.");
    } finally {
      setUploading(false);
    }
  }

  async function handleGitImport() {
    setImportingRepository(true);
    setPageError("");
    setRepository(null);
    setAnalysis(null);
    setFile(null);
    resetTaskFlow();

    try {
      const imported = await requestApi("/api/repository/clone", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          repository_url: gitRepositoryUrl.trim(),
          base_commit: gitBaseCommit.trim(),
        }),
      });
      const analysed = await requestApi(
        `/api/repository/${imported.repository_id}/analyze`
      );
      setRepository(imported);
      setRepositoryIdentity(imported.repository);
      setAnalysis(analysed.analysis);
      setSection("task");
      await loadSourcePreview(imported.repository_id, []);
    } catch (error) {
      setPageError(error.message || "The pinned Git repository could not be imported.");
    } finally {
      setImportingRepository(false);
    }
  }

  async function handleResetDemo() {
    if (!repository?.repository_id) return;
    try {
      await requestApi(`/api/demo/reset/${repository.repository_id}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
      });
      setRepository(null);
      setRepositoryIdentity(null);
      setAnalysis(null);
      setSourcePreview(null);
      setSourcePreviewError("");
      setPreviewedExclusions(null);
      setSourceConsent(false);
      setCandidates([]);
      setSelectedCandidate(null);
      setTaskPackage(null);
      setValidationReport(null);
      setExportResult(null);
      setSection("repository");
      setTaskError("");
    } catch (error) {
      setTaskError(error.message || "Demo reset failed.");
    }
  }

  async function handleGenerateCandidates() {
    if (!repository?.repository_id) return;
    if (
      !sourceConsent
      || !sourcePreview
      || previewedExclusions !== getExcludedPaths().join("\n")
    ) {
      setTaskError("Review the source preview and confirm sharing before generating tasks.");
      return;
    }
    setGeneratingCandidates(true);
    setTaskError("");
    setCandidates([]);
    setSelectedCandidate(null);
    setTaskPackage(null);
    setValidationReport(null);
    setExportResult(null);
    setHarborExportResult(null);
    setHarborLintReport(null);
    setHarborLintError("");

    try {
      const result = await requestApi(
        `/api/repository/${repository.repository_id}/task-factory/candidates`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            source_consent: true,
            excluded_paths: getExcludedPaths(),
            ...(demoMode === "deterministic" ? { demo_mode: "deterministic" } : {}),
          }),
        }
      );
      setCandidates(result.candidates || []);
      setRepositoryIdentity(result.repository || null);
      if (!result.candidates?.length) {
        setTaskError("No evidence-backed task ideas were returned. Try again.");
      }
    } catch (error) {
      setTaskError(error.message || "Task candidate generation failed.");
    } finally {
      setGeneratingCandidates(false);
    }
  }

  async function handleBuildTask(candidate = selectedCandidate) {
    if (!repository?.repository_id || !candidate) return;
    if (!sourceConsent || previewedExclusions !== getExcludedPaths().join("\n")) {
      setTaskError("Confirm source sharing for the current preview before building a task.");
      return;
    }
    setBuildingPackage(true);
    setSelectedCandidate(candidate);
    setTaskError("");
    setTaskPackage(null);
    setValidationReport(null);
    setExportResult(null);
    setHarborExportResult(null);
    setHarborLintReport(null);
    setHarborLintError("");

    try {
      const result = await requestApi(
        `/api/repository/${repository.repository_id}/task-factory/package`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            candidate,
            source_consent: true,
            excluded_paths: getExcludedPaths(),
            ...(demoMode === "deterministic" ? { demo_mode: "deterministic" } : {}),
          }),
        }
      );
      setTaskPackage(result.task_package);
      setRepositoryIdentity(result.repository || result.task_package.repository);
      setSection("task");
    } catch (error) {
      setTaskError(error.message || "Runnable task package generation failed.");
    } finally {
      setBuildingPackage(false);
    }
  }

  async function handleValidate() {
    if (!repository?.repository_id || !taskPackage) return;
    setValidating(true);
    setValidationError("");
    setValidationReport(null);
    setExportResult(null);
    setHarborExportResult(null);
    setHarborLintReport(null);
    setHarborLintError("");

    try {
      const result = await requestApi(
        `/api/repository/${repository.repository_id}/task-factory/validate`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ...createValidationPayload(taskPackage, includeMutationEvidence),
          }),
        }
      );
      setValidationReport(result);
      setSection("validation");
    } catch (error) {
      setValidationError(error.message || "Task validation could not run.");
    } finally {
      setValidating(false);
    }
  }

  async function handleExport() {
    if (
      !repository?.repository_id ||
      !taskPackage ||
      validationReport?.status !== "passed"
    ) {
      setExportError("A passing validation report is required before export.");
      return;
    }
    setExporting(true);
    setExportError("");
    setExportResult(null);

    try {
      const result = await requestApi(
        `/api/repository/${repository.repository_id}/task-factory/export`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ...createExportPayload(taskPackage, getExportExcludedPaths()),
          }),
        }
      );
      setExportResult(result);
    } catch (error) {
      setExportError(error.message || "Task package export failed.");
    } finally {
      setExporting(false);
    }
  }

  async function handleHarborExport() {
    if (
      !repository?.repository_id
      || !taskPackage
      || validationReport?.status !== "passed"
    ) {
      setExportError("A passing validation report is required for Harbor export.");
      return;
    }
    setExporting(true);
    setExportError("");
    setHarborExportResult(null);
    setHarborLintReport(null);
    setHarborLintError("");

    try {
      const result = await requestApi(
        `/api/repository/${repository.repository_id}/task-factory/export-harbor`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ task_package: taskPackage }),
        }
      );
      setHarborExportResult(result);
    } catch (error) {
      setExportError(error.message || "Harbor task export failed.");
    } finally {
      setExporting(false);
    }
  }

  async function handleHarborLint() {
    if (!repository?.repository_id || !taskPackage || !harborExportResult?.export?.filename) {
      setHarborLintError("Export the validated Harbor task before running Harbor lint.");
      return;
    }
    setHarborLintBusy(true);
    setHarborLintError("");
    setHarborLintReport(null);
    try {
      const result = await requestApi(
        `/api/repository/${repository.repository_id}/task-factory/harbor-lint`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ task_package: taskPackage }),
        },
      );
      setHarborLintReport(result);
    } catch (error) {
      setHarborLintError(error.message || "Harbor lint could not run.");
    } finally {
      setHarborLintBusy(false);
    }
  }

  function handleNextCandidate() {
    setSelectedCandidate(null);
    setTaskPackage(null);
    setValidationReport(null);
    setValidationError("");
    setExportResult(null);
    setHarborExportResult(null);
    setHarborLintReport(null);
    setHarborLintError("");
    setExportError("");
    setSection("task");
  }

  async function handleDownloadExport(exportRecord) {
    const filename = exportRecord?.filename;
    if (!filename) return;
    setDownloadingExport(true);
    setExportError("");
    try {
      const response = await fetch(
        `${API_BASE_URL}/api/exports/${encodeURIComponent(filename)}/download`,
        {
          headers: createAuthenticatedHeaders(
            {},
            sessionStorage.getItem(AUTH_TOKEN_KEY) || "",
          ),
        },
      );
      if (!response.ok) {
        let detail = "";
        try {
          const error = await response.json();
          detail = typeof error.detail === "string" ? error.detail : "";
        } catch {
          detail = "";
        }
        throw new Error(detail || `Download failed (HTTP ${response.status}).`);
      }
      const objectUrl = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = filename;
      link.click();
      URL.revokeObjectURL(objectUrl);
    } catch (error) {
      setExportError(error.message || "Task package download failed.");
    } finally {
      setDownloadingExport(false);
    }
  }

  function chooseFile(nextFile) {
    if (!nextFile) return;
    if (!nextFile.name.toLowerCase().endsWith(".zip")) {
      setPageError("Choose a .zip archive to analyse.");
      return;
    }
    if (repository && nextFile !== file) {
      setRepository(null);
      setAnalysis(null);
      resetTaskFlow();
    }
    setFile(nextFile);
    setPageError("");
  }

  function renderUploadCard() {
    return (
      <div
        className="upload-card"
        onDragOver={(event) => event.preventDefault()}
        onDrop={(event) => {
          event.preventDefault();
          chooseFile(event.dataTransfer.files?.[0]);
        }}
      >
        <div className="upload-card-top">
          <div className="upload-symbol" aria-hidden="true">↑</div>
          <span className="micro-label">SOURCE INTAKE</span>
        </div>
        <h2>Bring a repository into the studio</h2>
        <p>
          We fingerprint the starting version before proposing a task. Your
          original source stays unchanged during validation.
        </p>
        <p className="warning-note">
          AI task generation shares repository metadata and only the source
          excerpts you review below. Sensitive files are filtered automatically;
          explicit consent is required before selected content is sent to the
          configured AI provider. Provider credentials remain server-side.
        </p>
        <label className="file-picker">
          <input
            type="file"
            accept=".zip,application/zip"
            onChange={(event) => chooseFile(event.target.files?.[0])}
          />
          <span>{file ? file.name : "Choose a ZIP archive"}</span>
          <span className="picker-action">Browse</span>
        </label>
        {file && file.name !== repository?.filename && (
          <p className="file-meta">
            <span className="status-dot" /> Ready to analyse
            <span>{formatBytes(file.size)}</span>
          </p>
        )}
        {pageError && <p className="error-banner" role="alert">{pageError}</p>}
        <button
          className="button button-primary button-wide"
          type="button"
          onClick={handleUpload}
          disabled={!file || uploading}
        >
          {uploading ? "Fingerprinting and analysing…" : "Analyse repository"}
          {!uploading && <span aria-hidden="true">↗</span>}
        </button>
        <div className="upload-footnote">
          <span>ZIP only</span><span>50 MB max</span><span>Source isolated</span>
        </div>
        <div className="git-import-form">
          <p className="micro-label">PINNED SOURCE</p>
          <h2>Import a Git repository</h2>
          <p>
            Import a public HTTPS repository at an exact commit. The source is
            fingerprinted and analyzed; baseline validation runs later in the task workflow.
          </p>
          <label className="exclusion-label" htmlFor="git-repository-url">
            Repository HTTPS URL
          </label>
          <input
            id="git-repository-url"
            className="source-exclusion-input"
            type="url"
            value={gitRepositoryUrl}
            onChange={(event) => setGitRepositoryUrl(event.target.value)}
            maxLength={2048}
            placeholder="https://github.com/owner/repository"
            autoComplete="url"
            spellCheck="false"
          />
          <label className="exclusion-label" htmlFor="git-base-commit">
            Starting commit
          </label>
          <input
            id="git-base-commit"
            className="source-exclusion-input"
            value={gitBaseCommit}
            onChange={(event) => setGitBaseCommit(event.target.value)}
            maxLength={64}
            placeholder="Full 40- or 64-character commit SHA"
            autoComplete="off"
            spellCheck="false"
          />
          <button
            className="button button-lime button-wide"
            type="button"
            onClick={handleGitImport}
            disabled={
              importingRepository
              || !gitRepositoryUrl.trim()
              || !/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/i.test(gitBaseCommit.trim())
            }
          >
            {importingRepository ? "Importing pinned repository…" : "Import pinned repository"}
            {!importingRepository && <span aria-hidden="true">↗</span>}
          </button>
      </div>
      </div>
    );
  }

  function renderPipeline() {
    const activeIndex = PIPELINE.findIndex((step) => step.id === section);
    return (
      <div className="pipeline" aria-label="Task factory stages">
        {PIPELINE.map((step, index) => {
          const complete = index < activeIndex || (
            step.id === "repository" && Boolean(repository)
          );
          return (
            <button
              className={`pipeline-step${section === step.id ? " current" : ""}${complete ? " complete" : ""}`}
              key={step.id}
              type="button"
              onClick={() => setSection(step.id)}
            >
              <span className="pipeline-number">{complete ? "✓" : step.number}</span>
              <span>{step.label}</span>
            </button>
          );
        })}
      </div>
    );
  }

  function renderOverview() {
    return (
      <>
        <section className="hero">
          <div className="hero-copy">
            <p className="eyebrow"><span className="eyebrow-line" /> EVIDENCE-LOCKED TASK FACTORY</p>
            <h1>Make coding tasks<br />that <em>prove themselves.</em></h1>
            <p className="hero-description">
              Turn a real repository into a focused feature challenge—with a
              reference patch, tests that go red then green, and a versioned
              package ready for AI evaluation.
            </p>
            <button
              className="button button-lime"
              type="button"
              onClick={() => setSection(repository ? "task" : "repository")}
            >
              {repository ? "Continue this task" : "Start with a repository"}
              <span aria-hidden="true">↗</span>
            </button>
          </div>
          <div className="hero-art" aria-hidden="true">
            <div className="orbit orbit-one" />
            <div className="orbit orbit-two" />
            <div className="orbit orbit-three" />
            <div className="hero-core">
              <span className="core-mark">CF</span>
              <span className="core-caption">RED → GREEN</span>
            </div>
            <div className="art-chip chip-evidence">⌕ <span>evidence linked</span></div>
            <div className="art-chip chip-patch">⌘ <span>patch verified</span></div>
            <div className="art-chip chip-tests">✓ <span>tests proven</span></div>
          </div>
          <div className="hero-index">01 — 04 <span>THE TASK FACTORY</span></div>
        </section>

        <div className="overview-grid">
          <section className="section-card intake-card">
            <div className="section-heading">
              <div>
                <p className="micro-label">FIRST, THE SOURCE</p>
                <h2>Start from real code</h2>
              </div>
              <span className="heading-number">01</span>
            </div>
            {repository ? (
              <div className="repo-summary">
                <div className="repo-icon">⌘</div>
                <div className="repo-summary-text">
                  <strong>{repository.filename}</strong>
                  <span>{analysis?.total_files ?? repository.file_count} files · {analysis?.project_types?.[0] || "Analysed repository"}</span>
                </div>
                <button className="text-button" type="button" onClick={() => setSection("repository")}>
                  Inspect →
                </button>
              </div>
            ) : (
              <p className="muted-copy">
                Upload a ZIP. CodeForge records a deterministic SHA-256 snapshot
                so the task can be tied to the exact code it was designed for.
              </p>
            )}
            <button className="button button-outline" type="button" onClick={() => setSection("repository")}>
              {repository ? "Open repository" : "Add a repository"}
              <span aria-hidden="true">→</span>
            </button>
          </section>

          <section className="section-card method-card">
            <div className="section-heading">
              <div>
                <p className="micro-label">THE DIFFERENCE</p>
                <h2>Counterfactual proof</h2>
              </div>
              <span className="proof-glyph">↯</span>
            </div>
            <p className="muted-copy">
              A task only earns a package when its feature tests fail on the
              untouched repo, pass on the reference patch, and regression tests
              stay green on both.
            </p>
            <div className="proof-sequence">
              <span className="proof-red">BASELINE <b>RED</b></span>
              <span className="proof-arrow">→</span>
              <span className="proof-green">REFERENCE <b>GREEN</b></span>
              <span className="proof-arrow">→</span>
              <span className="proof-green">REGRESSION <b>GREEN</b></span>
            </div>
          </section>
        </div>
        <section className="method-strip">
          <div className="method-strip-title">
            <p className="micro-label">ONE REUSABLE STRATEGY</p>
            <h2>Evidence-Locked<br />Feature Task</h2>
          </div>
          {PIPELINE.map((step, index) => (
            <button
              className="method-step"
              key={step.id}
              type="button"
              onClick={() => setSection(step.id)}
            >
              <span>{step.number} / 0{PIPELINE.length}</span>
              <strong>{step.label}</strong>
              <small>{[
                "Hash the exact source.",
                "Anchor requirements to files.",
                "Prove red / green / regression.",
                "Export a portable contract.",
              ][index]}</small>
            </button>
          ))}
        </section>
      </>
    );
  }

  function renderRepository() {
    return (
      <>
        <div className="source-sharing-card">
          {repository && (
            <button
              className="button button-outline"
              type="button"
              onClick={handleResetDemo}
            >
              Reset demo workspace
            </button>
          )}
        </div>
        <PageIntro
          eyebrow="01 / SOURCE ANCHOR"
          title="Start with the code."
          description="Repository structure, runtime, and dependencies ground every generated task."
        />
        {!repository && renderUploadCard()}
        {repository && analysis && (
          <div className="repository-layout">
            <section className="section-card repo-overview-card">
              <div className="section-heading">
                <div>
                  <p className="micro-label">REPOSITORY CONNECTED</p>
                  <h2>{repository.filename}</h2>
                </div>
                <span className="connected-pill"><i /> Analysed</span>
              </div>
              <p className="muted-copy">
                {analysis.structure_note} The original upload remains untouched;
                validation runs in disposable copies.
              </p>
              <div className="metric-row">
                <Metric label="Files" value={analysis.total_files} />
                <Metric label="Folders" value={analysis.total_folders} />
                <Metric label="Languages" value={Object.keys(analysis.languages || {}).length} />
                <Metric label="Archive" value={formatBytes(file?.size)} />
              </div>
              <div className="repo-tags">
                {(analysis.project_types || []).map((type) => <span key={type}>{type}</span>)}
              </div>
              <div className="hash-box">
                <span>STARTING SNAPSHOT</span>
                <code>{repositoryIdentity?.version || "Fingerprint generated with task candidates"}</code>
              </div>
              <button
                className="button button-lime"
                type="button"
                onClick={() => setSection("task")}
              >
                Review source & continue
                <span aria-hidden="true">↗</span>
              </button>
              <div className="replace-source">
                <label className="button button-outline">
                  Replace ZIP
                  <input
                    type="file"
                    accept=".zip,application/zip"
                    onChange={(event) => chooseFile(event.target.files?.[0])}
                  />
                </label>
                {file && (
                  <button
                    className="text-button"
                    type="button"
                    disabled={uploading}
                    onClick={handleUpload}
                  >
                    {uploading ? "Analysing…" : `Upload ${file.name} →`}
                  </button>
                )}
              </div>
              {pageError && <p className="error-banner" role="alert">{pageError}</p>}
            </section>
            <aside className="section-card language-card">
              <p className="micro-label">REPOSITORY MAP</p>
              <h3>Detected languages</h3>
              {Object.entries(analysis.languages || {}).map(([language, count]) => (
                <div className="language-item" key={language}>
                  <span>{language}</span><b>{count}</b>
                </div>
              ))}
              <div className="language-rule" />
              <p className="small-muted">
                Executable task runners are available for Python 3.12, Node.js
                22, Java 21 with Maven, and Go 1.24. Other detected languages
                are not yet runnable by the task factory.
              </p>
              <h3 className="files-title">Key project files</h3>
              <ul className="important-files">
                {(analysis.important_files || []).slice(0, 7).map((name) => <li key={name}>{name}</li>)}
              </ul>
            </aside>
          </div>
        )}
        {pageError && repository && <p className="error-banner" role="alert">{pageError}</p>}
      </>
    );
  }

  function renderTaskStudio() {
    const currentExclusions = getExcludedPaths().join("\n");
    const hasCurrentPreview = Boolean(
      sourcePreview && previewedExclusions === currentExclusions
    );
    const canGenerate = Boolean(sourceConsent && hasCurrentPreview && !sourcePreviewLoading);

    return (
      <>
        <PageIntro
          eyebrow="02 / TASK DESIGN"
          title="Build from evidence."
          description="Choose one concrete feature, then generate a patch-backed task contract and two distinct test suites."
          action={repository && (
            <button
              className="button button-lime"
              type="button"
              onClick={handleGenerateCandidates}
              disabled={generatingCandidates || !canGenerate}
            >
              {generatingCandidates
                ? "Finding tasks…"
                : canGenerate
                  ? "Generate candidates"
                  : "Review & consent first"}
              <span aria-hidden="true">↻</span>
            </button>
          )}
        />
        {!repository && <Prerequisite title="Connect a repository first" action={() => setSection("repository")} />}
        {repository && (
          <>
            <div className="context-banner">
              <span className="context-mark">⌘</span>
              <span><b>{repository.filename}</b><small>{repositoryIdentity?.version || "Repository analysis complete"}</small></span>
              <button className="text-button" type="button" onClick={() => setSection("repository")}>Change source →</button>
            </div>
            <section className="source-sharing-card">
              <div className="section-heading">
                <div>
                  <p className="micro-label">LOCAL PRIVACY REVIEW</p>
                  <h2>Choose what the AI can see.</h2>
                </div>
                <span className="heading-number">↗</span>
              </div>
              <p className="muted-copy">
                The preview is prepared locally. Candidate and task generation
                send repository metadata plus up to 20 listed source excerpts
                (5,000 characters each) to the configured AI provider.
                Files matching secret patterns are omitted automatically.
              </p>
              <label className="exclusion-label" htmlFor="source-exclusions">
                Exclude files or folders
              </label>
              <textarea
                id="source-exclusions"
                className="source-exclusion-input"
                value={excludedPathsText}
                placeholder={"examples/private.py\nvendor/"}
                onChange={(event) => {
                  setExcludedPathsText(event.target.value);
                  setSourcePreview(null);
                  setSourcePreviewError("");
                  setPreviewedExclusions(null);
                  setSourceConsent(false);
                  setCandidates([]);
                  setSelectedCandidate(null);
                  setTaskPackage(null);
                  setValidationReport(null);
                  setExportResult(null);
                }}
                rows={3}
              />
              <p className="small-muted">
                Enter repository-relative paths, one per line or comma-separated.
                Changing exclusions clears consent and requires a fresh preview.
              </p>
              <button
                className="button button-outline"
                type="button"
                onClick={() => loadSourcePreview(repository.repository_id)}
                disabled={sourcePreviewLoading}
              >
                {sourcePreviewLoading ? "Preparing local preview…" : "Refresh source preview"}
                <span aria-hidden="true">↻</span>
              </button>
              {sourcePreviewError && (
                <p className="error-banner" role="alert">{sourcePreviewError}</p>
              )}
              {sourcePreview && hasCurrentPreview && (
                <div className="source-preview-list">
                  <div className="source-preview-summary">
                    <b>{sourcePreview.file_count} source files</b>
                    <span>Maximum {sourcePreview.max_characters_per_file.toLocaleString()} characters per file; first {sourcePreview.max_files} eligible files.</span>
                  </div>
                  {sourcePreview.files.map((source) => (
                    <details className="source-preview-item" key={source.path}>
                      <summary>
                        <code>{source.path}</code>
                        <span>{source.preview.length.toLocaleString()} characters</span>
                      </summary>
                      <pre>{source.preview}</pre>
                    </details>
                  ))}
                  {sourcePreview.omitted_files?.length > 0 && (
                    <details className="source-omissions">
                      <summary>
                        {sourcePreview.omitted_files.length} path(s) omitted by
                        exclusions or privacy filters
                      </summary>
                      <ul>
                        {sourcePreview.omitted_files.map((item) => (
                          <li key={`${item.path}:${item.category}`}>
                            <code>{item.path}</code>
                            <span>{item.category.replaceAll("_", " ")}</span>
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                  <label className="source-consent">
                    <input
                      type="checkbox"
                      checked={sourceConsent}
                      onChange={(event) => setSourceConsent(event.target.checked)}
                    />
                    <span>
                      {demoMode === "deterministic"
                        ? "I reviewed these files and consent to using the registered deterministic local demo fixture."
                        : "I reviewed these files and consent to sending the listed excerpts and repository metadata to the configured AI provider to generate task candidates and the selected task package."}
                    </span>
                  </label>
                </div>
              )}
            </section>
            {taskError && <p className="error-banner" role="alert">{taskError}</p>}
            {candidates.length > 0 && !taskPackage && (
              <>
                <div className="candidate-heading">
                  <div>
                    <p className="micro-label">EVIDENCE-BACKED CANDIDATES</p>
                    <h2>Choose a feature to validate.</h2>
                  </div>
                  <span>{candidates.length} candidates</span>
                </div>
                <div className="candidate-grid">
                  {candidates.map((candidate, index) => (
                    <article
                      className={`candidate-card${selectedCandidate?.candidate_id === candidate.candidate_id ? " selected" : ""}`}
                      key={candidate.candidate_id}
                    >
                      <div className="candidate-meta">
                        <span>0{index + 1} / FEATURE TASK</span>
                        <span className={`difficulty difficulty-${candidate.difficulty?.toLowerCase() || "medium"}`}>{candidate.difficulty}</span>
                      </div>
                      <h3>{candidate.title}</h3>
                      <p>{candidate.problem}</p>
                      <p className="candidate-rationale">{candidate.why_here}</p>
                      {candidate.distinctive_angle && (
                        <div className="angle-note"><span>↗ DISTINCTIVE ANGLE</span>{candidate.distinctive_angle}</div>
                      )}
                      <div className="evidence-list">
                        <span className="micro-label">GROUNDED IN</span>
                        {candidate.evidence?.map((path) => <code key={path}>{path}</code>)}
                      </div>
                      <ul className="criteria-preview">
                        {candidate.acceptance_criteria?.slice(0, 2).map((criterion) => <li key={criterion}>{criterion}</li>)}
                      </ul>
                      <button
                        className="button button-outline candidate-action"
                        type="button"
                        onClick={() => handleBuildTask(candidate)}
                        disabled={buildingPackage}
                      >
                        {buildingPackage && selectedCandidate?.candidate_id === candidate.candidate_id
                          ? "Building contract…"
                          : "Build this task"}
                        <span aria-hidden="true">↗</span>
                      </button>
                    </article>
                  ))}
                </div>
              </>
            )}
            {generatingCandidates && (
              <div className="loading-panel"><span className="loader" />Tracing feature opportunities in your source…</div>
            )}
            {!candidates.length && !generatingCandidates && !taskPackage && canGenerate && (
              <EmptyState
                mark="✳"
                title="No task directions yet"
                text="Generate distinct repository-specific feature ideas grounded in reviewed source evidence."
                action="Generate candidates"
                onClick={handleGenerateCandidates}
              />
            )}
            {!candidates.length && !generatingCandidates && !taskPackage && !canGenerate && (
              <div className="empty-state">
                <span className="empty-mark">◎</span>
                <h3>Review the source before AI generation</h3>
                <p>Preview the eligible files, adjust exclusions if needed, then explicitly confirm sharing.</p>
              </div>
            )}
            {buildingPackage && <div className="loading-panel"><span className="loader" />Writing a reference patch and red/green test pair…</div>}
            {taskPackage && <TaskPreview taskPackage={taskPackage} onValidate={() => setSection("validation")} />}
          </>
        )}
      </>
    );
  }

  function renderValidation() {
    return (
      <>
        <PageIntro
          eyebrow="03 / COUNTERFACTUAL VALIDATION"
          title="Prove it before export."
          description="The task must be solvable by its reference patch and detectable by its tests—not just sound plausible."
        />
        {!repository && <Prerequisite title="Connect a repository to validate a task" action={() => setSection("repository")} />}
        {repository && !taskPackage && (
          <Prerequisite title="Design a task package first" action={() => setSection("task")} />
        )}
        {repository && taskPackage && (
          <>
            <div className="validation-task-banner">
              <div className="task-id-mark">03</div>
              <div><span className="micro-label">SELECTED FEATURE TASK</span><h2>{taskPackage.task.title}</h2></div>
              <span className="runtime-tag">{taskPackage.runtime.language.toUpperCase()}</span>
            </div>
            <div className="proof-explainer">
              <div><span className="proof-index">A</span><b>Baseline</b><small>New feature test should fail; regression should pass.</small></div>
              <span className="proof-arrow">→</span>
              <div><span className="proof-index">B</span><b>Reference patch</b><small>Feature and regression tests should both pass.</small></div>
              <span className="proof-arrow">→</span>
              <div><span className="proof-index">C</span><b>Evidence</b><small>Record results against the starting snapshot.</small></div>
            </div>
            {validationError && <p className="error-banner" role="alert">{validationError}</p>}
            {validationReport ? (
              <ValidationResults report={validationReport} onRerun={handleValidate} validating={validating} />
            ) : (
              <section className="section-card validation-launch">
                <div className="validation-score-orb"><span>—</span><small>READY</small></div>
                <div>
                  <p className="micro-label">ISOLATED VALIDATION</p>
                  <h3>Run the red / green proof</h3>
                  <p className="muted-copy">
                    Disposable Docker copies protect the original upload. CodeForge
                    verifies the patch, checks the baseline, and runs generated tests.
                  </p>
                  <label className="source-consent mutation-option">
                    <input
                      type="checkbox"
                      checked={includeMutationEvidence}
                      onChange={(event) => setIncludeMutationEvidence(event.target.checked)}
                    />
                    <span>
                      Add optional Python/Node feature-test mutation evidence.
                      It does not change the required validation pass/fail gate.
                    </span>
                  </label>
                </div>
                <button
                  className="button button-lime"
                  type="button"
                  onClick={handleValidate}
                  disabled={validating}
                >
                  {validating ? "Running isolated checks…" : "Validate task"}
                  <span aria-hidden="true">↗</span>
                </button>
              </section>
            )}
            {validating && <div className="loading-panel"><span className="loader" />Running baseline, reference, and regression checks in disposable containers…</div>}
            {validationReport?.status === "passed" && (
              <div className="validation-next">
                <p><b>All proof checks passed.</b> This task is eligible for the standalone package.</p>
                <button className="button button-lime" type="button" onClick={() => setSection("package")}>
                  Review package →
                </button>
              </div>
            )}
          </>
        )}
      </>
    );
  }

  function renderPackage() {
    return (
      <>
        <PageIntro
          eyebrow="04 / STANDALONE DELIVERY"
          title="Ship a task, not a prompt."
          description="The package carries its interface, exact starting version, reference patch, executable tests, and validation evidence."
        />
        {!repository && <Prerequisite title="Connect a repository before exporting" action={() => setSection("repository")} />}
        {repository && !taskPackage && <Prerequisite title="Build a task package first" action={() => setSection("task")} />}
        {taskPackage && validationReport?.status !== "passed" && (
          <Prerequisite title="Passing validation is required for export" action={() => setSection("validation")} />
        )}
        {taskPackage && validationReport?.status === "passed" && (
          <div className="package-layout">
            <section className="package-cover">
              <div className="package-emblem"><span>CF</span><i /></div>
              <p className="micro-label">CODEFORGE / TASK PACKAGE</p>
              <h2>{taskPackage.task.title}</h2>
              <p>{taskPackage.task.summary}</p>
              <div className="package-pills">
                <span>{taskPackage.runtime.language.toUpperCase()}</span>
                <span>{taskPackage.task.difficulty}</span>
                <span>v1 CONTRACT</span>
              </div>
              <div className="package-fingerprint">
                <span>STARTING REPOSITORY</span>
                <code>{taskPackage.repository.version}</code>
                <span className="fingerprint-hash">{taskPackage.repository.snapshot_sha256}</span>
              </div>
            </section>
            <section className="package-contents">
              <p className="micro-label">IN THE ARCHIVE</p>
              {[
                ["task-package.json", "Versioned interface and metadata"],
                ["starting_repository/", "Starting source snapshot plus runnable tests"],
                ["tests/feature/ · tests/regression/", "Canonical feature and regression suites"],
                ["reference.patch", "Runnable evaluator implementation"],
                ["challenge_specification.md", "Requirements and acceptance criteria"],
                ["validation/validation_report.json", "Counterfactual red / green evidence"],
                ["environment/", "Runtime, hashes, source manifest, and task schema"],
                ["README.md", "Starting version and run instructions"],
              ].map(([name, description], index) => (
                <div className="package-file" key={name}>
                  <span className="file-index">0{index + 1}</span>
                  <div><b>{name}</b><small>{description}</small></div>
                  <span className="file-check">✓</span>
                </div>
              ))}
              <div className="export-exclusions">
                <label className="exclusion-label" htmlFor="export-exclusions">
                  Exclude files from the starter repository
                </label>
                <textarea
                  id="export-exclusions"
                  className="source-exclusion-input"
                  value={exportExcludedPathsText}
                  placeholder={"docs/internal-notes.md\nexamples/"}
                  onChange={(event) => {
                    setExportExcludedPathsText(event.target.value);
                    setExportResult(null);
                    setExportError("");
                  }}
                  rows={3}
                />
                <p className="small-muted">
                  These local-only exclusions are separate from AI exclusions.
                  Task evidence, implementation files, tests, and dependency
                  manifests required to run the task cannot be omitted.
                </p>
              </div>
              <div className="export-action">
                <button className="button button-lime button-wide" type="button" onClick={handleExport} disabled={exporting}>
                  {exporting ? "Packing validated task…" : "Export standalone ZIP"}
                  <span aria-hidden="true">↓</span>
                </button>
                {taskPackage.runtime.language === "python" && repository?.base_commit && (
                  <button
                    className="button button-outline button-wide"
                    type="button"
                    onClick={handleHarborExport}
                    disabled={exporting}
                  >
                    {exporting ? "Building Harbor task…" : "Optional Harbor task ZIP"}
                    <span aria-hidden="true">↓</span>
                  </button>
                )}
                {exportError && <p className="error-banner" role="alert">{exportError}</p>}
                {exportResult?.export?.filename && (
                  <button
                    className="download-link"
                    disabled={downloadingExport}
                    onClick={() => handleDownloadExport(exportResult.export)}
                    type="button"
                  >
                    <span>✓</span>
                    <span><b>{downloadingExport ? "Preparing download…" : "Package ready"}</b><small>{exportResult.export.filename} · {formatBytes(exportResult.export.file_size_bytes)} · {exportResult.export.omitted_path_count || 0} paths omitted</small></span>
                    <span aria-hidden="true">↗</span>
                  </button>
                )}
                {harborExportResult?.export?.filename && (
                  <>
                    <button
                      className="download-link"
                      disabled={downloadingExport}
                      onClick={() => handleDownloadExport(harborExportResult.export)}
                      type="button"
                    >
                      <span>✓</span>
                      <span>
                        <b>{downloadingExport ? "Preparing download…" : "Harbor package ready"}</b>
                        <small>
                          {harborExportResult.export.filename}
                          {" · commit "}
                          {harborExportResult.export.base_commit.slice(0, 12)}
                          {" · "}
                          {formatBytes(harborExportResult.export.file_size_bytes)}
                        </small>
                      </span>
                      <span aria-hidden="true">↗</span>
                    </button>
                    <button
                      className="button button-outline button-wide"
                      type="button"
                      onClick={handleHarborLint}
                      disabled={harborLintBusy}
                    >
                      {harborLintBusy ? "Running Harbor lint…" : "Lint this package with Harbor"}
                    </button>
                    {harborLintError && <p className="error-banner" role="alert">{harborLintError}</p>}
                    {harborLintReport && (
                      <div className={`harbor-lint-report ${harborLintReport.status}`}>
                        <b>
                          {harborLintReport.status === "passed"
                            ? "Harbor lint passed"
                            : "Harbor lint found issues"}
                        </b>
                        <small>{harborLintReport.command} · exit code {harborLintReport.exit_code}</small>
                        {(harborLintReport.stdout || harborLintReport.stderr) && (
                          <details className="check-output">
                            <summary>Show Harbor lint output</summary>
                            <pre>{[harborLintReport.stdout, harborLintReport.stderr].filter(Boolean).join("\n\n")}</pre>
                          </details>
                        )}
                      </div>
                    )}
                    {candidates.length > 1 && (
                      <button
                        className="button button-outline button-wide"
                        type="button"
                        onClick={handleNextCandidate}
                      >
                        Choose a different candidate
                        <span aria-hidden="true">→</span>
                      </button>
                    )}
                  </>
                )}
              </div>
            </section>
          </div>
        )}
      </>
    );
  }

  const currentLabel = WORKSPACE_SECTIONS.find((item) => item.id === section)?.label || "Overview";
  const dockerReady = backendCapabilities?.docker_ready === true;
  const dockerEngineReady = backendCapabilities?.docker_engine_available === true;
  const engineStatusClass = backendStatus === "connected"
    ? dockerReady ? "connected" : "unavailable"
    : backendStatus;
  const engineStatusLabel = backendStatus === "connected"
    ? dockerReady
      ? "WORKSPACE + DOCKER READY"
      : dockerEngineReady
        ? "DOCKER RUNNER IMAGES NEEDED"
        : "DOCKER ENGINE OFFLINE"
    : backendStatus === "checking" ? "CONNECTING…" : "WORKSPACE OFFLINE";
  const enginePillLabel = backendStatus === "connected"
    ? dockerReady
      ? "Docker ready"
      : dockerEngineReady
        ? "Runner images needed"
        : "Docker unavailable"
    : backendStatus === "checking" ? "Connecting" : "Workspace offline";

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <button className="brand-lockup" type="button" onClick={() => setSection("overview")}>
          <span className="brand-icon"><i /><i /><i /></span>
          <span><b>CODEFORGE</b><small>TASK FACTORY</small></span>
        </button>
        {demoMode === "deterministic" && (
          <div className="error-banner" role="status">
            DEMO MODE — Deterministic local fixture, not live AI generation
          </div>
        )}
        <label className="micro-label" htmlFor="demo-mode">GENERATION MODE</label>
        <select
          id="demo-mode"
          value={demoMode}
          onChange={(event) => {
            setDemoMode(event.target.value);
            setCandidates([]);
            setSelectedCandidate(null);
            setTaskPackage(null);
            setValidationReport(null);
            setExportResult(null);
            setTaskError("");
          }}
        >
          <option value="live">Live AI provider</option>
          <option value="deterministic">Deterministic local demo fixture</option>
        </select>
        <div className="sidebar-workspace">
          <span className="micro-label">WORKSPACE</span>
          {WORKSPACE_SECTIONS.map((item) => (
            <button
              className={`sidebar-link${section === item.id ? " active" : ""}`}
              key={item.id}
              type="button"
              aria-current={section === item.id ? "page" : undefined}
              onClick={() => setSection(item.id)}
            >
              <span className="sidebar-icon">{item.icon}</span>
              <span>{item.label}</span>
              {item.id === "repository" && repository && <i className="nav-indicator" />}
              {item.id === "validation" && validationReport?.status === "passed" && <i className="nav-indicator" />}
            </button>
          ))}
        </div>
        <div className="sidebar-bottom">
          <div className={`connection-mini ${engineStatusClass}`}>
            <span className="connection-light" />
            <span>{engineStatusLabel}</span>
          </div>
          <p>Evidence-Locked Feature Task<br />Strategy · v1.0</p>
        </div>
      </aside>

      <div className="workspace">
        <header className="topbar">
          <div className="breadcrumb"><span>STUDIO</span><i>/</i><b>{currentLabel}</b></div>
          <div className="topbar-right">
            <span className={`engine-pill ${engineStatusClass}`}>
                <i /> {enginePillLabel}
            </span>
            {authRequired && authToken && (
              <>
                {authUser && <span className="repo-chip">{authUser.username}</span>}
                <button className="text-button" onClick={handleSignOut} type="button">
                  Sign out
                </button>
              </>
            )}
            {repository && <span className="repo-chip"><span>⌘</span>{repository.filename}</span>}
            <button className="avatar" type="button" aria-label="Open overview" onClick={() => setSection("overview")}>CF</button>
          </div>
        </header>
        <div className="mobile-tabs" aria-label="Workspace navigation">
          {WORKSPACE_SECTIONS.map((item) => (
            <button
              className={section === item.id ? "active" : ""}
              key={item.id}
              type="button"
              onClick={() => setSection(item.id)}
            >
              {item.label}
            </button>
          ))}
        </div>
        <main className="main-content">
          {section !== "overview" && section !== "settings" && renderPipeline()}
          {section === "overview" && renderOverview()}
          {section === "repository" && renderRepository()}
          {section === "task" && renderTaskStudio()}
          {section === "validation" && renderValidation()}
          {section === "package" && renderPackage()}
          {section === "settings" && (
            <WorkspaceSettings
              backendStatus={backendStatus}
              health={backendCapabilities}
              onRefresh={handleRefreshHealth}
              refreshing={refreshingHealth}
            />
          )}
        </main>
        <footer className="workspace-footer">
          <span>CODEFORGE <i>×</i> EVIDENCE-LOCKED TASKS</span>
          <span>Every package carries its proof.</span>
        </footer>
      </div>
    </div>
  );
}

function PageIntro({ eyebrow, title, description, action }) {
  return (
    <section className="page-intro">
      <div>
        <p className="eyebrow"><span className="eyebrow-line" /> {eyebrow}</p>
        <h1>{title}</h1>
        <p>{description}</p>
      </div>
      {action}
    </section>
  );
}

function Metric({ label, value }) {
  return <div className="metric"><span>{label}</span><b>{value}</b></div>;
}

function Prerequisite({ title, action }) {
  return (
    <div className="prerequisite">
      <span className="prerequisite-mark">↗</span>
      <div><h3>{title}</h3><p>Complete the previous stage to keep the task grounded and verifiable.</p></div>
      <button className="button button-outline" type="button" onClick={action}>Go to previous stage</button>
    </div>
  );
}

function EmptyState({ mark, title, text, action, onClick }) {
  return (
    <div className="empty-state">
      <span className="empty-mark">{mark}</span>
      <h3>{title}</h3>
      <p>{text}</p>
      <button className="button button-outline" type="button" onClick={onClick}>{action} <span>↗</span></button>
    </div>
  );
}

function TaskPreview({ taskPackage, onValidate }) {
  const task = taskPackage.task;
  return (
    <section className="task-contract">
      <div className="contract-heading">
        <div>
          <p className="micro-label">TASK CONTRACT · {taskPackage.schema_version}</p>
          <h2>{task.title}</h2>
          <p>{task.summary}</p>
        </div>
        <span className="difficulty difficulty-medium">{task.difficulty}</span>
      </div>
      {task.distinctive_angle && (
        <div className="contract-angle"><span>↗ WHY THIS TASK IS DISTINCTIVE</span>{task.distinctive_angle}</div>
      )}
      <div className="contract-columns">
        <div>
          <h3>Requirements</h3>
          <ul className="contract-list">
            {task.requirements.map((item) => <li key={item}><span>+</span>{item}</li>)}
          </ul>
        </div>
        <div>
          <h3>Acceptance criteria</h3>
          <ul className="contract-list">
            {task.acceptance_criteria.map((item) => <li key={item}><span>✓</span>{item}</li>)}
          </ul>
        </div>
      </div>
      <div className="contract-evidence">
        <span className="micro-label">SOURCE EVIDENCE</span>
        <div>{task.evidence.map((path) => <code key={path}>{path}</code>)}</div>
      </div>
      <div className="contract-proof-row">
        <div><b>{taskPackage.tests.feature_files.length}</b><span>feature test file</span></div>
        <div><b>{taskPackage.tests.regression_files.length}</b><span>regression test file</span></div>
        <div><b>{taskPackage.implementation.affected_files.length}</b><span>affected source files</span></div>
        <div><b>{taskPackage.repository.snapshot_sha256.slice(0, 12)}</b><span>source fingerprint</span></div>
      </div>
      <details className="reference-details">
        <summary>Inspect reference patch <span>Evaluator reference · not for the solving agent</span></summary>
        <pre>{taskPackage.reference_patch}</pre>
      </details>
      <div className="contract-footer">
        <p><b>Next:</b> prove the feature tests go red on the baseline and green on this reference patch.</p>
        <button className="button button-lime" type="button" onClick={onValidate}>Validate this task <span>↗</span></button>
      </div>
    </section>
  );
}

function ValidationResults({ report, onRerun, validating }) {
  return (
    <section className={`validation-results ${report.status}`}>
      <div className="results-topline">
        <div className="results-score">
          <span>{report.score}</span><small>/ 100</small>
        </div>
        <div className="results-title">
          <p className="micro-label">COUNTERFACTUAL QUALITY SCORE</p>
          <h2>{report.status === "passed" ? "This task is proven." : "This task needs another pass."}</h2>
          <p>{report.passed_checks} of {report.total_checks} proof checks passed against the starting snapshot.</p>
        </div>
        <span className={`result-status ${report.status}`}>{report.status === "passed" ? "PROVEN" : "NOT PROVEN"}</span>
      </div>
      <div className="check-list">
        {report.checks.map((check, index) => {
          const checkStatus = check.status || (check.passed ? "passed" : "failed");
          return (
            <article className={`check-row ${checkStatus}`} key={check.id}>
              <span className="check-number">0{index + 1}</span>
              <span className="check-mark">
                {checkStatus === "warning" ? "!" : check.passed ? "✓" : "×"}
              </span>
              <div className="check-copy">
                <b>{check.label}</b>
                <small>{check.explanation || (
                  check.evidence?.status
                    ? `${check.evidence.status} · ${check.evidence.passed} passed · ${check.evidence.failed} failed`
                    : check.id === "regression-tests-protect-existing-behavior"
                      ? `Baseline: ${check.evidence.starting_version.status} · Reference: ${check.evidence.reference_version.status}`
                      : check.id === "repository-suite-remains-green"
                        ? `Baseline: ${check.evidence.starting_version.status} · Reference: ${check.evidence.reference_version.status}`
                        : `${check.evidence?.changed_files?.length || 0} reference file(s) checked`
                )}</small>
                {check.expected !== undefined && (
                  <details className="check-output">
                    <summary>Expected and actual result</summary>
                    <pre>{`Expected: ${typeof check.expected === "string" ? check.expected : JSON.stringify(check.expected)}\nActual: ${typeof check.actual === "string" ? check.actual : JSON.stringify(check.actual)}`}</pre>
                  </details>
                )}
                {(check.evidence?.stdout || check.evidence?.stderr) && (
                  <details className="check-output">
                    <summary>Show runner output</summary>
                    <pre>{[check.evidence.stdout, check.evidence.stderr].filter(Boolean).join("\n\n")}</pre>
                  </details>
                )}
              </div>
              <span className="check-result">{checkStatus.toUpperCase()}</span>
            </article>
          );
        })}
      </div>
      {report.warnings?.map((warning) => <p className="warning-note" key={warning}>! {warning}</p>)}
      {report.optional_mutation_evidence && (
        <div className="mutation-evidence">
          <p className="micro-label">OPTIONAL MUTATION EVIDENCE</p>
          <b>
            {report.optional_mutation_evidence.mutation_score === null
              ? report.optional_mutation_evidence.status.replaceAll("_", " ")
              : `${report.optional_mutation_evidence.mutation_score}% mutation score`}
          </b>
          <small>
            {report.optional_mutation_evidence.killed} killed ·{" "}
            {report.optional_mutation_evidence.survived} survived ·{" "}
            {report.optional_mutation_evidence.untested} untested
            {report.optional_mutation_evidence.reason
              ? ` · ${report.optional_mutation_evidence.reason}`
              : ""}
          </small>
        </div>
      )}
      <div className="validation-bottom">
        <span>Snapshot <code>{report.repository.version}</code></span>
        <button className="button button-outline" type="button" onClick={onRerun} disabled={validating}>
          {validating ? "Running…" : "Re-run checks"}
        </button>
      </div>
    </section>
  );
}

function WorkspaceSettings({ backendStatus, health, onRefresh, refreshing }) {
  const dockerLabel = backendStatus !== "connected"
    ? "Unavailable"
    : health?.docker_ready
      ? "Ready"
      : health?.docker_message || "Not ready";
  const aiLabel = backendStatus !== "connected"
    ? "Unavailable"
    : health?.ai_configured
      ? "Configured"
      : "Not configured";
  return (
    <>
      <PageIntro
        eyebrow="WORKSPACE"
        title="Settings"
        description="Review live service readiness and the server-managed workspace configuration."
        action={(
          <button
            className="button button-outline"
            disabled={refreshing}
            onClick={onRefresh}
            type="button"
          >
            {refreshing ? "Checking…" : "Refresh status"}
          </button>
        )}
      />
      <section className="overview-grid">
        <article className="section-card">
          <p className="micro-label">SERVICE HEALTH</p>
          <h2>Backend and runners</h2>
          <div className="metric-row">
            <Metric label="Backend" value={backendStatus === "connected" ? "Online" : backendStatus === "checking" ? "Checking" : "Offline"} />
            <Metric label="Docker" value={dockerLabel} />
          </div>
          {health?.docker_message && (
            <p className="small-muted">{health.docker_message}</p>
          )}
        </article>
        <article className="section-card">
          <p className="micro-label">AI PROVIDER</p>
          <h2>{aiLabel}</h2>
          <div className="metric-row">
            <Metric label="Model" value={health?.ai_model || health?.openrouter_model || "—"} />
            <Metric label="Candidate tokens" value={health?.ai_generation_limits?.candidate_max_tokens?.toLocaleString() || "—"} />
          </div>
          <p className="small-muted">
            Provider: {health?.ai_provider || "—"}. Credentials are configured only on the backend and are never displayed here.
          </p>
        </article>
        <article className="section-card">
          <p className="micro-label">ACCESS</p>
          <h2>{health?.authentication_required ? "Authentication required" : "Local development mode"}</h2>
          <div className="metric-row">
            <Metric label="Registration" value={health?.registration_enabled ? "Enabled" : "Disabled"} />
            <Metric label="Task package format" value="codeforge.task.v1" />
          </div>
          <p className="small-muted">
            Authentication and registration behavior are controlled by the backend environment.
          </p>
        </article>
      </section>
    </>
  );
}

export default App;
