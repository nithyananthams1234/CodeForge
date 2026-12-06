# CodeForge Project Handoff

> **Copy/paste handoff for another Copilot**
>
> You are continuing work on the CodeForge repository at `D:\Projects\CodeForge`.
> Read this document and the root `README.md` before changing anything. CodeForge
> is an AI-assisted software task factory. The Innodata AI Hackathon submission
> path currently targets only `pallets/click`, pinned to a full Git commit, and
> exports validated Harbor v0.25.x tasks. Preserve the existing upload/task
> workflows, privacy safeguards, task validation gates, and authentication
> behavior. Do not claim Harbor lint or `nop`/`oracle` succeeded unless those
> checks actually ran. Docker is available, and the pinned Click baseline has
> passed in the Docker-backed runner. Harbor 0.25.0 is installed in an isolated
> tool environment; the CLI version and lint help were verified, but no real
> task ZIP has been linted and no Harbor trials have run. Do not expose, copy,
> or print `backend/.env` or any credentials. Make surgical changes and run the
> relevant backend and frontend tests after editing.

## 1. What the application is

CodeForge is a local-first web application for turning a source repository
into an evidence-backed coding-agent task. It has two related product paths:

1. **Task Factory (preferred):** inspect a source snapshot, generate feature
   candidates, create a reference patch plus tests, validate the tests against
   the original and patched repository in disposable Docker environments, and
   export a verified task package.
2. **Legacy challenge tools:** older endpoints generate free-form challenge
   ideas, tests, reference solutions, quality reports, and a legacy ZIP. They
   remain available for compatibility, but the unvalidated legacy export route
   is intentionally disabled.

For the Innodata AI Hackathon, the preferred path is constrained to
`pallets/click` and Harbor. It does not currently implement the hackathon
runtime for `zod` or `jsoncpp`.

## 2. Current hackathon status

- The UI can request a pinned clone from the one allowed Click remote:
  `https://github.com/pallets/click.git`.
- A full 40-character commit SHA is required. The UI is prefilled with Click
  8.5.1's release commit:
  `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`.
- The clone helper was exercised: that SHA cloned successfully, the `origin`
  URL matched, the checkout was clean, and 43 existing Python test files were
  found.
- The pinned checkout passed its Docker-backed baseline: **2,434 passed,
  24 skipped, 31,000 stress cases deselected by Click's own pytest config, and
  1 expected failure**. The checkout remained clean at the requested SHA.
- The live `/api/repository/clone-click` endpoint also accepted that exact
  commit and returned the same passing baseline report.
- `dependency_restore.py` now exports the locked `tests` group from Click's
  `uv.lock`, installs the Click checkout metadata without resolving runtime
  dependencies again, and fingerprints both lock manifests.
- The Python test runner keeps general `/tmp` mounted `noexec` and directs
  pytest fixtures to a separate, bounded executable tmpfs. The runner image
  and Harbor task image include `less`, which Click's existing pager tests
  require.
- Candidate generation requests exactly five tasks and rejects unusable or
  strongly overlapping candidates.
- A Harbor task ZIP can be exported only after CodeForge's validation approval
  exists for that exact task and repository snapshot.
- The Harbor exporter checks that the current working tree is clean, the
  upstream origin is Click, the commit matches the task, and the repository
  fingerprint did not change.
- Harbor tasks explicitly use a separate verifier environment. The backend
  health response reports the Harbor CLI version and whether it is in the
  required 0.25.x series.
- The Task package page can run `harbor lint --json` against the generated
  Harbor ZIP in a bounded temporary extraction. The extracted archive is path,
  symlink, file-count, and size checked before the CLI is invoked.
- Harbor task ZIPs contain a pinned `task.toml` baseline, Dockerfile, task
  instruction, oracle solution patch, verifier, fail/pass test manifests, and
  CodeForge validation evidence.
- The checked-in implementation does **not** create fake sample tasks or
  fabricate Harbor logs. The actual five tasks still need to be generated,
  validated, exported, extracted into five separate task directories, and run
  using Harbor.
- Harbor **0.25.0** is installed in an isolated user tool environment. Its
  version and `harbor lint --help` were verified via the Python console-script
  entry point because Windows Application Control blocks the generated
  `harbor.exe`. The backend health/lint launcher now uses the adjacent venv
  Python interpreter when available. This is not evidence that any task lint
  or Harbor trial passed.
