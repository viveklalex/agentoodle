# Install the default inference backend: llama.cpp (llama-server) and the GGUF model, on this computer.
# Skips anything already present. Records the paths in .env (LLAMA_SERVER_EXE, LLAMACPP_MODEL_PATH).
#
#   .\scripts\install-llamacpp.ps1
#
# .env settings it reads (all optional):
#   LLAMACPP_HOME       where to put llama.cpp and models (default: %USERPROFILE%\llm)
#   LLAMACPP_MODEL_URL  GGUF to download (default: Qwen3-8B Q4_K_M from Qwen's official Hugging Face page, ~5 GB)
#   LLAMACPP_BUILD      cuda | cpu | vulkan (default: cuda when an NVIDIA GPU is present, else cpu)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $Root '.env'
function Get-EnvValue($Name) {
    if (Test-Path $EnvFile) {
        $line = Select-String -Path $EnvFile -Pattern "^\s*$Name\s*=\s*(.*)$" | Select-Object -First 1
        if ($line) { return $line.Matches[0].Groups[1].Value.Trim() }
    }
    return $null
}
function Set-EnvValue($Name, $Value) {
    if (-not (Test-Path $EnvFile)) { New-Item -ItemType File $EnvFile | Out-Null }
    $text = Get-Content $EnvFile -Raw
    if ($text -match "(?m)^\s*$Name\s*=") {
        $text = [regex]::Replace($text, "(?m)^\s*$Name\s*=.*$", "$Name=$Value")
        Set-Content $EnvFile $text -NoNewline -Encoding utf8
    } else {
        Add-Content $EnvFile "`n$Name=$Value" -Encoding utf8
    }
}

$HomeDir = Get-EnvValue 'LLAMACPP_HOME'; if (-not $HomeDir) { $HomeDir = Join-Path $env:USERPROFILE 'llm' }
$BinDir = Join-Path $HomeDir 'llama.cpp'; $ModelDir = Join-Path $HomeDir 'models'; $Dl = Join-Path $HomeDir 'downloads'
New-Item -ItemType Directory -Force $BinDir, $ModelDir, $Dl | Out-Null
$ProgressPreference = 'SilentlyContinue'

# ---- llama-server
$Server = Get-EnvValue 'LLAMA_SERVER_EXE'
if (-not $Server -or -not (Test-Path $Server)) { $Server = Join-Path $BinDir 'llama-server.exe' }
if (-not (Test-Path $Server)) {
    $Build = Get-EnvValue 'LLAMACPP_BUILD'
    if (-not $Build) { $Build = if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { 'cuda' } else { 'cpu' } }
    $rel = Invoke-RestMethod 'https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=5' | Where-Object { $_.assets.Count -gt 0 } | Select-Object -First 1
    $pattern = switch ($Build) { 'cuda' { '^llama-.*-bin-win-cuda-12\.\d+-x64\.zip$' } 'vulkan' { '^llama-.*-bin-win-vulkan-x64\.zip$' } default { '^llama-.*-bin-win-cpu-x64\.zip$' } }
    $asset = $rel.assets | Where-Object name -match $pattern | Select-Object -First 1
    if (-not $asset) { throw "No $Build build of llama.cpp found in release $($rel.tag_name)." }
    Write-Host "Downloading llama.cpp $($rel.tag_name) ($Build, $([int]($asset.size/1MB)) MB)..." -ForegroundColor Cyan
    Invoke-WebRequest $asset.browser_download_url -OutFile (Join-Path $Dl 'llama.zip')
    Expand-Archive (Join-Path $Dl 'llama.zip') $BinDir -Force
    if ($Build -eq 'cuda') {
        $cuver = [regex]::Match($asset.name, 'cuda-(\d+\.\d+)').Groups[1].Value
        $rt = $rel.assets | Where-Object name -eq "cudart-llama-bin-win-cuda-$cuver-x64.zip" | Select-Object -First 1
        if ($rt) { Invoke-WebRequest $rt.browser_download_url -OutFile (Join-Path $Dl 'cudart.zip'); Expand-Archive (Join-Path $Dl 'cudart.zip') $BinDir -Force }
    }
    $Server = (Get-ChildItem $BinDir -Filter llama-server.exe -Recurse | Select-Object -First 1).FullName
}
Set-EnvValue 'LLAMA_SERVER_EXE' $Server
Write-Host "llama-server: $Server" -ForegroundColor Green

# ---- model
$Model = Get-EnvValue 'LLAMACPP_MODEL_PATH'
if (-not $Model -or -not (Test-Path $Model)) {
    $Url = Get-EnvValue 'LLAMACPP_MODEL_URL'
    if (-not $Url) { $Url = 'https://huggingface.co/Qwen/Qwen3-8B-GGUF/resolve/main/Qwen3-8B-Q4_K_M.gguf' }
    $Model = Join-Path $ModelDir ([IO.Path]::GetFileName(([uri]$Url).AbsolutePath))
    if (-not (Test-Path $Model)) {
        Write-Host "Downloading the model (several GB): $Url" -ForegroundColor Cyan
        $tmp = "$Model.part"
        Invoke-WebRequest $Url -OutFile $tmp
        Move-Item $tmp $Model -Force
    }
}
Set-EnvValue 'LLAMACPP_MODEL_PATH' $Model
Write-Host "model: $Model" -ForegroundColor Green
