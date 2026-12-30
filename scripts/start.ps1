$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example"
}

function Get-EnvValue([string]$Name) {
    $line = Select-String -Path ".env" -Pattern "^\s*$Name\s*=\s*(.*)$" | Select-Object -First 1
    if ($line) { return $line.Matches[0].Groups[1].Value.Trim() }
    return $null
}

$Model = Get-EnvValue "OLLAMA_MODEL"
if (-not $Model) { $Model = "qwen2.5:3b" }

# Default backend: llama.cpp (one shared model, parallel slots, priority queue). Ollama only when .env says
# LLM_BACKEND=ollama. (Image reading still uses an Ollama vision model when one is available.)
$Backend = (Get-EnvValue "LLM_BACKEND"); if (-not $Backend) { $Backend = "llamacpp" }
$env:LLM_BACKEND = $Backend
# LOCAL_CHAT_SERVER=off in .env: chat models run at a provider chosen in the Model registry, so the big local model is
# not loaded; only the small embedding server starts (EMBED_MODEL_PATH).
$LocalChat = (Get-EnvValue "LOCAL_CHAT_SERVER") -ne "off"
if (Get-EnvValue "EMBED_MODEL_PATH") { & (Join-Path $PSScriptRoot "embed-server.ps1") }
if ($Backend -eq "llamacpp" -and $LocalChat) {
    $up = $false
    try { $up = (Invoke-RestMethod -Uri "http://127.0.0.1:18081/status" -TimeoutSec 3).upstream_ok } catch {}
    if (-not $up) {
        & (Join-Path $PSScriptRoot "install-llamacpp.ps1")
        & (Join-Path $PSScriptRoot "llm-server.ps1")
    } else { Write-Host "llama.cpp inference gateway already running on :18081." -ForegroundColor Green }
    if (-not (Get-EnvValue "LLAMACPP_URL")) { $env:LLAMACPP_URL = "http://host.docker.internal:18081" }
}

# Use the Ollama already on this computer when one answers; start the bundled container only when none does.
$HostOllama = $false
try { Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3 | Out-Null; $HostOllama = $true } catch {}

$Profiles = @()
$Existing = if ($env:COMPOSE_PROFILES) { $env:COMPOSE_PROFILES } else { Get-EnvValue "COMPOSE_PROFILES" }
if ($Existing) { $Profiles += $Existing.Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ } }

if ($Backend -eq "llamacpp" -and -not $HostOllama) {
    Write-Host "Using llama.cpp; no Ollama is started (set LLM_BACKEND=ollama in .env to use Ollama)." -ForegroundColor Green
    $Profiles = @($Profiles | Where-Object { $_ -ne "bundled-ollama" })
} elseif ($HostOllama) {
    Write-Host "Ollama is running on this computer; the containers will use it (no bundled Ollama container)." -ForegroundColor Green
    $Profiles = @($Profiles | Where-Object { $_ -ne "bundled-ollama" })
    if (-not (Get-EnvValue "CONTAINER_OLLAMA_URL")) { $env:CONTAINER_OLLAMA_URL = "http://host.docker.internal:11434" }
} else {
    Write-Host "No Ollama found on this computer; starting the bundled Ollama container." -ForegroundColor Yellow
    if ($Profiles -notcontains "bundled-ollama") { $Profiles += "bundled-ollama" }
    if (-not (Get-EnvValue "CONTAINER_OLLAMA_URL")) { $env:CONTAINER_OLLAMA_URL = "http://ollama:11434" }
}
$env:COMPOSE_PROFILES = ($Profiles | Select-Object -Unique) -join ","

# Start the desktop host helper (dedicated AI Browser Chrome Stable MCP + files/terminal/omni_desktop) automatically.
$HostToken = Get-EnvValue "DESKTOP_HOST_TOKEN"
$HostPort = Get-EnvValue "DESKTOP_HOST_PORT"; if (-not $HostPort) { $HostPort = "8765" }
if ($HostToken) {
    $hostUp = $false
    try {
        Invoke-RestMethod -Uri "http://127.0.0.1:$HostPort/status" -Headers @{ Authorization = "Bearer $HostToken" } -TimeoutSec 2 | Out-Null
        $hostUp = $true
    } catch {}
    if (-not $hostUp) {
        $hostPy = Join-Path (Get-Location) ".venv-desktop-host\Scripts\pythonw.exe"
        if (-not (Test-Path $hostPy)) { $hostPy = Join-Path (Get-Location) ".venv-desktop-host\Scripts\python.exe" }
        if (-not (Test-Path $hostPy)) { $hostPy = "python" }
        $env:DESKTOP_HOST_TOKEN = $HostToken
        $env:PYTHONPATH = Join-Path (Get-Location) "src"
        Start-Process -FilePath $hostPy -ArgumentList "-m", "agentoodle.desktop_host", "--port", $HostPort -WorkingDirectory (Get-Location) -WindowStyle Hidden
        Write-Host "Started desktop host helper (AI Browser + host tools) on :$HostPort." -ForegroundColor Green
    } else {
        Write-Host "Desktop host helper already running on :$HostPort." -ForegroundColor Green
    }
}

docker compose up --build -d
if ($LASTEXITCODE -ne 0) { throw "docker compose up failed" }

if ($Backend -eq "llamacpp") {
    if ($HostOllama) { Write-Host "Ollama is also running; it is used only for reading images." }
} elseif ($HostOllama) {
    if (Get-Command ollama -ErrorAction SilentlyContinue) {
        Write-Host "Making sure the model $Model is in your Ollama..."
        ollama pull $Model
    } else {
        Write-Host "Make sure the model $Model is pulled in your Ollama." -ForegroundColor Yellow
    }
} else {
    Write-Host "Pulling the model $Model into the bundled Ollama container (this may download several GB)..."
    docker compose exec ollama sh -lc 'ollama pull "$OLLAMA_MODEL"'
}
Write-Host "Agentoodle is ready: http://localhost:8001"
Start-Process "http://localhost:8001"