- The Submission readiness workspace replaces provider-key and backend-URL
  diagnostics with source, Docker, Harbor version, export, validation, and
  independent-trial status. It never marks no-op/oracle evidence complete
  without actual recorded trial data.
- Latest checked tests: backend `97 passed, 1 skipped`; frontend unit tests
  `4 passed`; Playwright e2e `3 passed`; frontend lint and production build
  passed. The opt-in multi-runtime Docker fixture test remains skipped; the
  pinned Click baseline was run separately and passed.

## 3. Architecture at a glance

```text
Browser (React + Vite)
  ├─ repository intake / Click clone
  ├─ privacy preview + consent
  ├─ task candidate and package workflow
  ├─ validation report UI
  └─ download CodeForge or Harbor ZIP
          │ JSON / multipart HTTP
          ▼
FastAPI backend (backend/app/main.py)
  ├─ auth, ownership, request quotas, upload/export limits
  ├─ repository analysis and source privacy filters
  ├─ OpenRouter-based task generation
  ├─ task schema, validation, approval, export
  ├─ Docker-backed Python/Node/native runners
  └─ SQLite + local upload/export directories
          │
          ├─ backend/uploads/<repository UUID>
          ├─ backend/exports/<generated ZIP>
          └─ backend/task_factory.sqlite3
```

The browser does not call the model provider directly. AI requests go through
the backend. The backend keeps model credentials out of browser code and asks
for explicit source-sharing consent before candidate/package generation.

## 4. Repository layout and responsibility

### Root

- `README.md` — setup, system requirements, operating instructions, privacy and
  deployment notes, test commands, and the Innodata/Harbor workflow.
- `PROJECT_HANDOFF.md` — this Copilot-oriented architecture and continuation
  guide.
- `backend/` — Python API, task-factory logic, test runners, tests, persistent
  application data, and generated ZIP output.
- `frontend/` — React/Vite user interface, unit tests, Playwright e2e tests,
  static assets, and npm configuration.
- `node-test-demo/` — small Node test demonstration project; not the
  hackathon's chosen repository.
- `storage/` — application/runtime storage area; inspect before repurposing.

### Backend files and directories

- `backend/app/main.py` — FastAPI application, middleware, settings, API
  routes, upload/download/delete handling, and auth/resource ownership checks.
- `backend/app/schemas/codeforge.task.v1.schema.json` — JSON Schema for the
  versioned CodeForge task contract.
- `backend/app/services/` — service modules detailed below.
- `backend/app/routes/__init__.py`, `backend/app/utils/__init__.py` — package
  placeholders; API routes are currently declared directly in `main.py`.
- `backend/tests/` — Python unit/API tests plus opt-in Docker integration tests.
- `backend/docker/python-runner/Dockerfile` — Python 3.12/pytest runner image.
- `backend/docker/node-runner/Dockerfile` — Node 22 runner image.
- `backend/scripts/verify_task_package.py` — offline verification of an
  extracted CodeForge package's schema, hashes, validation evidence, and test
  copies. It does not run repository code.
- `backend/uploads/` — uploaded ZIP extractions and Click clones, each normally
  under a UUID directory. Do not treat this as source code.
- `backend/exports/` — downloadable generated ZIPs.
- `backend/task_factory.sqlite3` and SQLite WAL/SHM companions — local
  persistence for approvals, auth ownership, and request usage. Do not delete
  or replace live data casually.
- `backend/.env.example` — safe configuration template. A local
  `backend/.env` also exists; never copy its contents into documentation, chat,
  source control, or generated task archives.
- `backend/requirements.txt` — pinned Python application dependencies.
- `backend/test_gemini.py` and `gemini_service.py` — Gemini connection helper
  experiments; the main task-factory flow uses OpenRouter.

### Frontend files

- `frontend/src/main.jsx` — mounts the React application.
- `frontend/src/App.jsx` — app state, authentication, API calls, page sections,
  repository/task/validation/export workflows, Harbor lint controls, submission
  readiness dashboard, and shared UI components. Provider credentials and the
  backend URL are intentionally not shown in the UI.
