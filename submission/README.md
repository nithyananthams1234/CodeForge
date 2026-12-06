# CodeForge Track 1 Submission Status

This submission records verified CodeForge and Harbor work. It remains partial:
a live Groq minimal probe and candidate generation succeeded, but no live
AI-generated task package passed Docker preflight and no final Harbor submission
or successful live demo is claimed.

## Verified evidence

- The backend health endpoint reports Groq as the primary provider, model
  `openai/gpt-oss-120b`, an OpenRouter fallback configured, and Docker ready.
  Credentials are not recorded here.
- A one-request real Groq minimal connectivity probe passed.
- Real Groq candidate responses are saved in
  [`candidate-results.json`](candidate-results.json) and
  [`candidate-results-2.json`](candidate-results-2.json). These are candidates,
  not accepted tasks.
- Live Playwright reached upload, analysis, source preview, consent, and real
  Groq candidate generation. Package generation was rejected by preflight:
  the reference patch was malformed in one attempt and contained only garbage
  in another attempt.
- The frontend fallback API port is now `8001`, and the backend CORS allowlist
  includes live frontend ports `5173` and `5174`.
- Backend maintained suite passes: 136 passed, 4 skipped, 59 subtests passed.
- Frontend unit tests pass: 4 passed.
- Frontend lint and production build pass.
- Mocked Playwright tests pass: 4 passed.
- Harbor CLI 0.25.0 is installed in `backend\.venv`. Harbor metadata is
  validated against its installed `TaskConfig` schema, and the Click SPDX
  license is `BSD-3-Clause`.
- Harbor exporter/linter-focused tests pass, including a real Harbor lint of
  an exporter fixture. This is structural fixture validation, not Harbor
  validation of an AI-generated task.
- Click 8.5.1 was cloned from the official `pallets/click` repository at clean
  commit `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`. Its original baseline
  passed: 2,350 passed, 108 skipped, 31,000 deselected, 1 xfailed.

## Blocked deliverables

There is no accepted task package, five-task submission archive, Harbor `nop`
or `oracle` run, mutation-test result, independent final-package verification,
tamper-rejection result, or successful live walkthrough recording. Live package
generation is blocked by invalid model-generated reference patches. The exact
record is in [`validation/live-workflow-status.json`](validation/live-workflow-status.json).

The application source remains in the project root. Use
[`../RUN_CODEFORGE.md`](../RUN_CODEFORGE.md) to start it.
