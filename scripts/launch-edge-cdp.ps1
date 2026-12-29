param(
    [string]$Url = "about:blank",
    [int]$Port = 9222,
    [string]$ProfileDir = ""
)

$ErrorActionPreference = "Stop"
if (-not $ProfileDir) {
    $ProfileDir = Join-Path $env:LOCALAPPDATA "Agentoodle\EdgeProfile"
}
New-Item -ItemType Directory -Force -Path $ProfileDir | Out-Null

$edge = (Get-Command msedge -ErrorAction SilentlyContinue).Source
if (-not $edge) {
    foreach ($cand in @(
        "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        "C:\Program Files\Microsoft\Edge\Application\msedge.exe"
    )) {
        if (Test-Path $cand) { $edge = $cand; break }
    }
}
if (-not $edge) {
    throw "Microsoft Edge executable not found."
}

$args = @(
    "--remote-debugging-port=$Port",
    "--user-data-dir=$ProfileDir",
    "--no-first-run",
    "--no-default-browser-check"
)
if ($Url) { $args += $Url }

Start-Process -FilePath $edge -ArgumentList $args | Out-Null
Write-Host "Launched persistent CDP Edge on http://127.0.0.1:$Port (profile: $ProfileDir)"