- `frontend/src/App.css`, `frontend/src/index.css` — application styling.
- `frontend/src/taskPayloads.js` — small helpers for authenticated headers and
  validation/export request bodies.
- `frontend/src/assets/` — Vite/React images and static assets.
- `frontend/index.html` — Vite HTML entry point.
- `frontend/vite.config.js` — React and Tailwind Vite plugins.
- `frontend/playwright.config.js` — browser test setup and local dev server.
- `frontend/package.json` / `package-lock.json` — npm scripts and locked
  dependencies.
- `frontend/tests/taskPayloads.test.js` — Node built-in unit tests for payload
  helpers.
- `frontend/e2e/task-workflow.spec.js` — mocked API end-to-end flows, including
  the Click clone and Harbor-export UI flow. It does not contact OpenRouter or
  the real backend.

## 5. Backend service catalog

The following are the service modules under `backend/app/services/`.

### Task factory and Harbor output

- `task_factory.py` — source fingerprint/repository identity, source preview,
  evidence validation, five candidate generation, candidate-overlap checking,
  and task-package generation through OpenRouter.
- `task_schema.py` — Pydantic models and JSON Schema-backed normalization and
  validation for `codeforge.task.v1`.
- `task_validation.py` — validates task package identity and patch paths, then
  runs the baseline suite, feature tests before/after the patch, regression
  tests before/after, and the full suite after the patch in disposable copies.
- `task_approval_store.py` — stores an expiring approval bound to repository
  ID, exact task package digest, snapshot fingerprint, and passing report.
- `task_package_exporter.py` — exports the original CodeForge ZIP format:
  task manifest, starting source, tests, reference patch, source/runtime
  manifests, and validation evidence. Sensitive paths and content are scanned.
- `click_repository.py` — validates a full commit SHA and clones only the
  fixed Click remote; confirms the checked-out SHA.
- `harbor_task_exporter.py` — builds one Harbor v0.25-compatible task ZIP for
  a clean, validated Click clone. It creates `task.toml`, `instruction.md`,
  `environment/Dockerfile`, `solution/solve.sh`, `tests/test.sh`,
  `fail_to_pass.json`, `pass_to_pass.json`, and an evidence report.
- `harbor_task_linter.py` — safely extracts a generated Harbor ZIP and runs the
  installed Harbor CLI linter with bounded output and timeout. On Windows it
  can invoke an installed console entry point through its adjacent venv Python
  when the generated executable is blocked. It does not run an agent or start
  a sandbox.
- `task_mutation_validation.py` — optional feature-test mutation evidence.
  Mutation evidence is supplementary and does not replace the required
  baseline/reference/regression checks.

### Repository inspection, privacy, and runtimes

- `repository_analyzer.py` — inventories files, language counts, project
  markers, and project types.
- `language_support.py` — recognizes source extensions and finds a likely
  project root. Detection is broader than runnable support.
- `source_privacy.py` — normalizes exclusions; filters repository paths and
  previews; detects sensitive path names and secret-like content; scans source
  files and archive streams.
- `dependency_restore.py` — prepares dependency caches in disposable setup
  containers for supported Python/Node/Java/Go project manifests, including
  uv-locked Python test dependencies.
- `unified_test_runner.py` — common adapter selecting Python, Node, Java, or Go
  execution and normalizing result objects.
- `test_runner.py` — Python repository tests in the Python runner container.
- `node_test_runner.py` — Node.js repository tests in the Node runner.
- `native_test_runner.py` — Java/Maven and Go test setup, execution, and
  result parsing.
- `output_limits.py` — bounded child-process output capture, timeout handling,
  and response truncation.

The analyzer also recognizes other languages (including C/C++), but those are
not all executable through the current task validation pipeline. The selected
hackathon target is Python Click, avoiding a claim that C++ `jsoncpp` is
currently supported.

### AI and legacy challenge generation

- `openrouter_service.py` — loads the OpenRouter key/model from environment and
  creates the OpenAI-compatible client; includes a real connectivity test.
- `gemini_service.py` — separate Gemini client/connection helper, not the
  primary factory provider.
- `challenge_generator.py` — legacy repository challenge idea generation.
- `challenge_builder.py` — turns a legacy challenge idea into a structured
  Markdown challenge.
