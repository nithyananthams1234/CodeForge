# CodeForge Video Demo Guide

## Start

From `D:\Projects\CodeForge`:

```powershell
.\submission\start-codeforge.ps1
```

- Frontend: <http://localhost:5173>
- Backend: <http://127.0.0.1:8001>

Stop afterward:

```powershell
.\submission\stop-codeforge.ps1
```

## Demo ZIP

Upload:

`D:\Projects\CodeForge\demo-assets\codeforge-video-demo.zip`

This repository contains:

- `src/inventory.py`
- `tests/test_inventory.py`
- `pyproject.toml`
- `README.md`
- `.codeforge-demo.json`

## Record the workflow

1. Open the frontend.
2. Click `Repositories`.
3. Choose `codeforge-video-demo.zip`.
4. Click `Analyse repository`.
5. Open `Task studio`.
6. In `GENERATION MODE`, select `Deterministic local demo fixture`.
7. Confirm the banner:
   `DEMO MODE — Deterministic local fixture, not live AI generation`
8. Review or refresh the source preview.
9. Check the source-consent checkbox.
10. Click `Generate candidates`.
11. Build `Add low-stock inventory alerts`.
12. Click `Validate this task`.
13. Wait for `This task is proven`.
14. Review the package and export the standalone ZIP.

## Expected outputs

- One deterministic candidate
- Baseline feature tests: 2 assertion failures
- Baseline regression tests: 2 passed
- Reference feature tests: 2 passed
- Reference regression tests: 2 passed
- Exported ZIP:
  `codeforge_task_<task-id>.zip`
- Independent package status: `verified`

The deterministic mode uses a genuine implementation patch and real Docker
pytest execution. It does not call Groq or OpenRouter.

Live AI mode remains available in the same selector. It requires a working
provider credential and quota and must not be used to claim deterministic demo
results.

## Reset

In the app, click `Reset demo workspace`. This removes only the uploaded demo
workspace and validation state. Upload the original demo ZIP again before the
next recording.
