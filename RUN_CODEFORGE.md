# Run CodeForge on Windows

## Prerequisites

- Docker Desktop, running and ready
- Python installed with the project virtual environment at `backend\.venv`
- Node.js and npm
- The packaged Click repository at `competition-workspace\click`

## Start

From the project root:

```powershell
.\submission\start-codeforge.ps1
```

Open <http://localhost:5173>. The API runs on <http://127.0.0.1:8001>.

If dependencies are missing:

```powershell
cd backend
.venv\Scripts\python.exe -m pip install -r requirements.txt
cd ..\frontend
npm install
```

Docker must be started from Docker Desktop before launching CodeForge.

## Workflow

1. Open Repositories.
2. Upload a repository ZIP. For the Track 1 submission, use the official Click checkout ZIP.
3. Review the repository analysis and source preview.
4. Enter source exclusions and grant explicit AI consent.
5. Generate candidates.
6. Build and validate a selected task.
7. Export the standalone ZIP or Harbor package.

Provider credentials belong only in `backend\.env`. Never paste or commit them.

## Stop

```powershell
.\submission\stop-codeforge.ps1
```
