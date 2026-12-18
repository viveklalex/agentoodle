$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $Python)) { throw "Virtual environment not found. Run .\scripts\setup-windows.ps1 first." }
if (-not (Test-Path (Join-Path $ProjectRoot '.env'))) { throw ".env not found. Copy .env.windows.example to .env and configure it." }

$ApiPort = 8000
$PortLine = Select-String -Path (Join-Path $ProjectRoot '.env') -Pattern '^\s*API_PORT\s*=\s*(\d+)' | Select-Object -First 1
if ($PortLine) { $ApiPort = [int]$PortLine.Matches[0].Groups[1].Value }
if (Get-NetTCPConnection -LocalPort $ApiPort -State Listen -ErrorAction SilentlyContinue) {
    throw "Port $ApiPort is already in use by another program. Set API_PORT=<free port> in .env and rerun."
}

function Start-AgentoodleProcess([string]$Title, [string]$Command) {
    $SafeRoot = $ProjectRoot.Replace("'", "''")
    $SafePython = $Python.Replace("'", "''")
    $FullCommand = "`$Host.UI.RawUI.WindowTitle = '$Title'; Set-Location -LiteralPath '$SafeRoot'; `$env:PYTHONPATH='src'; & '$SafePython' $Command"
    Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoExit', '-ExecutionPolicy', 'Bypass', '-Command', $FullCommand) -WorkingDirectory $ProjectRoot | Out-Null
}

Start-AgentoodleProcess 'Agentoodle API' "-m uvicorn agentoodle.main:app --host 127.0.0.1 --port $ApiPort"
Start-AgentoodleProcess 'Agentoodle Worker' '-m agentoodle.worker'
Start-AgentoodleProcess 'Agentoodle Scheduler' '-m agentoodle.scheduler'
Start-Sleep -Seconds 2
Start-Process "http://localhost:$ApiPort" | Out-Null
Write-Host "Dashboard: http://localhost:$ApiPort"
Write-Host 'Agentoodle API, worker and scheduler launched in separate interactive PowerShell windows.' -ForegroundColor Green
Write-Host 'Keep these windows open. The Worker must stay in your logged-in Windows desktop session for CUA Driver.'
