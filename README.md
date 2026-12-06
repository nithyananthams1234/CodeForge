# CodeForge — Evidence-Locked Feature Task Factory

CodeForge turns a supplied Python, JavaScript/TypeScript, Java/Maven, or Go
repository into a standalone, versioned feature-development task for evaluating
coding agents. Its defining strategy is **Evidence-Locked Feature Task**: every
task cites real source files, identifies the exact starting snapshot, and must
prove its feature tests go red on the original code and green with a reference
patch while regression checks stay green.

## What makes the strategy different

CodeForge does not export a task just because an AI produced a plausible
prompt. It validates the task against disposable copies of the uploaded
repository and requires:

1. If the repository has a test suite, the original suite passes. Repositories
   without tests can still be evaluated, but receive an explicit warning and
   rely on the generated regression checks for compatibility coverage.
2. The new feature test to fail on the untouched starting version due to an
   assertion failure.
3. The reference patch to apply cleanly and pass the feature test.
4. The regression test to pass both before and after the patch.
5. The complete test suite to pass with the reference implementation.

Only a task with all proof checks passing can be exported.

## Workflow

1. Upload a repository ZIP or import an HTTPS Git repository at a pinned commit;
   review its analysis and source fingerprint.
2. Generate repository-specific feature candidates and select one.
3. Generate a task contract with requirements, acceptance criteria, a reference
   patch, feature tests, and regression tests. Before returning the package,
   CodeForge runs a Docker preflight: regression tests must pass on the starting
   code, feature tests must fail there through assertions only, and both must
   pass after the reference patch is applied. Invalid imports, syntax, symbols,
   signatures, or setup failures reject the generated package.
4. Run baseline and reference checks in disposable Docker containers. Optionally
   mutate supported Python/Node reference code and record whether the generated
   feature tests detect those changes; mutation evidence does not gate validation.
5. Download a standardized ZIP containing the starting repository, canonical
   feature/regression tests, versioned manifest, specification, reference patch,
   validation evidence, runtime hashes, and run instructions. Credential-like
   files and user-selected export exclusions are omitted and recorded in the
   source manifest. The final archive is scanned before it is made available.

The package interface is `codeforge.task.v1`. The starting repository version
uses a Git commit when available; otherwise it uses a deterministic
`snapshot:sha256:<digest>` identity. The hash identifies the original upload;
`environment/source_manifest.json` records any credential-like files omitted
from the exported starter copy and hashes the files actually packaged.

## Repository layout

- `backend/` — FastAPI service, validation runners, and backend tests.
- `frontend/` — React/Vite application and Playwright tests.
- `demo-assets/` — deterministic demo repository ZIP, verified sample package,
  and demo validation reports.
- `submission/` — submission notes, validation evidence, and Windows launch
  scripts.
- `competition-workspace/` — separate local Click checkout; it is preserved
  locally and excluded from the CodeForge Git repository.
- `artifacts/`, uploaded repositories, exports, virtual environments, and
  build/test output are local-only and excluded from Git.

## Requirements

- Python 3.10+ and pip
- Node.js and npm for the frontend
- Docker Desktop (or a compatible Docker engine)
- A Groq API key for the primary AI provider
- An OpenRouter API key if fallback generation is desired

Set `AI_PROVIDER=groq` to use Groq first, with
`GROQ_MODEL=llama-3.3-70b-versatile` by default. If Groq is temporarily
rate-limited, unavailable, or has a network failure, CodeForge uses OpenRouter
only when its key and model are configured. Authentication, credit, and
model-configuration failures do not trigger fallback. Set
`AI_PROVIDER=openrouter` to keep OpenRouter as the primary provider. If
`AI_PROVIDER` is omitted, CodeForge defaults to OpenRouter for compatibility.
Configure `OPENROUTER_MODEL` to select its model. Candidate and task-package
output budgets default to 18,000 tokens each. Override them with
`CODEFORGE_AI_CANDIDATE_MAX_TOKENS` and
`CODEFORGE_AI_TASK_PACKAGE_MAX_TOKENS`; each setting is bounded to 24,000.
These limits include provider reasoning tokens where the selected model counts
reasoning as completion output. The health endpoint reports the selected
provider, model, and limits, never API keys.
Git imports accept HTTPS URLs from `github.com`, `gitlab.com`, and
`bitbucket.org` by default. Configure `CODEFORGE_GIT_ALLOWED_HOSTS` with
comma-separated hostnames to permit additional trusted Git hosts.

## Run locally on Windows

### 1. Configure and start the backend

In PowerShell:

