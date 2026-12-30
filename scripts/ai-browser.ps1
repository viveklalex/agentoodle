# Launch Agentoodle's dedicated persistent Google Chrome Stable AI Browser (Windows).
$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Python = Join-Path $ProjectRoot '.venv-desktop-host\Scripts\python.exe'
if (-not (Test-Path $Python)) { $Python = 'python' }
$env:PYTHONPATH = Join-Path $ProjectRoot 'src'
Write-Host "Starting dedicated AI Browser (Google Chrome Stable, persistent profile)..." -ForegroundColor Green
& $Python -m agentoodle.ai_browser --launch
