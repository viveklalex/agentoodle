$ErrorActionPreference = 'Stop'
$ProjectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $ProjectRoot

Write-Host "`nAgentoodle Windows setup" -ForegroundColor Cyan

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "Docker CLI not found. Install Docker Desktop and reopen PowerShell."
}
try { docker info | Out-Null } catch {
    throw "Docker Engine is not running. Start Docker Desktop, wait for 'Engine running', then rerun this script."
}

$PythonCommand = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    try { py -3.11 --version | Out-Null; $PythonCommand = 'py -3.11' } catch {}
}
if (-not $PythonCommand -and (Get-Command python -ErrorAction SilentlyContinue)) {
    $PythonVersion = (python --version 2>&1 | Out-String).Trim()
    if ($PythonVersion -match 'Python 3\.(11|12|13)') { $PythonCommand = 'python' }
}
if (-not $PythonCommand) {
    throw "Python 3.11 or newer is required. Install it from https://www.python.org/downloads/windows/ and rerun."
}

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    throw "Node.js 20+ is required for Playwright MCP and Filesystem MCP. Install it from https://nodejs.org/ and reopen PowerShell."
}
$NodeVersion = (node --version).Trim().TrimStart('v')
if ([version]$NodeVersion -lt [version]'20.0') {
    throw "Node.js 20+ is required; found $NodeVersion. Update Node.js and rerun."
}

if (-not (Test-Path '.env')) {
    Copy-Item '.env.windows.example' '.env'
    Write-Host "Created .env from .env.windows.example. Review the PostgreSQL password before proceeding." -ForegroundColor Yellow
} else {
    Write-Host "Existing .env preserved." -ForegroundColor Yellow
}

if (-not (Test-Path '.venv')) {
    if ($PythonCommand -eq 'py -3.11') { py -3.11 -m venv .venv } else { python -m venv .venv }
}
$Python = Join-Path $ProjectRoot '.venv\Scripts\python.exe'
& $Python -m pip install --upgrade pip setuptools wheel
& $Python -m pip install -e '.[mcp,pdf,playwright,dev]'
New-Item -ItemType Directory -Force -Path (Join-Path $ProjectRoot 'workspace') | Out-Null

$OllamaModel = 'qwen2.5:3b'
$ModelLine = Select-String -Path '.env' -Pattern '^\s*OLLAMA_MODEL\s*=\s*(\S+)' | Select-Object -First 1
if ($ModelLine) { $OllamaModel = $ModelLine.Matches[0].Groups[1].Value }

$Backend = 'llamacpp'
$BackendLine = Select-String -Path '.env' -Pattern '^\s*LLM_BACKEND\s*=\s*(\S+)' | Select-Object -First 1
if ($BackendLine) { $Backend = $BackendLine.Matches[0].Groups[1].Value }
if ($Backend -eq 'llamacpp') {
    Write-Host "`nInstalling the default inference backend (llama.cpp + model)..." -ForegroundColor Cyan
    & (Join-Path $PSScriptRoot 'install-llamacpp.ps1')
    Write-Host "Starting PostgreSQL and app MySQL containers..." -ForegroundColor Cyan
    docker compose -f docker-compose.infra.yml up -d db app-mysql
}

$NativeOllama = $false
try { Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3 | Out-Null; $NativeOllama = $true } catch {}

if ($Backend -eq 'llamacpp') {
    Write-Host "Ollama is not installed or pulled (LLM_BACKEND=llamacpp). Set LLM_BACKEND=ollama in .env to use it." -ForegroundColor Green
} elseif ($NativeOllama) {
    Write-Host "`nOllama is already running on this PC (port 11434); using it instead of the Docker Ollama container." -ForegroundColor Green
    Write-Host "Starting PostgreSQL and app MySQL containers..." -ForegroundColor Cyan
    docker compose -f docker-compose.infra.yml up -d db app-mysql
    if (Get-Command ollama -ErrorAction SilentlyContinue) {
        Write-Host "`nEnsuring Ollama model $OllamaModel is available..." -ForegroundColor Cyan
        ollama pull $OllamaModel
    } else {
        Write-Host "Make sure the model $OllamaModel is pulled in your local Ollama." -ForegroundColor Yellow
    }
} else {
    Write-Host "`nStarting PostgreSQL, app MySQL and Ollama containers..." -ForegroundColor Cyan
    docker compose -f docker-compose.infra.yml up -d
    Write-Host "`nPulling the Ollama model $OllamaModel (this may download several GB)..." -ForegroundColor Cyan
    docker exec agentoodle-ollama-native ollama pull $OllamaModel
}

if (Get-Command cua-driver -ErrorAction SilentlyContinue) {
    Write-Host "CUA Driver found. Running diagnostics..." -ForegroundColor Green
    cua-driver doctor
} else {
    Write-Host "CUA Driver not found. Install it in the logged-in Windows user session:" -ForegroundColor Yellow
    Write-Host 'irm https://cua.ai/driver/install.ps1 | iex'
}

Write-Host "`nSetup complete." -ForegroundColor Green
Write-Host "1) Review .env and confirm the MCP_SERVERS_JSON paths/workspace are correct."
Write-Host "2) Start the model server (llama.cpp, the default): .\scripts\llm-server.ps1"
Write-Host "3) Start the native Agentoodle processes with: .\scripts\run-windows.ps1"
Write-Host "4) Open http://localhost:8000"