```powershell
Set-Location backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Create `backend/.env` with your own provider credentials:

```text
AI_PROVIDER=groq
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=llama-3.3-70b-versatile
OPENROUTER_API_KEY=your_openrouter_api_key
OPENROUTER_MODEL=baidu/ernie-5.5-flash-preview:free
```

For other settings, copy `backend/.env.example` to `backend/.env` and adjust
values. Never commit the populated `.env` file.

Use the virtual-environment interpreter for all backend commands so the API,
tests, and installed OpenAI SDK use the same Python environment:

```powershell
.\.venv\Scripts\python.exe -c "import sys, openai; print(sys.executable); print(openai.__version__)"
.\.venv\Scripts\python.exe -m pip check
```

`GET /api/health` reports the selected provider and whether its SDK, key, and
model are configured; it never includes credential values.
`GET /api/ai/test` makes one minimal request to the selected primary provider
without using fallback, so it can confirm whether Groq itself is available.
It may consume provider quota.

Build the isolated test-runner images from the repository root:

```powershell
Set-Location ..
docker build -t codeforge-python-runner:latest -f backend/docker/python-runner/Dockerfile backend
docker build -t codeforge-node-runner:latest -f backend/docker/node-runner/Dockerfile backend
```

### 2. Verify Docker Desktop and all task runners

The Docker CLI alone does not mean the engine is ready. Start Docker Desktop,
wait for it to finish starting, then run:

```powershell
docker --version
docker context ls
docker info
docker ps
```

`docker info` must return server information. CodeForge health distinguishes
the CLI, Docker Desktop installation/process, engine, and the four required
runner images. Build the CodeForge images and pull the Java and Go images:

```powershell
docker build -t codeforge-python-runner:latest -f backend/docker/python-runner/Dockerfile backend
docker build -t codeforge-node-runner:latest -f backend/docker/node-runner/Dockerfile backend
docker pull maven:3.9-eclipse-temurin-21
docker pull golang:1.24-bookworm
```

Run a small smoke check in each image (these commands do not mount repository
source):

```powershell
docker run --rm --network=none codeforge-python-runner:latest python --version
docker run --rm --network=none codeforge-node-runner:latest node --version
docker run --rm --network=none maven:3.9-eclipse-temurin-21 mvn --version
docker run --rm --network=none golang:1.24-bookworm go version
```

If `docker info` fails, open Docker Desktop and wait for the Linux engine to be
ready. If the wrong engine is selected, inspect `docker context ls` and switch
to the Docker Desktop context:

```powershell
docker context use desktop-linux
docker info
```

If CodeForge reports missing runner images, rebuild or pull the named images
and refresh the health check. An engine-ready status is distinct from
all-runners-ready status.

### 3. Start the API from the `backend` directory:

```powershell
Set-Location backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload
```

The API is available at `http://127.0.0.1:8001`; its interactive API
documentation is at `http://127.0.0.1:8001/docs`.

### 4. Start the frontend

In a second PowerShell window:

```powershell
Set-Location frontend
npm install
npm run dev
```

Open the Vite URL printed in the terminal (normally
`http://localhost:5173`). To point the frontend at a different backend, set
`VITE_API_URL` before starting Vite.

## Source sharing and privacy

Repository uploads, analysis, and test execution are handled by the local
backend. Before AI generation, the task studio prepares a local source preview.
You can exclude repository-relative files or folders and must explicitly
consent before candidate or task generation. The same consent and source
filtering apply to the legacy repository-backed challenge and solution routes.
Requests include repository metadata and up to 20 reviewed source excerpts (up
to 5,000 characters each). Common credential files (`.env*`, private-key
files, `.netrc`, Docker credentials, and cloud credentials) and source files
matching supported secret patterns are filtered automatically. User-selected
exclusions are omitted from AI-visible repository paths and source excerpts.
This scanning is a safety aid, not a guarantee; do not upload secrets or code
you are not authorized to share with the configured provider. The OpenRouter
key remains on the backend. The formal `codeforge.task.v1` schema is available
at `GET /api/task-factory/schema`.

Export exclusions are independent of AI exclusions and apply only to the
downloaded starter repository. Task evidence, affected implementation files,
generated tests, and detected dependency manifests cannot be excluded. Every
omitted path is recorded in `environment/source_manifest.json`. Legacy
`POST /api/repository/{id}/export-challenge` is disabled because it cannot
prove validation approval; use the validated task-factory export route.

## Executable task runtimes

| Runtime | Project marker | Test environment |
| --- | --- | --- |
| Python 3.12 / pytest | Python source or a Python project marker | pip-compatible `requirements.txt`/`requirements.lock`, `uv.lock` with a `tests` group, and dependency-bearing `pyproject.toml` are restored in a disposable copy. |
| Node.js 22 / `node:test` | `package.json` or JavaScript/TypeScript source | npm lockfiles, pinned Yarn/pnpm lockfiles, and unlocked npm manifests are restored in a disposable copy. |
| Java 21 / Maven | Root-level `pom.xml` | Maven restores project dependencies in a disposable copy before offline test execution. |
| Go 1.24 / `go test` | Root-level `go.mod` | Go restores modules in a disposable copy before offline test execution. |

