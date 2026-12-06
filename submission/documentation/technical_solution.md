# Technical Solution

## Problem and approach

CodeForge turns a supplied working repository into feature-development
challenges for evaluating coding agents. It preserves the starting source,
grounds candidate requirements in repository evidence, generates a reference
patch and tests, then validates the package before approval and export.

The existing application is retained: React/Vite is the interface, FastAPI
coordinates repository and task operations, AI requests use the shared provider
service, Docker isolates test execution, and the standard package contract
remains `codeforge.task.v1`.

## Selected benchmark source

- Repository: `https://github.com/pallets/click`
- Selected release: `8.5.1`
- Full base commit: `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`
- Language and test runner: Python and pytest
- Declared license: `BSD-3-Clause` in the release's `pyproject.toml`
- Original baseline: 2,350 passed, 108 skipped, 31,000 deselected, 1 xfailed
  under Python 3.14.7. Full command output is saved in
  [`../validation/baseline/pytest-output.txt`](../validation/baseline/pytest-output.txt).

## Generation and validation

The task factory's candidate prompt requests exactly five different observable
features, grounded in source paths and symbols. It verifies cited evidence,
checks candidate fields, rejects duplicates/overlapping behavior, and rejects
candidate sets other than five. Package generation then creates requirements,
acceptance criteria, feature and regression tests, and a reference patch.

Preflight validation runs the baseline regression tests, confirms the feature
test fails through an assertion rather than setup failure, applies the patch,
and verifies the feature and regression tests pass. Docker validation provides
runtime evidence before approval/export.

## Harbor compatibility

Harbor 0.25.0 is installed in the backend virtual environment. The Harbor
adapter retains `codeforge.task.v1` internally and exports Harbor's task
directory structure. It records the pinned Git repository and full commit,
uses repository license metadata when declared, includes the verifier test
lists and script, and writes the reference patch as a solution.

The backend now finds Harbor beside the active Python executable when the
virtual environment's Scripts directory is not on `PATH`. This supports the
documented direct `.venv` startup command.

## AI providers, tools, and reused components

- Configured primary: Groq, model `llama-3.3-70b-versatile`.
- Configured fallback: OpenRouter, model
  `baidu/ernie-5.5-flash-preview:free`.
- Neither provider was used in this verification run.
- Reused components: the existing CodeForge task factory, provider abstraction,
  Docker runtime validators, package approval/export flow, and Harbor 0.25.0
  schema/CLI.

## Evidence and limitations

The Harbor exporter/linter tests pass (11 tests). Harbor task TOML validates
against the installed Harbor `TaskConfig` model. A project-venv API health
check reported Docker and Harbor ready.

No live AI task generation occurred. Therefore there are no validated sample
tasks, Harbor `nop`/`oracle` rewards, mutation result, export-verifier result,
tamper-rejection result, or successful demo recording to report.
