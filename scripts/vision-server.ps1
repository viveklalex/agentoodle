# Start the model that looks at pictures (LFM2.5-VL-3B) on llama.cpp, on http://127.0.0.1:18083. It only looks: the main model does all the thinking, and gets told what was seen.
# Pictures of the screen then stay on this computer. After five quiet minutes it gives its memory back, and loads again with the next picture.
# Containers reach it at http://host.docker.internal:18083 (register it as a provider in Overview -> Model registry, and choose it for "Reading screenshots and images").
#
#   .\scripts\vision-server.ps1                 # VISION_MODEL_PATH and VISION_PROJECTOR_PATH in .env
#   .\scripts\vision-server.ps1 -Stop
param(
    [string]$Model = $env:VISION_MODEL_PATH,
    [string]$Projector = $env:VISION_PROJECTOR_PATH,
    [string]$Server = $env:LLAMA_SERVER_EXE,
    [int]$Port = 18083,
    [int]$Context = 8192,
    [int]$SleepAfter = 300,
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
    if ($proc -and $proc.ProcessName -like 'llama*') { Stop-Process -Id $proc.Id; Write-Host "Vision server stopped." }
    else { Write-Host "No vision server on :$Port." }
    return
}
if ($Listener) { Write-Host "Something is already listening on :$Port (use -Stop first to restart)." -ForegroundColor Yellow; return }
if (-not $Model) { $Model = Get-EnvValue 'VISION_MODEL_PATH' }
if (-not $Projector) { $Projector = Get-EnvValue 'VISION_PROJECTOR_PATH' }
if (-not $Server) { $Server = Get-EnvValue 'LLAMA_SERVER_EXE' }
if (-not $Server) { $Server = (Get-Command llama-server.exe -ErrorAction SilentlyContinue).Source }
if (-not $Server -or -not (Test-Path $Server)) { throw "llama-server.exe not found. Set LLAMA_SERVER_EXE in .env." }
if (-not $Model -or -not (Test-Path $Model)) { throw "Vision GGUF not found. Set VISION_MODEL_PATH=<path to .gguf> in .env." }
if (-not $Projector -or -not (Test-Path $Projector)) { throw "Its projector was not found. Set VISION_PROJECTOR_PATH=<path to mmproj .gguf> in .env." }
$Logs = Join-Path $Root 'data\logs'; New-Item -ItemType Directory -Force $Logs | Out-Null
# As many layers as fit go to the graphics card beside what is there already (-fit); the rest is done by the processor.
$SrvArgs = @('-m', "`"$Model`"", '--mmproj', "`"$Projector`"", '-np', 1, '-c', $Context, '-fit', 'on', '--sleep-idle-seconds', $SleepAfter, '--host', '127.0.0.1', '--port', $Port)
$Started = Start-Process -PassThru -FilePath $Server -ArgumentList $SrvArgs -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Logs 'vision-server.out.log') -RedirectStandardError (Join-Path $Logs 'vision-server.err.log')
# Started by the task scheduler (or by a program that was), it inherits the speed of background work: one lookup took up to 52 seconds instead of 0.08.
$Python = Join-Path $Root '.venv-desktop-host\Scripts\python.exe'
if (Test-Path $Python) { & $Python (Join-Path $Root 'src\agentoodle\speed.py') $Started.Id | Out-Null } else { $Started.PriorityClass = 'Normal' }
for ($i = 0; $i -lt 60; $i++) {
    try { if ((Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2).status -eq 'ok') { Write-Host "Vision server ready on :$Port." -ForegroundColor Green; return } } catch {}
    Start-Sleep 1
}
throw "The vision server did not become ready; see data\logs\vision-server.err.log"
