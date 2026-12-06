$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$stateFile = Join-Path $PSScriptRoot ".codeforge-processes.json"
if (-not (Test-Path $stateFile)) {
    Write-Host "CodeForge launcher state was not found. No processes were stopped."
    exit 0
}

$processes = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
foreach ($item in @($processes)) {
    $process = Get-Process -Id $item.pid -ErrorAction SilentlyContinue
    if ($process) {
        Stop-Process -Id $item.pid -Force
    }
}
Remove-Item -LiteralPath $stateFile -Force
Write-Host "CodeForge backend and frontend processes stopped."
