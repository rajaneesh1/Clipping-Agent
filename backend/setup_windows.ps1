# ClipAgent AI — Windows Setup Script (Acer Nitro V15 friendly)
# Run in PowerShell from the repository root:
#   Set-ExecutionPolicy -Scope Process Bypass
#   .\backend\setup_windows.ps1

$ErrorActionPreference = "Stop"

Write-Host "=== ClipAgent AI Windows Setup ===" -ForegroundColor Cyan

# 1. Check Python
if (-not (Get-Command python -ErrorAction SilentlyContinue) -and -not (Get-Command py -ErrorAction SilentlyContinue)) {
    Write-Error "Python 3.11+ is required. Install from https://www.python.org/downloads/ and check 'Add Python to PATH'."
}

$pyCmd = if (Get-Command py -ErrorAction SilentlyContinue) { "py -3.11" } else { "python" }

# 2. Create virtual environment
if (-not (Test-Path ".venv")) {
    Write-Host "Creating Python virtual environment (.venv)..." -ForegroundColor Yellow
    Invoke-Expression "$pyCmd -m venv .venv"
}

# 3. Activate venv and install dependencies
Write-Host "Installing open-source Python dependencies..." -ForegroundColor Yellow
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt

# 4. Check FFmpeg / FFprobe
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "FFmpeg not found. Attempting install via winget..." -ForegroundColor Yellow
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        winget install --id Gyan.FFmpeg -e --accept-source-agreements --accept-package-agreements
        Write-Host "Restart your terminal if FFmpeg is not immediately visible in PATH." -ForegroundColor Yellow
    } else {
        Write-Warning "Please install FFmpeg manually from https://www.gyan.dev/ffmpeg/builds/ and add its bin\ folder to PATH."
    }
} else {
    Write-Host "FFmpeg detected." -ForegroundColor Green
}

# 5. Check NVIDIA GPU
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    Write-Host "NVIDIA GPU detected:" -ForegroundColor Green
    nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
} else {
    Write-Host "No NVIDIA GPU detected via nvidia-smi. ClipAgent AI will run in CPU mode." -ForegroundColor DarkGray
}

# 6. Install Node frontend dependencies if npm exists
if (Get-Command npm -ErrorAction SilentlyContinue) {
    Write-Host "Installing React frontend dependencies..." -ForegroundColor Yellow
    npm install --include=dev --legacy-peer-deps
    if ($LASTEXITCODE -ne 0) {
        Write-Error "npm install failed (exit code $LASTEXITCODE). Check the error above and re-run."
    }
}

Write-Host ""
Write-Host "Setup complete! Start ClipAgent AI with:" -ForegroundColor Green
Write-Host "  .\backend\run_windows.ps1" -ForegroundColor White