- `reference_solution_generator.py` — collects relevant source and generates
  a legacy reference solution.
- `test_case_generator.py` — generates legacy challenge test-case content.
- `quality_report_generator.py` — checks challenge completeness and creates a
  quality report.
- `challenge_exporter.py` — legacy challenge ZIP exporter. This is separate
  from the validated task-factory exporters.

### Mutation, retention, auth, and request usage

- `mutation_engine.py` — finds/applies supported Python mutations and runs
  legacy mutation tests.
- `node_mutation_engine.py` — JavaScript/Node mutation testing.
- `auth_store.py` — SQLite-backed local/required auth mode, password hashing,
  signed bearer sessions, and resource-owner records.
- `usage_store.py` — SQLite-backed rolling request quotas by subject/category.
- `retention.py` — validates the retention-days setting and cleans old upload
  and export files when the API starts.
- `file_cleanup.py` — retries read-only Git file removal for repository
  deletion, failed-clone cleanup, and retention.

## 6. API surface

All routes are declared in `backend/app/main.py`. Key current routes:

### Core and auth

- `GET /` — basic service response.
- `GET /api/health` — backend status/capabilities (does not make a paid model
  request).
- `GET /api/task-factory/schema` — returns the CodeForge task JSON Schema.
- `POST /api/auth/register`, `POST /api/auth/login` — account operations when
  auth configuration allows them.
- `GET /api/ai/test` — performs a real OpenRouter request and may consume
  model quota.

### Repository and task-factory workflow

- `POST /api/repository/upload` — validates/extracts a repository ZIP safely.
- `POST /api/repository/clone-click` — clones the fixed Click remote at the
  requested full SHA and requires its baseline test suite to pass.
- `GET /api/repository/{id}/analyze` — returns repository analysis.
- `POST /api/repository/{id}/task-factory/source-preview` — prepares a local,
  filtered preview before AI consent.
- `POST /api/repository/{id}/task-factory/candidates` — requires explicit
  source consent and generates five distinct candidate tasks.
- `POST /api/repository/{id}/task-factory/package` — generates one patch-backed
  task contract from a selected candidate.
- `POST /api/repository/{id}/task-factory/validate` — runs required
  counterfactual checks and stores approval only for the exact task.
- `POST /api/repository/{id}/task-factory/export` — exports validated
  CodeForge package.
- `POST /api/repository/{id}/task-factory/export-harbor` — exports validated
  Click-only Harbor task.
- `POST /api/repository/{id}/task-factory/harbor-lint` — runs Harbor's static
  linter against the exact approved Harbor export; does not execute agent code.
- `GET /api/exports/{filename}/download`, `DELETE /api/exports/{filename}` —
  download/delete an export.
- `DELETE /api/repository/{id}` — deletes a repository and its task approvals.

### Legacy/optional routes

- `POST /api/repository/{id}/quality-report`
- `POST /api/repository/{id}/run-tests`
- `POST /api/repository/{id}/mutation-test`
- `POST /api/repository/{id}/node-mutation-test`
- `POST /api/repository/{id}/generate-challenges`
- `POST /api/repository/{id}/generate-solution`
- `POST /api/challenges/generate-tests`
- `POST /api/challenges/build`
- `POST /api/repository/{id}/export-challenge` returns `410 Gone` because it
  bypasses the validated task approval gate.

Handled HTTP and request-validation failures use a standard JSON error
envelope; `detail` is retained for compatibility with existing frontend code.
Authenticated mode checks repository/export ownership. Local development mode
is convenient but must not be used on a public deployment.

## 7. Data and control flow

### A. Select a baseline

In the repository page, use **Verify Click baseline** and provide a complete
40-character commit SHA. The service uses a fixed upstream URL, checks out the
commit detached, runs the existing suite through the Docker-backed unified
runner, and removes the cloned directory if cloning or baseline validation
fails. ZIP uploads still work for ordinary CodeForge but do not have Git
provenance and cannot pass Harbor export checks.

### B. Review source and consent

Source preview is local. It applies default sensitive-file filters and user
exclusions before displaying source excerpts. The user must explicitly consent
before AI candidate/package generation. A preview/exclusion change should
require fresh review and consent.

### C. Generate five candidates

