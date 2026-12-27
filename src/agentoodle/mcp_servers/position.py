"""Where this computer is, as its own system says. Windows finds it from the networks around, by itself or by asking Microsoft; whether it may is the person's setting there, which is only read."""
from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

WAIT = 20                    # seconds Windows may take
_ASK = """
[Console]::OutputEncoding=[Text.Encoding]::UTF8
try {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  [void][Windows.Devices.Geolocation.Geolocator,Windows.Devices.Geolocation,ContentType=WindowsRuntime]
  $as = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
  $t = $as.MakeGenericMethod([Windows.Devices.Geolocation.Geoposition]).Invoke($null, @((New-Object Windows.Devices.Geolocation.Geolocator).GetGeopositionAsync()))
  if (-not $t.Wait(%d)) { throw 'no answer in time' }
  $c = $t.Result.Coordinate
  @{ latitude=$c.Point.Position.Latitude; longitude=$c.Point.Position.Longitude; accuracy_m=[math]::Round($c.Accuracy); by="$($c.PositionSource)"; at=$c.Timestamp.UtcDateTime.ToString('yyyy-MM-ddTHH:mm:ssZ') } | ConvertTo-Json -Compress
} catch { $e = $_.Exception; while ($e.InnerException) { $e = $e.InnerException }; @{ error="$($e.Message)"; code=$e.HResult } | ConvertTo-Json -Compress }
"""
_DENIED = -2147024891        # E_ACCESSDENIED


def now() -> dict[str, Any]:
    if sys.platform != "win32":
        return {"ok": False, "error": "Only Windows can be asked for the position of the computer so far."}
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _ASK % (WAIT * 1000)], capture_output=True, timeout=WAIT + 10, creationflags=0x08000000).stdout
        got = json.loads(out.decode("utf-8", "replace") or "{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        got = {}
    if "latitude" in got:
        return {"ok": True, **got}
    if got.get("code") == _DENIED:
        return {"ok": False, "error": "Windows does not give the position away. The person can allow it in the Windows settings under Privacy & security, Location (also for desktop apps)."}
    return {"ok": False, "error": f"Windows could not say where the computer is{': ' + str(got['error']) if got.get('error') else ''}."}