Dependency preparation uses non-root, resource-limited setup containers with
read-only source mounts and dedicated writable dependency/cache outputs.
Python tests write fixtures to a bounded executable tmpfs while the general
`/tmp` mount remains `noexec`; the runner image includes `less` for CLI pager
tests, as do exported Harbor environments.
Preparation requires network access to fetch declared packages; test containers
run with networking disabled. uv dependencies are exported from the pinned
`uv.lock` using the `tests` group and a pinned uv installer. Poetry and Pipenv
lockfiles, Pipfiles, conflicting Python lockfiles, multiple simultaneous Node
lockfiles, and Yarn/pnpm lockfiles without an exact matching `packageManager`
version are rejected with explicit setup errors. Node install lifecycle scripts
are disabled. Native build outputs and
dependency caches are written only into disposable validation copies, not the
uploaded repository.

The analyzer also recognizes C, C++, C#, Rust, PHP, Ruby, and Kotlin, but those
languages are detection-only and cannot yet produce executable task packages.
Detection is not a promise of runner support. A task is exportable only when
its reference patch, feature tests, regression tests, and complete supported
test suite pass.

The Python and Node runner images are built from the Dockerfiles above. The
Java and Go adapters use `maven:3.9-eclipse-temurin-21` and
`golang:1.24-bookworm`; Docker pulls these images automatically if they are not
already available locally.

## Validate and test the application

From `backend`:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m compileall -q app tests scripts
.\.venv\Scripts\python.exe -m pip check
```

From `frontend`:

```powershell
npm test
npm run lint
npm run build
npm run test:e2e
```

The Playwright browser workflow runs against a mocked API and does not send
repository data to OpenRouter. Install the matching browser once with
`npx playwright install chromium`.

Complete Docker task-validation fixtures for Python, Node.js, Java, and Go are
opt-in because they launch isolated containers and restore native dependencies:

```powershell
Set-Location ..\backend
$env:CODEFORGE_DOCKER_E2E = "1"
$env:CODEFORGE_DOCKER_E2E_RUNTIMES = "python,node,java,go"
.\.venv\Scripts\python.exe -m pip install pytest
.\.venv\Scripts\python.exe -m pytest tests\test_task_validation_docker.py -q
Remove-Item Env:CODEFORGE_DOCKER_E2E
Remove-Item Env:CODEFORGE_DOCKER_E2E_RUNTIMES
```

To select one or more runtimes, set `CODEFORGE_DOCKER_E2E_RUNTIMES` to a
comma-separated subset such as `python,node`. Java and Go require network access
during their isolated dependency-restore stage; generated test execution itself
runs with networking disabled.

The real frontend-to-backend workflow is separately gated. Start the backend
with the `.venv` interpreter on port 8001 and allow the isolated live-test
frontend origin. The test starts its own Vite server on port 5174 rather than
reusing an existing development server.
It checks health, uploads a generated ZIP, verifies exclusion and consent
payloads, uses the configured primary provider (Groq when selected) to generate
a task, runs its Docker validation, exports the ZIP, runs the independent
package verifier, and confirms that source tampering is rejected. This workflow
makes live provider requests and uses provider quota. The test
refuses to proceed unless AI and Docker are ready:

```powershell
# In a separate PowerShell window, from backend:
Set-Location backend
$env:CODEFORGE_CORS_ORIGINS = "http://localhost:5174"
$env:CODEFORGE_AI_CANDIDATE_MAX_TOKENS = "18000"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

In another PowerShell window:

```powershell
Set-Location frontend
$env:CODEFORGE_LIVE_E2E = "1"
$env:CODEFORGE_LIVE_API_URL = "http://127.0.0.1:8001"
$env:VITE_API_URL = $env:CODEFORGE_LIVE_API_URL
$env:CODEFORGE_E2E_PYTHON = (Resolve-Path ..\backend\.venv\Scripts\python.exe).Path
npm run test:e2e -- --grep "real ZIP-to-validated-export"
Remove-Item Env:CODEFORGE_LIVE_E2E
Remove-Item Env:CODEFORGE_LIVE_API_URL
Remove-Item Env:VITE_API_URL
Remove-Item Env:CODEFORGE_E2E_PYTHON
```

