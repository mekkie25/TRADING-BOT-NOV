# Starts the trading bot backend AND the control center screen in ONE terminal.
# Run from the CODE folder:   .\start.ps1
# Press Ctrl+C once to stop both.

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $root "venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    Write-Host "Could not find the Python environment at $python" -ForegroundColor Red
    exit 1
}

Write-Host "Starting backend (http://localhost:8000) ..." -ForegroundColor Cyan
$backend = Start-Process -FilePath $python `
    -ArgumentList "api.py" `
    -WorkingDirectory (Join-Path $root "trading-engine") `
    -NoNewWindow -PassThru

try {
    Write-Host "Starting screen (http://localhost:3000) ..." -ForegroundColor Cyan
    Set-Location (Join-Path $root "trading-bot-control-center")
    npm run dev
}
finally {
    Write-Host "Stopping backend ..." -ForegroundColor Yellow
    if ($backend -and -not $backend.HasExited) {
        Stop-Process -Id $backend.Id -Force
    }
}