OpenRouter receives repository metadata, allowed source excerpts, and evidence
inventories. Candidates must identify real paths/symbols; server-side evidence
checks reject fabricated paths or symbols. The factory requires five usable
results and compares behavior text to catch heavily overlapping variations.
This similarity check is a guardrail, not a substitute for human review of
task novelty.

### D. Build and validate one task at a time

The task package includes:

- title, problem statement, requirements, acceptance criteria, difficulty;
- repository identity and runtime contract;
- evidence paths and affected files;
- one unified reference patch;
- one executable feature test and one executable regression test.

Validation uses disposable copies, leaving the uploaded/clone source untouched:

1. Run the existing baseline suite.
2. Run feature tests on untouched source; they must fail from assertion failures
   (not setup/import errors).
3. Run regression tests on untouched source; they must pass.
4. Apply the reference patch to a second copy.
5. Run feature tests and regression tests on the patched copy; both must pass.
6. Run the complete test suite after the patch; it must pass.

Only a fully passing report is stored as an expiring approval for that exact
task ID, task JSON digest, and repository fingerprint.

### E. Export and Harbor evaluation

The Harbor exporter rechecks approval, repository fingerprint, `origin`, clean
Git status, runtime, and full base commit. It emits one task directory inside a
ZIP. The Dockerfile checks out that exact Click commit, installs bash, a pinned
pytest, and Click. The verifier runs the generated feature/regression tests
and Click's complete existing test suite, writing reward `1` only if all pass,
otherwise `0`. The no-op run should therefore produce `0`, and the oracle
solution patch should produce `1`.

Generate and extract five separate Harbor ZIPs; do not merge their task files
into a single directory. Preserve both Harbor output folders for each task.

## 8. Environment and setup

### Backend

Requirements are Python 3.10+ and Docker Desktop (or compatible Docker engine).
From PowerShell:

```powershell
Set-Location D:\Projects\CodeForge\backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` locally and add your own `OPENROUTER_API_KEY`. Never paste a key
into the source code, task files, screenshots, this handoff, or another Copilot
conversation. The default model is configured by `OPENROUTER_MODEL`.

Build the project runner images from the root:

```powershell
Set-Location D:\Projects\CodeForge
docker build -t codeforge-python-runner:latest -f backend\docker\python-runner\Dockerfile backend
docker build -t codeforge-node-runner:latest -f backend\docker\node-runner\Dockerfile backend
```

Start the API:

```powershell
Set-Location D:\Projects\CodeForge\backend
uvicorn app.main:app --reload
```

### Frontend

In another PowerShell terminal:

```powershell
Set-Location D:\Projects\CodeForge\frontend
npm install
npm run dev
```

Open the Vite URL (normally `http://localhost:5173`). `VITE_API_URL` can point
the frontend at a different backend.

### Harbor submission runs

Start Docker Desktop and install Harbor 0.25.x in an isolated tool environment:

```powershell
$harborVenv = Join-Path $env:USERPROFILE '.venvs\harbor-0.25'
python -m venv $harborVenv
& (Join-Path $harborVenv 'Scripts\python.exe') -m pip install "harbor==0.25.*"
$env:PATH = "$(Join-Path $harborVenv 'Scripts');$env:PATH"
harbor --version
```

If Windows Application Control blocks `harbor.exe`, the CodeForge health and
lint paths use the venv's adjacent Python interpreter. For manual Harbor runs,
invoke the installed console entry point through that interpreter:

```powershell
$harborPython = Join-Path $harborVenv 'Scripts\python.exe'
$harborEntry = "import sys; from importlib.metadata import entry_points; sys.argv[0] = 'harbor'; next(ep for ep in entry_points(group='console_scripts') if ep.name == 'harbor').load()()"
& $harborPython -c $harborEntry run -p .\submission\tasks\click-feature-1 -a nop -k 1 -o .\submission\results\nop-1 --no-delete -y
```

Extract each Harbor ZIP into its own directory, then run both checks per task:

```powershell
harbor run -p .\submission\tasks\click-feature-1 -a nop -k 1 -o .\submission\results\nop-1 --no-delete -y
harbor run -p .\submission\tasks\click-feature-1 -a oracle -k 1 -o .\submission\results\oracle-1 --no-delete -y
```

