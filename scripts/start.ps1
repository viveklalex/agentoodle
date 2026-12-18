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

# Use the Ollama already on this computer when one answers; start the bundled container only when none does.
$HostOllama = $false
try { Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 3 | Out-Null; $HostOllama = $true } catch {}

$Profiles = @()
$Existing = if ($env:COMPOSE_PROFILES) { $env:COMPOSE_PROFILES } else { Get-EnvValue "COMPOSE_PROFILES" }
if ($Existing) { $Profiles += $Existing.Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ } }

if ($HostOllama) {
    Write-Host "Ollama is running on this computer; the containers will use it (no bundled Ollama container)." -ForegroundColor Green
    $Profiles = @($Profiles | Where-Object { $_ -ne "bundled-ollama" })
    if (-not (Get-EnvValue "CONTAINER_OLLAMA_URL")) { $env:CONTAINER_OLLAMA_URL = "http://host.docker.internal:11434" }
} else {
    Write-Host "No Ollama found on this computer; starting the bundled Ollama container." -ForegroundColor Yellow
    if ($Profiles -notcontains "bundled-ollama") { $Profiles += "bundled-ollama" }
    if (-not (Get-EnvValue "CONTAINER_OLLAMA_URL")) { $env:CONTAINER_OLLAMA_URL = "http://ollama:11434" }
}
$env:COMPOSE_PROFILES = ($Profiles | Select-Object -Unique) -join ","

docker compose up --build -d
if ($LASTEXITCODE -ne 0) { throw "docker compose up failed" }

if ($HostOllama) {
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
