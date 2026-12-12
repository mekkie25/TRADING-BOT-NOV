# Start the trading API and control center together.
# One command starts everything: backend + frontend.
# Press Ctrl+C to stop both.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root 'venv\Scripts\python.exe'
$npm = Get-Command npm.cmd -ErrorAction Stop
$backend = $null

try {
    try {
        if (-not (Test-Path -LiteralPath $python)) {
            throw "Python environment missing at $python."
        }
        Write-Host 'Starting trading API on http://localhost:8000 ...' -ForegroundColor Cyan
        $backend = Start-Process -FilePath $python -ArgumentList 'api.py' `
            -WorkingDirectory (Join-Path $root 'trading-engine') -NoNewWindow -PassThru
    }
    catch {
        Write-Warning "Trading API could not start: $($_.Exception.Message)"
    }
    # Serve the loading screen while /api/ready is still waiting for the backend.
    Write-Host 'Starting control center on http://localhost:3000 ...' -ForegroundColor Cyan
    Push-Location (Join-Path $root 'trading-bot-control-center')
    try {
        & $npm.Source run dev -- --strictPort
        if ($LASTEXITCODE -ne 0) {
            throw "Control center exited with code $LASTEXITCODE."
        }
    }
    finally {
        Pop-Location
    }
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
finally {
    if ($backend -and -not $backend.HasExited) {
        Stop-Process -InputObject $backend
    }
}