Repeat for tasks 2–5 and keep all output directories as evidence.

## 9. Configuration and data safety

Safe configuration template is `backend/.env.example`. The principal variables
include:

- AI: `OPENROUTER_API_KEY`, `OPENROUTER_MODEL`.
- Auth: `CODEFORGE_AUTH_MODE`, `CODEFORGE_AUTH_SECRET`,
  `CODEFORGE_ALLOW_REGISTRATION`, `CODEFORGE_TOKEN_TTL_SECONDS`.
- CORS: `CODEFORGE_CORS_ORIGINS`.
- Uploads/quotas/concurrency: `CODEFORGE_MAX_UPLOAD_BYTES`,
  `CODEFORGE_MAX_EXTRACTED_BYTES`, `CODEFORGE_MAX_FILES`,
  `CODEFORGE_MAX_EXTRACTION_DEPTH`, `CODEFORGE_AI_*`,
  `CODEFORGE_UPLOADS_*`, `CODEFORGE_EXPORTS_*`,
  `CODEFORGE_MAX_CONCURRENT_*`.
- Output/retention: `CODEFORGE_MAX_OUTPUT_BYTES`,
  `CODEFORGE_RETENTION_DAYS`.

Defaults are designed for local development. Before public deployment, use
required auth with a random signing secret of at least 32 bytes, exact CORS
origins, HTTPS, persistent protected storage, and a separate review of Docker
daemon isolation. Do not expose an unauthenticated API or mount a host Docker
socket into an untrusted multi-tenant deployment.

## 10. Tests and validation commands

Backend, from `backend/`:

```powershell
python -m pytest -q tests
python -m compileall -q app tests scripts
python -m pip check
```

Frontend, from `frontend/`:

```powershell
npm test
npm run lint
npm run build
npm run test:e2e
```

The full Docker fixture suite is opt-in:

```powershell
Set-Location D:\Projects\CodeForge\backend
$env:CODEFORGE_DOCKER_E2E = "1"
python -m pytest tests\test_task_validation_docker.py -q
Remove-Item Env:CODEFORGE_DOCKER_E2E
```

## 11. Test file map

- `test_task_factory.py` — source preview, evidence, candidate/package
  generation, schema and red/green validation, CodeForge export.
- `test_harbor_task_export.py` — pinned Click clone command, Harbor ZIP
  structure/metadata, source-origin restrictions, and validation gating.
- `test_click_clone_api.py` — API accepts a baseline only when the mocked
  baseline runner passes, removes failed clones, and deletes read-only Git
  pack files successfully.
- `test_task_validation_docker.py` — opt-in end-to-end Docker validation for
  supported Python/Node/Java/Go fixtures.
- `test_task_schema.py` — schema and task contract rules.
- `test_task_approval_store.py` — expiring approval, digest, and repository
  fingerprint binding.
- `test_task_mutation_validation.py` — optional mutation-test behavior.
- `test_multilanguage_factory.py`, `test_language_support.py` —
  language/runtime detection and supported contracts.
- `test_dependency_restore.py` — dependency plan and restore constraints.
- `test_test_runner.py` — bounded executable pytest fixture area while keeping
  the general temporary mount `noexec`.
- `test_source_privacy.py`, `test_task_privacy_api.py` — sensitive source
  filtering and privacy API behavior.
- `test_auth_store.py`, `test_auth_api.py` — authentication, sessions,
  ownership, and protected routes.
- `test_usage_store.py` — rolling request quota persistence and limits.
- `test_output_limits.py` — bounded output/timeout behavior.
- `test_retention.py` — age-based repository/export cleanup.

## 12. Recommended continuation plan

1. Use **Verify Click baseline** in the UI if a persistent repository record is
   needed; the pinned checkout and suite were already independently verified.
2. Generate five genuinely different Click feature tasks; inspect each
   instruction, patch, feature test, regression protection, and novelty.
3. Validate and export each task; run actual Harbor lint on each export and
   extract them into five distinct directories.
4. Run Harbor `nop` and `oracle` for every task and retain the output logs.
5. Create the required technical explanation and walkthrough video only after
   the real evidence exists.
6. Keep this repository's current tests green and do not claim unrun checks as
   successful.

