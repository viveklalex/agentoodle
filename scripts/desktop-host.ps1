# Agentoodle desktop host helper (Windows). Run it in your logged-in desktop session when Agentoodle runs in Docker:
# it installs the CUA Driver here when you switch CUA on in MCP & tools, and lets the containers use this desktop.
#   .\scripts\desktop-host.ps1
$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$EnvFile = Join-Path $ProjectRoot '.env'
if (-not (Test-Path $EnvFile)) { throw ".env not found in $ProjectRoot" }
$TokenLine = Select-String -Path $EnvFile -Pattern '^\s*DESKTOP_HOST_TOKEN\s*=\s*(\S+)' | Select-Object -First 1
if (-not $TokenLine) { throw "Add DESKTOP_HOST_TOKEN=<random 32+ characters> and DESKTOP_HOST_URL=http://host.docker.internal:8765 to .env, then run 'docker compose up -d'." }
$env:DESKTOP_HOST_TOKEN = $TokenLine.Matches[0].Groups[1].Value
$PortLine = Select-String -Path $EnvFile -Pattern '^\s*DESKTOP_HOST_PORT\s*=\s*(\d+)' | Select-Object -First 1
$Port = if ($PortLine) { $PortLine.Matches[0].Groups[1].Value } else { '8765' }
$ExtLine = Select-String -Path $EnvFile -Pattern '^\s*DESKTOP_HOST_BROWSER_EXTENSION\s*=\s*(\S+)' | Select-Object -First 1
if ($ExtLine) { $env:DESKTOP_HOST_BROWSER_EXTENSION = $ExtLine.Matches[0].Groups[1].Value }
$PwTokLine = Select-String -Path $EnvFile -Pattern '^\s*PLAYWRIGHT_MCP_EXTENSION_TOKEN\s*=\s*(\S+)' | Select-Object -First 1
if ($PwTokLine) { $env:PLAYWRIGHT_MCP_EXTENSION_TOKEN = $PwTokLine.Matches[0].Groups[1].Value }
$BackendLine = Select-String -Path $EnvFile -Pattern '^\s*AGENTOODLE_BROWSER_BACKEND\s*=\s*(\S+)' | Select-Object -First 1
if ($BackendLine) { $env:AGENTOODLE_BROWSER_BACKEND = $BackendLine.Matches[0].Groups[1].Value } else { $env:AGENTOODLE_BROWSER_BACKEND = 'cli' }
if (-not (Get-Command playwright-cli -ErrorAction SilentlyContinue)) {
    Write-Host "Hint: install default @playwright/cli with: npm install -g @playwright/cli@latest" -ForegroundColor Yellow
}

$Venv = Join-Path $ProjectRoot '.venv-desktop-host'
$Python = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $Python)) {
    $Py = (Get-Command py -ErrorAction SilentlyContinue)
    if ($Py) { & py -3 -m venv $Venv } else { & python -m venv $Venv }
    & $Python -m pip install --quiet --upgrade pip
}
# Already-installed packages are skipped, so this is quick after the first run and picks up new ones after an update.
& $Python -m pip install --quiet --disable-pip-version-check 'mcp>=1.12,<2.0' 'starlette' 'uvicorn>=0.30,<1.0' 'anyio' 'pypdf' 'openpyxl>=3.1,<4.0' 'pillow' 'playwright>=1.48,<2.0'
$env:PYTHONPATH = Join-Path $ProjectRoot 'src'
Write-Host "Desktop host helper on port $Port. Keep this window open; agents use this desktop through it." -ForegroundColor Green
& $Python -m agentoodle.desktop_host --port $Port
