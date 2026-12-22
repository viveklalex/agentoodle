# Start the local inference stack on this computer (no Docker):
#   llama-server  (one shared model, N parallel slots, continuous batching)   http://127.0.0.1:18080
#   gateway       (priority queue, 429 backpressure, metrics)                  http://<LLM_GATEWAY_HOST>:18081
# Containers reach the gateway at http://host.docker.internal:18081 (set LLAMACPP_URL in .env).
#
#   .\scripts\llm-server.ps1                  # start with the values below / from .env
#   .\scripts\llm-server.ps1 -Slots 2 -GpuLayers 12
#
# Starting values are for an 8B Q4_K_M model on 16 GB RAM + 4 GB VRAM. Benchmark before changing them:
#   python benchmarks/llm_concurrency.py
param(
    [string]$Model = $env:LLAMACPP_MODEL_PATH,
    [string]$Server = $env:LLAMA_SERVER_EXE,
    [int]$GpuLayers = -1,      # -1: decided from free VRAM (benchmark: 20 layers on a 4 GB card ~2x faster than 8)
    [int]$Slots = 4,
    [int]$CtxPerSlot = 4096,     # average; slots share one pool (kv-unified), so one long request can use up to 8K
    [int]$Batch = 512,
    [int]$MicroBatch = 128,
    [int]$MaxWaiting = 50,
    [string]$GatewayHost = '127.0.0.1'   # Docker Desktop reaches this; on Linux use the address of the Docker bridge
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
if (-not $Model) { $Model = Get-EnvValue 'LLAMACPP_MODEL_PATH' }
if (-not $Server) { $Server = Get-EnvValue 'LLAMA_SERVER_EXE' }
if (-not $Server) { $Server = (Get-Command llama-server.exe -ErrorAction SilentlyContinue).Source }
if (-not $Server -or -not (Test-Path $Server)) { throw "llama-server.exe not found. Set LLAMA_SERVER_EXE=<path to llama-server.exe> in .env." }
if (-not $Model -or -not (Test-Path $Model)) { throw "GGUF model not found. Set LLAMACPP_MODEL_PATH=<path to .gguf> in .env." }
if ($GpuLayers -lt 0) {
    $GpuLayers = 0
    try {
        $free = [int]((nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits | Select-Object -First 1).Trim())
        $modelMb = if ($Model -and (Test-Path $Model)) { (Get-Item $Model).Length / 1MB } else { 5000 }
        $perLayer = $modelMb / 37                         # ~36 transformer layers + output in an 8B model
        $GpuLayers = [math]::Max(0, [math]::Min(99, [int][math]::Floor(($free - 1100) / $perLayer)))   # keep ~1.1 GB for vision/desktop
    } catch {}
    Write-Host "GPU layers chosen from free VRAM: $GpuLayers" -ForegroundColor Cyan
}

# One copy only: a second llama-server would load the model again and starve the machine of memory.
if (Get-NetTCPConnection -LocalPort 18080 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "llama-server is already running on :18080. Stop it first to restart with new settings." -ForegroundColor Yellow
} else {
    $StartServer = $true
}
$Ctx = $Slots * $CtxPerSlot
$Logs = Join-Path $Root 'data\logs'; New-Item -ItemType Directory -Force $Logs | Out-Null

# Flags differ between llama.cpp versions: use only the ones this build knows.
$Help = & $Server --help 2>&1 | Out-String
$SrvArgs = @('-m', $Model, '-ngl', $GpuLayers, '-np', $Slots, '-c', $Ctx, '-b', $Batch, '-ub', $MicroBatch,
          '--host', '127.0.0.1', '--port', '18080', '--jinja', '--metrics')
if ($Help -match '--no-kv-offload') { $SrvArgs += '--no-kv-offload' }   # KV cache in RAM keeps VRAM for layers
if ($Help -match '--kv-unified') { $SrvArgs += '--kv-unified' }            # one shared pool: long requests borrow idle slots' room
if ($Help -match '--cache-type-k') { $SrvArgs += @('-ctk', 'q8_0', '-ctv', 'q8_0', '-fa', 'on') }   # half the KV memory
if ($Help -match '--cont-batching') { $SrvArgs += '--cont-batching' }   # default-on in new builds
Write-Host "llama-server: $Slots slots x $CtxPerSlot ctx, $GpuLayers GPU layers" -ForegroundColor Cyan
if ($StartServer) { Start-Process -FilePath $Server -ArgumentList $SrvArgs -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Logs 'llama-server.out.log') -RedirectStandardError (Join-Path $Logs 'llama-server.err.log') }

# The gateway runs in its own small environment (FastAPI, uvicorn, httpx), created on first use.
$Python = Join-Path $Root '.venv-llm\Scripts\python.exe'
if (-not (Test-Path $Python)) {
    Write-Host "Creating .venv-llm for the inference gateway..." -ForegroundColor Cyan
    python -m venv (Join-Path $Root '.venv-llm')
    & $Python -m pip install -q --disable-pip-version-check fastapi 'uvicorn[standard]' httpx pydantic-settings
}
$env:PYTHONPATH = Join-Path $Root 'src'
$env:LLAMA_SERVER_URL = 'http://127.0.0.1:18080'
$env:INFER_MAX_ACTIVE = "$Slots"
$env:INFER_MAX_WAITING = "$MaxWaiting"
$env:INFER_HOST = $GatewayHost
$Key = Get-EnvValue 'INFER_API_KEY'
if (-not $Key) {
    # Secure by default: the gateway listens on the network for the containers, so it always has a key.
    $Key = -join ((48..57) + (97..122) | Get-Random -Count 40 | ForEach-Object { [char]$_ })
    Add-Content $EnvFile "`nINFER_API_KEY=$Key" -Encoding utf8
    Write-Host "Generated INFER_API_KEY in .env (restart api/worker/overseer to pick it up)." -ForegroundColor Yellow
}
$env:INFER_API_KEY = $Key
if (-not (Get-NetTCPConnection -LocalPort 18081 -State Listen -ErrorAction SilentlyContinue)) { Start-Process -FilePath $Python -ArgumentList @('-m', 'agentoodle.inference.gateway') -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Logs 'llm-gateway.out.log') -RedirectStandardError (Join-Path $Logs 'llm-gateway.err.log') }

for ($i = 0; $i -lt 90; $i++) {
    try { if ((Invoke-RestMethod http://127.0.0.1:18081/status -TimeoutSec 3).upstream_ok) { break } } catch {}
    Start-Sleep 2
}
Invoke-RestMethod http://127.0.0.1:18081/status | ConvertTo-Json -Depth 4
Write-Host "Set LLM_BACKEND=llamacpp and LLAMACPP_URL=http://host.docker.internal:18081 in .env, then restart api/worker/overseer." -ForegroundColor Green
