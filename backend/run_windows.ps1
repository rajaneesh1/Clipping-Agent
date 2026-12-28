# ClipAgent AI — Start Local Backend + Frontend on Windows
# Run in PowerShell from the repository root:
#   .\backend\run_windows.ps1

$ErrorActionPreference = "Stop"

if (-not (Test-Path ".venv\Scripts\uvicorn.exe")) {
    Write-Error "Virtual environment not found. Run .\backend\setup_windows.ps1 first."
}

$env:FASTAPI_BACKEND_URL = "http://127.0.0.1:8000"

Write-Host "Starting ClipAgent AI FastAPI backend on http://127.0.0.1:8000 ..." -ForegroundColor Cyan
$backendProc = Start-Process -FilePath ".\.venv\Scripts\uvicorn.exe" `
    -ArgumentList "backend.main:app", "--host", "127.0.0.1", "--port", "8000" `
    -PassThru -NoNewWindow

try {
    Start-Sleep -Seconds 2
    Write-Host "Starting ClipAgent AI frontend on http://localhost:3000 ..." -ForegroundColor Cyan
    npm run dev
} finally {
    if ($backendProc -and -not $backendProc.HasExited) {
        Write-Host "Stopping FastAPI backend..." -ForegroundColor Yellow
        Stop-Process -Id $backendProc.Id -Force
    }
}