Live runs save a timestamped WebM recording, milestone screenshots, a JSON-lines
workflow log, trace, and Playwright JSON report under
`artifacts/demo/<timestamp>/`. OpenRouter rate limits use at most two application retries and honor
`Retry-After` or `X-RateLimit-Reset` within a 30-second wait window. Groq
transient rate limits, service errors, and network failures trigger one
OpenRouter fallback flow, with its own bounded rate-limit retries, only when
credentials are configured. The system never falls back for authentication,
credit, or model-configuration errors. FFmpeg is optional; WebM remains the
primary recording.

Ordinary Playwright tests remain mocked and do not call the provider. Keep the
live flag unset unless you intend to run this controlled provider/Docker test.

The task workflow uses these API routes:

- `POST /api/repository/upload`
- `POST /api/repository/clone` (imports a full commit from an allowed HTTPS Git remote)
- `POST /api/repository/{id}/task-factory/source-preview`
- `POST /api/repository/{id}/task-factory/candidates`
- `POST /api/repository/{id}/task-factory/package`
- `POST /api/repository/{id}/task-factory/validate`
- `POST /api/repository/{id}/task-factory/export`
- `POST /api/repository/{id}/task-factory/export-harbor`
- `POST /api/repository/{id}/task-factory/harbor-lint`
- `GET /api/exports/{filename}/download`
- `GET /api/task-factory/schema`
- `DELETE /api/repository/{id}` (also removes its saved validation approvals)
- `DELETE /api/exports/{filename}`

## Optional Harbor compatibility export

The standard `codeforge.task.v1` ZIP is the primary export format and never
requires Harbor. An optional Harbor-format adapter is available for its
currently supported pinned Python baseline. It is separate from task
generation, Docker validation, approval, and standard export. When the adapter
is available for the selected repository, the Task package page offers an
optional Harbor ZIP and an independent `harbor lint` action. Harbor CLI
availability is not a CodeForge readiness requirement.

Handled HTTP exceptions and request-validation failures use a consistent JSON
envelope containing `success`, `message`, `error_code`, and `details`. The
existing `detail` field is retained for compatibility with older clients.

After extracting an exported package, independently verify its schema,
validation approval, source hashes, dependency hashes, and test copies with:

```powershell
python tools/verify_task_package.py .
```

The verifier requires the pinned backend requirements (including `jsonschema`)
and does not execute repository code or generated tests.

## Deployment configuration and data lifecycle

The default `CODEFORGE_AUTH_MODE=local` preserves the no-login development
workflow and is not suitable for a publicly reachable deployment. Set
`CODEFORGE_AUTH_MODE=required` and provide a random `CODEFORGE_AUTH_SECRET`
with at least 32 bytes before exposing the API. Generate one in PowerShell with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Set `CODEFORGE_CORS_ORIGINS` to the exact frontend origins, use HTTPS through a
trusted reverse proxy, and keep `CODEFORGE_ALLOW_REGISTRATION=false` except
during an intentional account-enrollment window. When registration is enabled,
users can create accounts at `/api/auth/register`; disable it again after
enrollment. The backend stores scrypt password hashes and signed bearer-token
sessions. Repository and export ownership is enforced in required-auth mode.
Resources uploaded before ownership was enabled are not automatically assigned
to an account; re-upload them under the intended account rather than adopting
them implicitly.

Keep the backend SQLite database, `backend/uploads`, and `backend/exports` on
persistent storage with appropriate access controls and backups. Set
`CODEFORGE_RETENTION_DAYS` to a value from 1 to 3650 to remove repositories and
ZIP exports older than that many days whenever the API starts. The default 0
disables automatic cleanup. Authenticated owners can also delete individual
repositories and exports with the DELETE routes above; deleting a repository
also clears its validation approvals.

Upload sizes, extracted bytes, file count, ZIP nesting depth, request quotas,
concurrent upload/job/export counts, and each child-process output stream are
bounded by `CODEFORGE_*` settings documented in `backend/.env.example`. In
local-development mode, all unauthenticated requests share one quota subject;
authenticated mode applies user-specific quotas, while anonymous login attempts
are grouped by a hashed client address. The request quotas use SQLite and are
shared across API processes, but the concurrency semaphores are process-local.
Run a single Uvicorn worker unless
distributed concurrency enforcement is added. Do not mount a host Docker socket
into an untrusted multi-tenant deployment without a separate threat review:
container restrictions reduce risk but do not make a shared Docker daemon a
strong tenant boundary. Automatic retention cleanup runs at API startup; in a
long-running process, data that ages past the threshold is removed the next
time the API starts.

`GET /api/health` reports the selected provider and whether its SDK, key, and
model are configured; it does not make a provider request or confirm live
connectivity. `GET /api/ai/test` sends one minimal request to the selected
primary provider without fallback and may consume provider quota. Run it only
when that external request is intended.
