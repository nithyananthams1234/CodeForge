# CodeForge Architecture

## Request path

1. The React/Vite frontend calls the FastAPI backend.
2. The backend accepts a repository upload or permitted Git import, analyzes
   files, and exposes a source preview with exclusions.
3. After explicit source-sharing consent, the task factory builds a
   repository-grounded prompt and asks the configured AI provider for five
   distinct feature-task candidates.
4. A selected candidate is expanded into a `codeforge.task.v1` package with a
   reference patch, feature tests, regression tests, and runtime metadata.
5. Preflight validation checks task syntax, imports, baseline regression
   behavior, expected feature failure, and reference-patch success. Runtime
   validation executes in the isolated Docker runner.
6. A passing package can be approved and exported as the standard CodeForge
   ZIP. The independent verifier checks the exported artifact and tampering.
7. The optional Harbor adapter converts a validated Python package into a
   Harbor task layout and can invoke Harbor's linter.

## Components

- **Frontend:** React UI for repository selection, source consent, candidates,
  validation, approval, and export.
- **API:** FastAPI routes enforce ownership, quotas, consent, validation, and
  export state.
- **Repository analysis:** identifies language, project root, files, and
  evidence used by generation.
- **AI provider service:** selects Groq as primary and may use configured
  OpenRouter fallback for transient Groq failures.
- **Validation:** task preflight checks generated artifacts before Docker;
  supported runtime images execute feature and regression tests.
- **Export:** standard `codeforge.task.v1` export remains independent of Harbor.
  The Harbor adapter writes `instruction.md`, `task.toml`, environment,
  solution, test lists, and verifier script.

## This run

The Harbor 0.25.0 CLI and backend API were checked locally. No provider request
was made and no real task package was generated, so the five-task competition
workflow and Harbor run results remain unverified.
