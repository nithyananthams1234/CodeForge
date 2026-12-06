$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$backendDir = Join-Path $projectRoot "backend"
$frontendDir = Join-Path $projectRoot "frontend"
$stateFile = Join-Path $PSScriptRoot ".codeforge-processes.json"
$pythonExe = Join-Path $backendDir ".venv\Scripts\python.exe"
$npmExe = (Get-Command npm.cmd -ErrorAction SilentlyContinue)

if (-not (Test-Path $pythonExe)) {
    throw "Backend virtual environment not found: $pythonExe"
}
if (-not $npmExe) {
    throw "npm was not found on PATH. Install Node.js and reopen PowerShell."
}
if (-not (Test-Path (Join-Path $frontendDir "node_modules"))) {
    throw "Frontend dependencies are missing. Run: npm install --prefix $frontendDir"
}

$docker = Get-Command docker.exe -ErrorAction SilentlyContinue
if (-not $docker) {
    throw "Docker is not installed or Docker Desktop is not on PATH."
}
& docker.exe info *> $null
if ($LASTEXITCODE -ne 0) {
    throw "Docker Desktop is not ready. Start Docker Desktop and retry."
}

$harbor = Join-Path $backendDir ".venv\Scripts\harbor.exe"
if (-not (Test-Path $harbor)) {
    throw "Harbor 0.25.x is missing. Install it in backend\.venv."
}

$processes = @()
$backendArgs = "-m uvicorn app.main:app --host 127.0.0.1 --port 8001"
$backendProcess = Start-Process -FilePath $pythonExe `
    -ArgumentList $backendArgs `
    -WorkingDirectory $backendDir `
    -PassThru
$processes += @{ role = "backend"; pid = $backendProcess.Id }

Start-Sleep -Seconds 2
try {
    Invoke-RestMethod -Uri "http://127.0.0.1:8001/api/health" -TimeoutSec 15 *> $null
} catch {
    Stop-Process -Id $backendProcess.Id -Force -ErrorAction SilentlyContinue
    throw "Backend failed to become ready on port 8001."
}

$frontendProcess = Start-Process -FilePath $npmExe.Source `
    -ArgumentList "run dev -- --host localhost --port 5173 --strictPort" `
    -WorkingDirectory $frontendDir `
    -PassThru
$processes += @{ role = "frontend"; pid = $frontendProcess.Id }

$processes | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath $stateFile -Encoding UTF8
Write-Host "CodeForge is starting."
Write-Host "Frontend: http://localhost:5173"
Write-Host "Backend:  http://127.0.0.1:8001"
Write-Host "Stop with: .\submission\stop-codeforge.ps1"
