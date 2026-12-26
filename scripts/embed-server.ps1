# Start only a small local embedding model on llama.cpp (memory and skill search), on http://127.0.0.1:18082.
# Use it when chat models run at a remote provider: embeddings are many and tiny, so they stay on this computer with no
# request limit, while the big local chat model and Ollama can stay closed.
# Containers reach it at http://host.docker.internal:18082 (register it as a provider in Overview -> Model registry).
#
#   .\scripts\embed-server.ps1                 # model from EMBED_MODEL_PATH in .env
#   .\scripts\embed-server.ps1 -Model C:\path\to\embedding.gguf
#   .\scripts\embed-server.ps1 -Stop
param(
    [string]$Model = $env:EMBED_MODEL_PATH,
    [string]$Server = $env:LLAMA_SERVER_EXE,
    [int]$Port = 18082,
    [int]$GpuLayers = 99,        # a 0.6B model fits any GPU; llama.cpp uses the CPU when there is none
    [int]$Slots = 4,
    [int]$CtxPerSlot = 2048,
    [switch]$Stop
)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $Root '.env'
function Get-EnvValue($Name) {
    if (Test-Path $EnvFile) {
        $line = Select-String -Path $EnvFile -Pattern "^$Name=(.*)$" | Select-Object -First 1
        if ($line) { return $line.Matches[0].Groups[1].Value.Trim() }
    }
    return $null
}
$Listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($Stop) {
    $proc = if ($Listener) { Get-Process -Id $Listener.OwningProcess }
    if ($proc -and $proc.ProcessName -like 'llama*') { Stop-Process -Id $proc.Id; Write-Host "Embedding server stopped." }
    else { Write-Host "No embedding server on :$Port." }
    return
}
if ($Listener) { Write-Host "Something is already listening on :$Port (use -Stop first to restart)." -ForegroundColor Yellow; return }
if (-not $Model) { $Model = Get-EnvValue 'EMBED_MODEL_PATH' }
if (-not $Server) { $Server = Get-EnvValue 'LLAMA_SERVER_EXE' }
if (-not $Server) { $Server = (Get-Command llama-server.exe -ErrorAction SilentlyContinue).Source }
if (-not $Server -or -not (Test-Path $Server)) { throw "llama-server.exe not found. Set LLAMA_SERVER_EXE in .env." }
if (-not $Model -or -not (Test-Path $Model)) { throw "Embedding GGUF not found. Set EMBED_MODEL_PATH=<path to .gguf> in .env." }
$Logs = Join-Path $Root 'data\logs'; New-Item -ItemType Directory -Force $Logs | Out-Null
# One text must fit one physical batch, so -ub equals the context of a slot. Pooling comes from the model file.
$SrvArgs = @('-m', "`"$Model`"", '--embedding', '-ngl', $GpuLayers, '-np', $Slots, '-c', ($Slots * $CtxPerSlot), '-b', $CtxPerSlot,
             '-ub', $CtxPerSlot, '--host', '127.0.0.1', '--port', $Port)
$Started = Start-Process -PassThru -FilePath $Server -ArgumentList $SrvArgs -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Logs 'embed-server.out.log') -RedirectStandardError (Join-Path $Logs 'embed-server.err.log')
# Started by the task scheduler (or by a program that was), it inherits the speed of background work: one lookup took up to 52 seconds instead of 0.08.
$Python = Join-Path $Root '.venv-desktop-host\Scripts\python.exe'
if (Test-Path $Python) { & $Python (Join-Path $Root 'src\agentoodle\speed.py') $Started.Id | Out-Null } else { $Started.PriorityClass = 'Normal' }
for ($i = 0; $i -lt 60; $i++) {
    try { if ((Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2).status -eq 'ok') { Write-Host "Embedding server ready on :$Port." -ForegroundColor Green; return } } catch {}
    Start-Sleep 1
}
throw "The embedding server did not become ready; see data\logs\embed-server.err.log"
