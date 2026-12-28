"""Windows DesktopDriver using Win32 SendInput, GDI/PrintWindow/mss, Clipboard, and UI Automation."""
from __future__ import annotations

import atexit
import base64
import ctypes
import io
import json
import os
import struct
import subprocess
import threading
import time
import zlib
from ctypes import wintypes
from typing import Any

from agentoodle.omni_desktop.apps import resolve_app
from agentoodle.omni_desktop.base import (
    CaptureResult,
    DesktopDriver,
    UIElement,
    WindowInfo,
    downscale_png,
)
from agentoodle.omni_desktop.keys import WIN_EXTENDED, WIN_VK, normalize_key, parse_hotkey

# Win32 constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x01000
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

SW_HIDE = 0
SW_SHOWNORMAL = 1
SW_MINIMIZE = 6
SW_MAXIMIZE = 3
SW_RESTORE = 9

CF_UNICODETEXT = 13
CF_DIB = 8
GMEM_MOVEABLE = 0x0002
PW_RENDERFULLCONTENT = 0x00000002
DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14

BROWSERS = {
    "chrome": "chrome",
    "google chrome": "chrome",
    "edge": "msedge",
    "msedge": "msedge",
    "microsoft edge": "msedge",
    "firefox": "firefox",
    "brave": "brave",
    "opera": "opera",
    "vivaldi": "vivaldi",
}

_UIA_TREE_PS = r"""
param(
  [Int64]$Hwnd = 0,
  [int]$MaxDepth = 8,
  [int]$MaxElements = 600,
  [string]$Query = ""
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Hwnd)
if ($null -eq $root) {
  Write-Output '{"ok":false,"degraded":true,"elements":[]}'
  exit 0
}
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
$script:list = New-Object System.Collections.Generic.List[object]
$q = $Query.ToLower().Trim()
$script:idx = 0

function Walk([System.Windows.Automation.AutomationElement]$el, [int]$depth) {
  if ($script:list.Count -ge $MaxElements -or $depth -gt $MaxDepth) { return }
  try {
    $c = $el.Current
    $ct = $c.ControlType.ProgrammaticName -replace '^ControlType\.', ''
    $name = [string]$c.Name
    $aid = [string]$c.AutomationId
    $cls = [string]$c.ClassName
    $rect = $c.BoundingRectangle
    $rx = 0; $ry = 0; $rw = 0; $rh = 0
    if (-not $rect.IsEmpty -and -not [double]::IsInfinity($rect.Width) -and -not [double]::IsInfinity($rect.Height)) {
      $rx = [int][math]::Round($rect.X)
      $ry = [int][math]::Round($rect.Y)
      $rw = [int][math]::Round($rect.Width)
      $rh = [int][math]::Round($rect.Height)
    }
    $val = ""
    $actions = New-Object System.Collections.Generic.List[string]
    try {
      $pats = $el.GetSupportedPatterns()
      foreach ($p in $pats) {
        if ($p.ProgrammaticName -eq 'InvokePatternIdentifiers.Pattern') { $actions.Add('invoke') }
        elseif ($p.ProgrammaticName -eq 'TogglePatternIdentifiers.Pattern') { $actions.Add('toggle') }
        elseif ($p.ProgrammaticName -eq 'SelectionItemPatternIdentifiers.Pattern') { $actions.Add('select') }
        elseif ($p.ProgrammaticName -eq 'ExpandCollapsePatternIdentifiers.Pattern') { $actions.Add('expand') }
        elseif ($p.ProgrammaticName -eq 'ValuePatternIdentifiers.Pattern') {
          $actions.Add('set_value')
          $vp = $el.GetCurrentPattern($p)
          $val = [string]$vp.Current.Value
        }
      }
    } catch {}
    $match = $true
    if ($q -ne "") {
      $hay = ("$name $val $aid $ct").ToLower()
      $match = $false
      foreach ($term in $q.Split('|')) {
        if ($term -ne "" -and $hay.Contains($term)) { $match = $true; break }
      }
    }
    if ($match -and ($name -ne "" -or $val -ne "" -or $aid -ne "" -or $actions.Count -gt 0 -or $depth -le 2)) {
      $script:idx++
      $rid = ""
      try { $rid = ($el.GetRuntimeId() -join '.') } catch {}
      $script:list.Add([pscustomobject]@{
        element_index = [int]$script:idx
        role = [string]$ct
        name = [string]$name
        value = [string]$val
        automation_id = [string]$aid
        class_name = [string]$cls
        is_enabled = [bool]$c.IsEnabled
        is_offscreen = [bool]$c.IsOffscreen
        depth = [int]$depth
        x = [int]$rx; y = [int]$ry; width = [int]$rw; height = [int]$rh
        actions = [string[]]$actions.ToArray()
        runtime_id = [string]$rid
      })
    }
  } catch { return }
  try {
    $child = $walker.GetFirstChild($el)
    while ($null -ne $child -and $script:list.Count -lt $MaxElements) {
      Walk $child ($depth + 1)
      $child = $walker.GetNextSibling($child)
    }
  } catch {}
}

Walk $root 0
$titleStr = ""
try { $titleStr = [string]$root.Current.Name } catch {}
$out = [pscustomobject]@{
  ok = $true
  degraded = [bool]($script:list.Count -le 2)
  title = $titleStr
  elements = $script:list.ToArray()
}
$out | ConvertTo-Json -Depth 4 -Compress
"""

_UIA_ACT_PS = r"""
param(
  [Int64]$Hwnd = 0,
  [string]$RuntimeId = "",
  [string]$Action = "invoke",
  [string]$Value = ""
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$targetIds = [int[]]($RuntimeId.Split('.') | ForEach-Object { [int]$_ })
$cond = New-Object System.Windows.Automation.PropertyCondition(
  [System.Windows.Automation.AutomationElement]::RuntimeIdProperty, $targetIds
)
$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Hwnd)
$el = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
if ($null -eq $el) {
  Write-Output '{"ok":false,"error":"element_not_found"}'
  exit 0
}
if ($Action -eq 'invoke') {
  $p = $null
  if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) {
    $p.Invoke()
    Write-Output '{"ok":true,"method":"InvokePattern"}'
    exit 0
  }
  if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) {
    $p.Select()
    Write-Output '{"ok":true,"method":"SelectionItemPattern"}'
    exit 0
  }
  if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$p)) {
    $p.Toggle()
    Write-Output '{"ok":true,"method":"TogglePattern"}'
    exit 0
  }
  Write-Output '{"ok":false,"error":"no_invoke_pattern"}'
} elseif ($Action -eq 'set_value') {
  $p = $null
  if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) {
    $p.SetValue($Value)
    Write-Output '{"ok":true,"method":"ValuePattern"}'
    exit 0
  }
  Write-Output '{"ok":false,"error":"no_value_pattern"}'
}
"""


_UIA_DAEMON_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker

function Get-TreePayload([Int64]$Hwnd, [int]$MaxDepth, [int]$MaxElements, [string]$Query) {
  $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Hwnd)
  if ($null -eq $root) {
    return ([pscustomobject]@{ ok = $false; degraded = $true; title = ""; elements = @() } | ConvertTo-Json -Depth 4 -Compress)
  }
  $cache = New-Object System.Windows.Automation.CacheRequest
  $cache.TreeScope = [System.Windows.Automation.TreeScope]::Element -bor [System.Windows.Automation.TreeScope]::Subtree
  $cache.TreeFilter = [System.Windows.Automation.Automation]::ControlViewCondition
  $cache.AutomationElementMode = [System.Windows.Automation.AutomationElementMode]::None
  foreach ($prop in @(
    [System.Windows.Automation.AutomationElement]::NameProperty,
    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
    [System.Windows.Automation.AutomationElement]::AutomationIdProperty,
    [System.Windows.Automation.AutomationElement]::ClassNameProperty,
    [System.Windows.Automation.AutomationElement]::BoundingRectangleProperty,
    [System.Windows.Automation.AutomationElement]::IsEnabledProperty,
    [System.Windows.Automation.AutomationElement]::IsOffscreenProperty,
    [System.Windows.Automation.AutomationElement]::RuntimeIdProperty,
    [System.Windows.Automation.AutomationElement]::IsInvokePatternAvailableProperty,
    [System.Windows.Automation.AutomationElement]::IsTogglePatternAvailableProperty,
    [System.Windows.Automation.AutomationElement]::IsSelectionItemPatternAvailableProperty,
    [System.Windows.Automation.AutomationElement]::IsExpandCollapsePatternAvailableProperty,
    [System.Windows.Automation.AutomationElement]::IsValuePatternAvailableProperty,
    [System.Windows.Automation.ValuePattern]::ValueProperty
  )) { $cache.Add($prop) }

  $list = New-Object System.Collections.Generic.List[object]
  $q = ([string]$Query).ToLower().Trim()
  $idxRef = @{ v = 0 }
  $AE = [System.Windows.Automation.AutomationElement]
  $VP = [System.Windows.Automation.ValuePattern]

  function WalkCached([System.Windows.Automation.AutomationElement]$el, [int]$depth) {
    if ($list.Count -ge $MaxElements -or $depth -gt $MaxDepth) { return }
    try {
      $c = $el.Cached
      $ct = $c.ControlType.ProgrammaticName -replace '^ControlType\.', ''
      $name = [string]$c.Name
      $aid = [string]$c.AutomationId
      $cls = [string]$c.ClassName
      $rect = $c.BoundingRectangle
      $rx = 0; $ry = 0; $rw = 0; $rh = 0
      if (-not $rect.IsEmpty -and -not [double]::IsInfinity($rect.Width) -and -not [double]::IsInfinity($rect.Height)) {
        $rx = [int][math]::Round($rect.X)
        $ry = [int][math]::Round($rect.Y)
        $rw = [int][math]::Round($rect.Width)
        $rh = [int][math]::Round($rect.Height)
      }
      $val = ""
      $actions = New-Object System.Collections.Generic.List[string]
      if ([bool]$el.GetCachedPropertyValue($AE::IsInvokePatternAvailableProperty, $true)) { $actions.Add('invoke') }
      if ([bool]$el.GetCachedPropertyValue($AE::IsTogglePatternAvailableProperty, $true)) { $actions.Add('toggle') }
      if ([bool]$el.GetCachedPropertyValue($AE::IsSelectionItemPatternAvailableProperty, $true)) { $actions.Add('select') }
      if ([bool]$el.GetCachedPropertyValue($AE::IsExpandCollapsePatternAvailableProperty, $true)) { $actions.Add('expand') }
      if ([bool]$el.GetCachedPropertyValue($AE::IsValuePatternAvailableProperty, $true)) {
        $actions.Add('set_value')
        $rv = $el.GetCachedPropertyValue($VP::ValueProperty, $true)
        if ($rv -ne $AE::NotSupported -and $null -ne $rv) { $val = [string]$rv }
      }
      $match = $true
      if ($q -ne "") {
        $hay = ("$name $val $aid $ct").ToLower()
        $match = $false
        foreach ($term in $q.Split('|')) {
          if ($term -ne "" -and $hay.Contains($term)) { $match = $true; break }
        }
      }
      if ($match -and ($name -ne "" -or $val -ne "" -or $aid -ne "" -or $actions.Count -gt 0 -or $depth -le 2)) {
        $idxRef.v++
        $rid = ""
        try {
          $rids = $el.GetCachedPropertyValue($AE::RuntimeIdProperty, $true)
          if ($rids -ne $AE::NotSupported -and $null -ne $rids) { $rid = ($rids -join '.') }
        } catch {}
        $list.Add([pscustomobject]@{
          element_index = [int]$idxRef.v
          role = [string]$ct
          name = [string]$name
          value = [string]$val
          automation_id = [string]$aid
          class_name = [string]$cls
          is_enabled = [bool]$c.IsEnabled
          is_offscreen = [bool]$c.IsOffscreen
          depth = [int]$depth
          x = [int]$rx; y = [int]$ry; width = [int]$rw; height = [int]$rh
          actions = [string[]]$actions.ToArray()
          runtime_id = [string]$rid
        })
      }
      $children = $el.CachedChildren
      if ($null -ne $children) {
        for ($i = 0; $i -lt $children.Count -and $list.Count -lt $MaxElements; $i++) {
          WalkCached $children[$i] ($depth + 1)
        }
      }
    } catch { return }
  }

  $scope = $cache.Activate()
  try {
    $cachedRoot = $root.GetUpdatedCache($cache)
  } finally {
    $scope.Dispose()
  }
  WalkCached $cachedRoot 0
  $titleStr = ""
  try { $titleStr = [string]$cachedRoot.Cached.Name } catch {}
  return ([pscustomobject]@{
    ok = $true
    degraded = [bool]($list.Count -le 2)
    title = $titleStr
    elements = $list.ToArray()
  } | ConvertTo-Json -Depth 4 -Compress)
}

function Invoke-UiaAction([Int64]$Hwnd, [string]$RuntimeId, [string]$Action, [string]$Value) {
  $targetIds = [int[]]($RuntimeId.Split('.') | ForEach-Object { [int]$_ })
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::RuntimeIdProperty, $targetIds
  )
  $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Hwnd)
  $el = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
  if ($null -eq $el) { return '{"ok":false,"error":"element_not_found"}' }
  if ($Action -eq 'invoke') {
    $p = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) { $p.Invoke(); return '{"ok":true,"method":"InvokePattern"}' }
    if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $p.Select(); return '{"ok":true,"method":"SelectionItemPattern"}' }
    if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$p)) {
      if ($p.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On) {
        return '{"ok":true,"method":"TogglePattern_already_on"}'
      }
      $p.Toggle()
      return '{"ok":true,"method":"TogglePattern"}'
    }
    return '{"ok":false,"error":"no_invoke_pattern"}'
  } elseif ($Action -eq 'set_value') {
    $p = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) { $p.SetValue($Value); return '{"ok":true,"method":"ValuePattern"}' }
    return '{"ok":false,"error":"no_value_pattern"}'
  }
  return '{"ok":false,"error":"unknown_action"}'
}

function Get-FocusedPayload {
  $el = [System.Windows.Automation.AutomationElement]::FocusedElement
  if ($null -eq $el) { return '{"ok":false,"focused":null}' }
  $c = $el.Current
  $ct = $c.ControlType.ProgrammaticName -replace '^ControlType\.', ''
  $name = [string]$c.Name
  $val = ""
  $p = $null
  try {
    if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) {
      $val = [string]$p.Current.Value
    }
  } catch {}
  $rect = $c.BoundingRectangle
  $rx = 0; $ry = 0; $rw = 0; $rh = 0
  if (-not $rect.IsEmpty -and -not [double]::IsInfinity($rect.Width) -and -not [double]::IsInfinity($rect.Height)) {
    $rx = [int][math]::Round($rect.X)
    $ry = [int][math]::Round($rect.Y)
    $rw = [int][math]::Round($rect.Width)
    $rh = [int][math]::Round($rect.Height)
  }
  $out = [pscustomobject]@{
    ok = $true
    role = [string]$ct
    name = $name.Substring(0, [math]::Min($name.Length, 160))
    value = $val.Substring(0, [math]::Min($val.Length, 200))
    x = $rx; y = $ry; width = $rw; height = $rh
  }
  return ($out | ConvertTo-Json -Compress)
}

[Console]::Out.WriteLine('{"ready":true}')
[Console]::Out.Flush()

while ($true) {
  $line = [Console]::In.ReadLine()
  if ($null -eq $line) { break }
  if ($line.Trim() -eq "") { continue }
  try {
    $req = $line | ConvertFrom-Json
    if ($req.op -eq 'ping') {
      $resp = '{"ok":true,"op":"ping"}'
    } elseif ($req.op -eq 'tree') {
      $resp = Get-TreePayload ([Int64]$req.hwnd) ([int]$req.max_depth) ([int]$req.max_elements) ([string]$req.query)
    } elseif ($req.op -eq 'act') {
      $resp = Invoke-UiaAction ([Int64]$req.hwnd) ([string]$req.runtime_id) ([string]$req.action) ([string]$req.value)
    } elseif ($req.op -eq 'focused') {
      $resp = Get-FocusedPayload
    } elseif ($req.op -eq 'quit') {
      break
    } else {
      $resp = '{"ok":false,"error":"unknown_op"}'
    }
  } catch {
    $msg = ($_.Exception.Message -replace '"', "'") -replace "[\r\n]+", " "
    $resp = '{"ok":false,"degraded":true,"error":"' + $msg + '","elements":[]}'
  }
  [Console]::Out.WriteLine($resp)
  [Console]::Out.Flush()
}
"""


class _PersistentUIAWorker:
    """Single long-lived PowerShell process with UIAutomation assemblies pre-loaded."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        atexit.register(self.close)

    def _start_unlocked(self) -> subprocess.Popen[str]:
        encoded = base64.b64encode(_UIA_DAEMON_PS.encode("utf-16-le")).decode("ascii")
        proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        assert proc.stdout is not None
        ready_line = proc.stdout.readline().strip()
        if not ready_line:
            proc.kill()
            raise RuntimeError("Persistent UIA worker exited before ready signal")
        self._proc = proc
        return proc

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                if proc.stdin:
                    proc.stdin.write('{"op":"quit"}\n')
                    proc.stdin.flush()
            except OSError:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def call(self, payload: dict[str, Any], timeout_s: float = 15.0) -> dict[str, Any]:
        req_line = json.dumps(payload, ensure_ascii=False) + "\n"
        with self._lock:
            for attempt in range(2):
                try:
                    if self._proc is None or self._proc.poll() is not None:
                        self._start_unlocked()
                    assert self._proc is not None and self._proc.stdin is not None and self._proc.stdout is not None
                    self._proc.stdin.write(req_line)
                    self._proc.stdin.flush()
                    result: list[str] = []

                    def _reader() -> None:
                        try:
                            assert self._proc is not None and self._proc.stdout is not None
                            result.append(self._proc.stdout.readline())
                        except Exception:
                            result.append("")

                    t = threading.Thread(target=_reader, daemon=True)
                    t.start()
                    t.join(timeout=max(2.0, timeout_s))
                    if t.is_alive():
                        self.close()
                        raise TimeoutError(f"Persistent UIA worker timed out after {timeout_s:.1f}s")
                    raw = (result[0] if result else "").strip()
                    if not raw:
                        self.close()
                        if attempt == 0:
                            continue
                        return {"ok": False, "degraded": True, "elements": []}
                    return json.loads(raw)
                except (BrokenPipeError, OSError, ValueError):
                    self.close()
                    if attempt == 0:
                        continue
                    return {"ok": False, "degraded": True, "elements": []}
        return {"ok": False, "degraded": True, "elements": []}


_UIA_WORKER = _PersistentUIAWorker()


def _encode_png_stdlib(width: int, height: int, rgb: bytes) -> bytes:
    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride : (y + 1) * stride] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def _bgra_to_png(bgra: bytes, width: int, height: int) -> bytes:
    try:
        from PIL import Image

        img = Image.frombuffer("RGBA", (width, height), bgra, "raw", "BGRA", 0, 1).convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        rgb = bytearray(width * height * 3)
        rgb[0::3] = bgra[2::4]
        rgb[1::3] = bgra[1::4]
        rgb[2::3] = bgra[0::4]
        return _encode_png_stdlib(width, height, bytes(rgb))


class WindowsDriver(DesktopDriver):
    platform_name = "Windows"

    def __init__(self) -> None:
        super().__init__()
        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            self.dwmapi = ctypes.WinDLL("dwmapi")
        except OSError:
            self.dwmapi = None
        self._enable_dpi_awareness()
        self._init_structs()
        self._init_prototypes()
        self._has_mss = False
        try:
            import mss  # noqa: F401

            self._has_mss = True
        except ImportError:
            pass

    def _enable_dpi_awareness(self) -> None:
        try:
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
            self.user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            self.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            return
        except Exception:
            pass
        try:
            ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
            return
        except Exception:
            pass
        try:
            self.user32.SetProcessDPIAware()
        except Exception:
            pass

    def _init_structs(self) -> None:
        ULONG_PTR = ctypes.c_size_t

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", wintypes.DWORD),
                ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD),
            ]

        class _INPUTUNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

        self._MOUSEINPUT = MOUSEINPUT
        self._KEYBDINPUT = KEYBDINPUT
        self._INPUTUNION = _INPUTUNION
        self._INPUT = INPUT

    def _init_prototypes(self) -> None:
        u, g, k = self.user32, self.gdi32, self.kernel32
        u.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(self._INPUT), ctypes.c_int]
        u.SendInput.restype = wintypes.UINT
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        u.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        u.GetForegroundWindow.restype = wintypes.HWND
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.BringWindowToTop.argtypes = [wintypes.HWND]
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.BOOL]
        u.IsWindow.argtypes = [wintypes.HWND]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.IsWindowEnabled.argtypes = [wintypes.HWND]
        u.IsWindowEnabled.restype = wintypes.BOOL
        u.GetLastActivePopup.argtypes = [wintypes.HWND]
        u.GetLastActivePopup.restype = wintypes.HWND
        u.SendMessageTimeoutW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
            wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
        ]
        u.SendMessageTimeoutW.restype = ctypes.c_size_t
        u.IsIconic.argtypes = [wintypes.HWND]
        u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        u.GetDC.restype = wintypes.HDC
        u.GetDC.argtypes = [wintypes.HWND]
        u.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        u.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        u.PrintWindow.restype = wintypes.BOOL

        u.OpenClipboard.argtypes = [wintypes.HWND]
        u.OpenClipboard.restype = wintypes.BOOL
        u.CloseClipboard.restype = wintypes.BOOL
        u.EmptyClipboard.restype = wintypes.BOOL
        u.GetClipboardData.argtypes = [wintypes.UINT]
        u.GetClipboardData.restype = wintypes.HANDLE
        u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
        u.SetClipboardData.restype = wintypes.HANDLE
        u.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
        u.IsClipboardFormatAvailable.restype = wintypes.BOOL

        g.CreateCompatibleDC.restype = wintypes.HDC
        g.CreateCompatibleDC.argtypes = [wintypes.HDC]
        g.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        g.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        g.SelectObject.restype = wintypes.HGDIOBJ
        g.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        g.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]
        g.GetDIBits.argtypes = [
            wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
        ]
        g.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        g.DeleteDC.argtypes = [wintypes.HDC]

        k.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        k.GlobalAlloc.restype = wintypes.HGLOBAL
        k.GlobalLock.argtypes = [wintypes.HGLOBAL]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
        k.GlobalFree.argtypes = [wintypes.HGLOBAL]
        k.GetCurrentThreadId.restype = wintypes.DWORD
        if self.dwmapi is not None:
            self.dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
            ]

    def info(self) -> dict[str, Any]:
        base = super().info()
        base.update({
            "session": "win32",
            "input_backend": "SendInput (PER_MONITOR_AWARE_V2)",
            "capture_backend": "mss" if self._has_mss else "PrintWindow+GDI BitBlt",
            "uia_backend": "System.Windows.Automation (persistent PowerShell worker)",
            "send_input_size": ctypes.sizeof(self._INPUT),
        })
        return base

    # ------------------------------------------------------------------ screen & capture
    def get_screen_bounds(self) -> tuple[int, int, int, int]:
        m = self.user32.GetSystemMetrics
        return m(76), m(77), m(78), m(79)  # SM_XVIRTUALSCREEN, Y, CX, CY

    def get_cursor_position(self) -> tuple[int, int]:
        pt = wintypes.POINT()
        self.user32.GetCursorPos(ctypes.byref(pt))
        return int(pt.x), int(pt.y)

    def _window_rect(self, hwnd: int) -> tuple[int, int, int, int]:
        rect = wintypes.RECT()
        if self.dwmapi is not None:
            res = self.dwmapi.DwmGetWindowAttribute(
                wintypes.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
            )
            if res == 0 and rect.right > rect.left and rect.bottom > rect.top:
                return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
        self.user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
        return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top

    def _capture_gdi_region(self, x: int, y: int, w: int, h: int) -> bytes:
        w, h = max(1, int(w)), max(1, int(h))
        screen = self.user32.GetDC(None)
        mem = self.gdi32.CreateCompatibleDC(screen)
        bmp = self.gdi32.CreateCompatibleBitmap(screen, w, h)
        old = self.gdi32.SelectObject(mem, bmp)
        try:
            if not self.gdi32.BitBlt(mem, 0, 0, w, h, screen, int(x), int(y), 0x00CC0020 | 0x40000000):
                raise OSError("GDI BitBlt failed (interactive desktop required)")
            header = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            info = ctypes.create_string_buffer(header + b"\x00" * 16)
            buf = ctypes.create_string_buffer(w * h * 4)
            if not self.gdi32.GetDIBits(mem, bmp, 0, h, buf, info, 0):
                raise OSError("GDI GetDIBits failed")
            return _bgra_to_png(buf.raw, w, h)
        finally:
            self.gdi32.SelectObject(mem, old)
            self.gdi32.DeleteObject(bmp)
            self.gdi32.DeleteDC(mem)
            self.user32.ReleaseDC(None, screen)

    def _is_responsive(self, hwnd: int, timeout_ms: int = 1000) -> bool:
        """Fast WM_NULL probe so PrintWindow/UIA never deadlock on hung or modal-blocked apps."""
        if not hwnd or not self.user32.IsWindow(wintypes.HWND(hwnd)):
            return False
        res = ctypes.c_size_t(0)
        ok = self.user32.SendMessageTimeoutW(
            wintypes.HWND(hwnd), 0, 0, 0, 0x0002, int(timeout_ms), ctypes.byref(res)  # SMTO_ABORTIFHUNG
        )
        return bool(ok)

    def _active_popup(self, hwnd: int) -> int:
        """Return the visible active modal popup hwnd if owner is disabled by a dialog, else hwnd."""
        if not hwnd:
            return 0
        h = wintypes.HWND(hwnd)
        if not self.user32.IsWindowEnabled(h):
            popup = int(self.user32.GetLastActivePopup(h) or 0)
            if popup and popup != hwnd and self.user32.IsWindowVisible(wintypes.HWND(popup)):
                return popup
        return hwnd

    def _capture_window_print(self, hwnd: int) -> tuple[bytes, int, int, int, int] | None:
        if not self.user32.IsWindow(wintypes.HWND(hwnd)):
            return None
        # Skip PrintWindow when the window thread is hung or blocked by a modal dialog.
        if not self._is_responsive(int(hwnd), timeout_ms=800):
            return None
        x, y, w, h = self._window_rect(hwnd)
        if w <= 1 or h <= 1:
            return None
        screen = self.user32.GetDC(None)
        mem = self.gdi32.CreateCompatibleDC(screen)
        bmp = self.gdi32.CreateCompatibleBitmap(screen, w, h)
        old = self.gdi32.SelectObject(mem, bmp)
        try:
            ok = self.user32.PrintWindow(wintypes.HWND(hwnd), mem, PW_RENDERFULLCONTENT)
            if not ok:
                return None
            header = struct.pack("<IiiHHIIiiII", 40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
            info = ctypes.create_string_buffer(header + b"\x00" * 16)
            buf = ctypes.create_string_buffer(w * h * 4)
            if not self.gdi32.GetDIBits(mem, bmp, 0, h, buf, info, 0):
                return None
            raw = buf.raw
            # Reject all-black frames returned by some protected/GPU surfaces
            if not any(raw[i] for i in range(0, min(len(raw), 16000), 16)):
                return None
            return _bgra_to_png(raw, w, h), x, y, w, h
        finally:
            self.gdi32.SelectObject(mem, old)
            self.gdi32.DeleteObject(bmp)
            self.gdi32.DeleteDC(mem)
            self.user32.ReleaseDC(None, screen)

    def capture(
        self,
        region: tuple[int, int, int, int] | None = None,
        window_id: int = 0,
        max_dimension: int = 1600,
    ) -> CaptureResult:
        ox, oy = 0, 0
        if window_id:
            printed = self._capture_window_print(int(window_id))
            if printed is not None:
                png, ox, oy, _w, _h = printed
            else:
                ox, oy, w, h = self._window_rect(int(window_id))
                png = self._capture_gdi_region(ox, oy, w, h)
        else:
            vx, vy, vw, vh = self.get_screen_bounds()
            rx, ry, rw, rh = region if region and region[2] > 0 and region[3] > 0 else (vx, vy, vw, vh)
            ox, oy = int(rx), int(ry)
            if self._has_mss:
                import mss

                with mss.mss() as sct:
                    shot = sct.grab({"left": ox, "top": oy, "width": int(rw), "height": int(rh)})
                    png = _bgra_to_png(bytes(shot.bgra), shot.width, shot.height)
            else:
                png = self._capture_gdi_region(ox, oy, int(rw), int(rh))
        out_png, out_w, out_h, orig_w, orig_h = downscale_png(png, max_dimension=max_dimension)
        return CaptureResult(
            png_bytes=out_png,
            width=out_w,
            height=out_h,
            origin_x=ox,
            origin_y=oy,
            source_width=orig_w,
            source_height=orig_h,
        )

    # ------------------------------------------------------------------ windows & apps
    def _process_name(self, pid: int) -> str:
        try:
            import psutil

            return psutil.Process(pid).name()
        except Exception:
            pass
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = self.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(len(buf))
            if self.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
            return ""
        finally:
            self.kernel32.CloseHandle(h)

    def _is_cloaked(self, hwnd: int) -> bool:
        if self.dwmapi is None:
            return False
        cloaked = wintypes.DWORD(0)
        res = self.dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd), DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)
        )
        return res == 0 and cloaked.value != 0

    def list_windows(self, pid: int = 0) -> list[WindowInfo]:
        fg = int(self.user32.GetForegroundWindow() or 0)
        raw: list[WindowInfo] = []
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd, _lparam):
            if not self.user32.IsWindowVisible(hwnd):
                return True
            if self._is_cloaked(int(hwnd or 0)):
                return True
            length = self.user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            title_buf = ctypes.create_unicode_buffer(length + 1)
            self.user32.GetWindowTextW(hwnd, title_buf, length + 1)
            title = title_buf.value.strip()
            if not title or title in {"Pop-upHost", "Program Manager", "MSCTFIME UI", "Default IME", "Windows Input Experience"}:
                return True
            wpid = wintypes.DWORD()
            self.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
            if pid and wpid.value != int(pid):
                return True
            minimized = bool(self.user32.IsIconic(hwnd))
            x, y, w, h = self._window_rect(int(hwnd or 0))
            if not minimized and (w <= 1 or h <= 1):
                return True
            app_name = self._process_name(wpid.value)
            raw.append(
                WindowInfo(
                    window_id=int(hwnd or 0),
                    pid=int(wpid.value),
                    title=title,
                    app_name=app_name,
                    is_on_screen=not minimized,
                    is_minimized=minimized,
                    is_foreground=(int(hwnd or 0) == fg),
                    x=x,
                    y=y,
                    width=w,
                    height=h,
                )
            )
            return True

        self.user32.EnumWindows(enum_proc(visit), 0)
        # EnumWindows yields top-to-bottom Z-order; invert so foreground has highest z_index
        total = len(raw)
        for i, win in enumerate(raw):
            win.z_index = total - i
        return raw

    def list_apps(self) -> list[dict[str, Any]]:
        seen: dict[int, dict[str, Any]] = {}
        for w in self.list_windows():
            if w.pid not in seen:
                seen[w.pid] = {"pid": w.pid, "name": w.app_name or w.title, "title": w.title, "window_id": w.window_id}
        return list(seen.values())

    def launch_app(
        self,
        name: str = "",
        urls: list[str] | None = None,
        arguments: list[str] | None = None,
    ) -> dict[str, Any]:
        args = [str(a) for a in (arguments or [])]
        url_list = [str(u) for u in (urls or [])]
        target = str(name or "").strip()
        if not target and url_list:
            os.startfile(url_list[0])  # type: ignore[attr-defined]
            return {"ok": True, "launched": url_list[0]}
        if not target:
            raise ValueError("Provide an app name, path, or URL")
        mapped = resolve_app(target, system="Windows")
        full_args = [*url_list, *args]
        try:
            if full_args:
                os.startfile(mapped, arguments=subprocess.list2cmdline(full_args))  # type: ignore[attr-defined]
            else:
                os.startfile(mapped)  # type: ignore[attr-defined]
            return {"ok": True, "launched": mapped, "args": full_args}
        except OSError:
            proc = subprocess.Popen(
                [mapped, *full_args],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
            )
            return {"ok": True, "launched": mapped, "pid": proc.pid, "args": full_args}

    def focus_window(self, window_id: int = 0, title: str = "", pid: int = 0) -> WindowInfo:
        win = self.resolve_window(window_id=window_id, title=title, pid=pid)
        if not win:
            raise ValueError(f"Window not found (window_id={window_id}, title={title!r}, pid={pid})")
        hwnd_int = self._active_popup(int(win.window_id))
        hwnd = wintypes.HWND(hwnd_int)
        if self.user32.IsIconic(hwnd):
            self.user32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.1)
        fg_hwnd = self.user32.GetForegroundWindow()
        # Never tap Alt or disturb input focus when the target window (or its modal popup) is already foreground.
        if int(fg_hwnd or 0) == hwnd_int:
            return self.resolve_window(window_id=win.window_id) or win
        cur_tid = self.kernel32.GetCurrentThreadId()
        fg_tid = self.user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        attached = False
        try:
            if fg_tid and fg_tid != cur_tid and self._is_responsive(int(fg_hwnd or 0), 400) and self._is_responsive(hwnd_int, 400):
                attached = bool(self.user32.AttachThreadInput(fg_tid, cur_tid, True))
            # Brief Alt tap satisfies Windows foreground lock timeout when invoked by background helper
            self._key_vk(0x12, up=False)
            self._key_vk(0x12, up=True)
            self.user32.BringWindowToTop(hwnd)
            self.user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                self.user32.AttachThreadInput(fg_tid, cur_tid, False)
        time.sleep(0.15)
        updated = self.resolve_window(window_id=win.window_id)
        return updated or win

    def set_window_frame(
        self,
        window_id: int = 0,
        title: str = "",
        pid: int = 0,
        x: int | None = None,
        y: int | None = None,
        width: int | None = None,
        height: int | None = None,
        state: str = "",
    ) -> WindowInfo:
        win = self.resolve_window(window_id=window_id, title=title, pid=pid)
        if not win:
            raise ValueError(f"Window not found (window_id={window_id}, title={title!r}, pid={pid})")
        hwnd = wintypes.HWND(win.window_id)
        st = state.strip().lower()
        if st == "maximize":
            self.user32.ShowWindow(hwnd, SW_MAXIMIZE)
            time.sleep(0.25)
        elif st == "minimize":
            self.user32.ShowWindow(hwnd, SW_MINIMIZE)
            time.sleep(0.15)
        elif st in {"restore", "normal"}:
            self.user32.ShowWindow(hwnd, SW_RESTORE)
            time.sleep(0.15)
        if any(v is not None for v in (x, y, width, height)):
            if self.user32.IsIconic(hwnd):
                self.user32.ShowWindow(hwnd, SW_RESTORE)
                time.sleep(0.1)
            nx = int(win.x if x is None else x)
            ny = int(win.y if y is None else y)
            nw = int(win.width if width is None else width)
            nh = int(win.height if height is None else height)
            self.user32.MoveWindow(hwnd, nx, ny, max(50, nw), max(50, nh), True)
            time.sleep(0.15)
        return self.resolve_window(window_id=win.window_id) or win

    def kill_app(self, pid: int = 0, name: str = "") -> dict[str, Any]:
        if pid:
            r = subprocess.run(["taskkill", "/PID", str(int(pid)), "/F"], capture_output=True, text=True, timeout=15)
            return {"ok": r.returncode == 0, "pid": pid, "output": (r.stdout + r.stderr).strip()}
        if name:
            img = name if name.lower().endswith(".exe") else f"{name}.exe"
            r = subprocess.run(["taskkill", "/IM", img, "/F"], capture_output=True, text=True, timeout=15)
            return {"ok": r.returncode == 0, "name": img, "output": (r.stdout + r.stderr).strip()}
        raise ValueError("Provide pid or name")

    def get_focused_element(self, window_id: int = 0) -> dict[str, Any] | None:
        """Fast non-blocking readout of the currently focused UI Automation control."""
        if window_id and not self._is_responsive(self._active_popup(int(window_id)), timeout_ms=400):
            return None
        try:
            payload = _UIA_WORKER.call({"op": "focused"}, timeout_s=2.0)
            if not payload or not payload.get("ok"):
                return None
            return {
                "role": str(payload.get("role") or ""),
                "name": str(payload.get("name") or ""),
                "value": str(payload.get("value") or ""),
                "bounds": {
                    "x": int(payload.get("x") or 0),
                    "y": int(payload.get("y") or 0),
                    "width": int(payload.get("width") or 0),
                    "height": int(payload.get("height") or 0),
                },
            }
        except Exception:
            return None

    # ------------------------------------------------------------------ UI Automation
    def get_ui_tree(
        self,
        window_id: int = 0,
        pid: int = 0,
        title: str = "",
        max_depth: int = 8,
        max_elements: int = 2500,
        query: str = "",
        timeout_ms: int = 15000,
    ) -> tuple[WindowInfo | None, list[UIElement], bool]:
        win = self.resolve_window(window_id=window_id, title=title, pid=pid)
        if not win:
            return None, [], True
        target_hwnd = self._active_popup(int(win.window_id))
        if not self._is_responsive(target_hwnd, timeout_ms=1000):
            return win, [], True
        timeout_s = max(3.0, min(float(timeout_ms or 8000) / 1000.0, 10.0))
        cap = max(10, min(int(max_elements or 600), 1500))
        depth = max(1, min(int(max_depth or 8), 16))
        try:
            payload = _UIA_WORKER.call(
                {"op": "tree", "hwnd": int(target_hwnd), "max_depth": depth, "max_elements": cap, "query": str(query or "")},
                timeout_s=timeout_s,
            )
        except TimeoutError:
            return win, [], True
        if not payload or (payload.get("ok") is False and not payload.get("elements")):
            return win, [], True
        elems: list[UIElement] = []
        for item in payload.get("elements") or []:
            elems.append(
                UIElement(
                    element_index=int(item.get("element_index") or len(elems) + 1),
                    role=str(item.get("role") or "Control"),
                    name=str(item.get("name") or ""),
                    value=str(item.get("value") or ""),
                    automation_id=str(item.get("automation_id") or ""),
                    class_name=str(item.get("class_name") or ""),
                    is_enabled=bool(item.get("is_enabled", True)),
                    is_offscreen=bool(item.get("is_offscreen", False)),
                    depth=int(item.get("depth") or 0),
                    x=int(item.get("x") or 0),
                    y=int(item.get("y") or 0),
                    width=int(item.get("width") or 0),
                    height=int(item.get("height") or 0),
                    actions=list(item.get("actions") or []),
                    runtime_id=str(item.get("runtime_id") or ""),
                )
            )
        return win, elems, bool(payload.get("degraded", len(elems) <= 2))

    def _run_uia_action(self, hwnd: int, runtime_id: str, action: str, value: str = "") -> dict[str, Any]:
        return _UIA_WORKER.call(
            {"op": "act", "hwnd": int(hwnd), "runtime_id": str(runtime_id), "action": str(action), "value": str(value)},
            timeout_s=8.0,
        )

    def invoke_element(self, element: UIElement, window_id: int = 0) -> dict[str, Any]:
        if window_id and element.runtime_id and any(a in element.actions for a in ("invoke", "select", "toggle")):
            res = self._run_uia_action(window_id, element.runtime_id, "invoke")
            if res.get("ok"):
                return res
        return super().invoke_element(element, window_id=window_id)

    def set_element_value(self, element: UIElement, value: str, window_id: int = 0) -> dict[str, Any]:
        if window_id and element.runtime_id and "set_value" in element.actions:
            res = self._run_uia_action(window_id, element.runtime_id, "set_value", value=value)
            if res.get("ok"):
                return res
        return super().set_element_value(element, value, window_id=window_id)

    # ------------------------------------------------------------------ input primitives
    def _send(self, *inputs) -> None:
        arr = (self._INPUT * len(inputs))(*inputs)
        sent = self.user32.SendInput(len(inputs), arr, ctypes.sizeof(self._INPUT))
        if sent != len(inputs):
            err = ctypes.get_last_error()
            raise OSError(f"SendInput failed (sent {sent}/{len(inputs)}, winerr={err}; elevated or secure desktop?)")

    def _mouse_input(self, flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> None:
        inp = self._INPUT(
            type=INPUT_MOUSE,
            u=self._INPUTUNION(
                mi=self._MOUSEINPUT(dx=dx, dy=dy, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0, dwExtraInfo=0)
            ),
        )
        self._send(inp)

    def _key_vk(self, vk: int, up: bool = False) -> None:
        flags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if vk in WIN_EXTENDED else 0)
        inp = self._INPUT(
            type=INPUT_KEYBOARD,
            u=self._INPUTUNION(ki=self._KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)),
        )
        self._send(inp)

    def _to_abs(self, x: int, y: int) -> tuple[int, int]:
        vx, vy, vw, vh = self.get_screen_bounds()
        vw = max(1, vw)
        vh = max(1, vh)
        ax = int((x - vx) * 65536 / vw + 0.5 * 65536 / vw)
        ay = int((y - vy) * 65536 / vh + 0.5 * 65536 / vh)
        return max(0, min(65535, ax)), max(0, min(65535, ay))

    def move_mouse(self, x: int, y: int) -> None:
        ax, ay = self._to_abs(int(x), int(y))
        self._mouse_input(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, dx=ax, dy=ay)

    def mouse_down(self, button: str = "left") -> None:
        flag = {"left": MOUSEEVENTF_LEFTDOWN, "right": MOUSEEVENTF_RIGHTDOWN, "middle": MOUSEEVENTF_MIDDLEDOWN}[button]
        self._mouse_input(flag)

    def mouse_up(self, button: str = "left") -> None:
        flag = {"left": MOUSEEVENTF_LEFTUP, "right": MOUSEEVENTF_RIGHTUP, "middle": MOUSEEVENTF_MIDDLEUP}[button]
        self._mouse_input(flag)

    def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
        btn = button.lower()
        if btn not in {"left", "right", "middle"}:
            raise ValueError(f"Invalid mouse button: {button}")
        self.check_failsafe()
        self.move_mouse(int(x), int(y))
        time.sleep(0.05)
        for _ in range(max(1, min(int(clicks), 3))):
            self.mouse_down(btn)
            time.sleep(0.035)
            self.mouse_up(btn)
            time.sleep(0.06)

    def scroll(self, amount: int = 3, x: int | None = None, y: int | None = None, horizontal: int = 0) -> None:
        self.check_failsafe()
        if x is not None and y is not None:
            self.move_mouse(int(x), int(y))
            time.sleep(0.03)
        if amount:
            self._mouse_input(MOUSEEVENTF_WHEEL, data=-120 * int(amount))
        if horizontal:
            self._mouse_input(MOUSEEVENTF_HWHEEL, data=120 * int(horizontal))

    def type_text(self, text: str) -> None:
        for ch in str(text):
            if ch == "\n":
                self._key_vk(WIN_VK["enter"], up=False)
                self._key_vk(WIN_VK["enter"], up=True)
                time.sleep(0.01)
                continue
            if ch == "\t":
                self._key_vk(WIN_VK["tab"], up=False)
                self._key_vk(WIN_VK["tab"], up=True)
                time.sleep(0.01)
                continue
            units = struct.unpack(f"<{len(ch.encode('utf-16-le')) // 2}H", ch.encode("utf-16-le"))
            inputs = []
            for u in units:
                inputs.append(
                    self._INPUT(
                        type=INPUT_KEYBOARD,
                        u=self._INPUTUNION(
                            ki=self._KEYBDINPUT(wVk=0, wScan=u, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
                        ),
                    )
                )
                inputs.append(
                    self._INPUT(
                        type=INPUT_KEYBOARD,
                        u=self._INPUTUNION(
                            ki=self._KEYBDINPUT(
                                wVk=0, wScan=u, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
                            )
                        ),
                    )
                )
            self._send(*inputs)
            time.sleep(0.005)

    def press_key(self, key: str, modifiers: list[str] | None = None) -> None:
        mods = [normalize_key(m) for m in (modifiers or []) if str(m).strip()]
        k = normalize_key(key)
        self.hotkey([*mods, k])

    def hotkey(self, keys: list[str]) -> None:
        parsed = parse_hotkey(keys)
        unknown = [k for k in parsed if k not in WIN_VK]
        if unknown:
            raise ValueError(f"Unknown Windows key(s): {', '.join(unknown)}")
        codes = [WIN_VK[k] for k in parsed]
        for c in codes:
            self._key_vk(c, up=False)
            time.sleep(0.015)
        time.sleep(0.03)
        for c in reversed(codes):
            self._key_vk(c, up=True)
            time.sleep(0.015)

    # ------------------------------------------------------------------ clipboard
    def clipboard_read(self) -> dict[str, Any]:
        if not self.user32.OpenClipboard(None):
            raise OSError("Could not open clipboard")
        try:
            has_img = bool(self.user32.IsClipboardFormatAvailable(CF_DIB))
            text = ""
            if self.user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                handle = self.user32.GetClipboardData(CF_UNICODETEXT)
                if handle:
                    ptr = self.kernel32.GlobalLock(handle)
                    if ptr:
                        try:
                            text = ctypes.wstring_at(ptr)
                        finally:
                            self.kernel32.GlobalUnlock(handle)
            return {"ok": True, "text": text, "has_image": has_img}
        finally:
            self.user32.CloseClipboard()

    def clipboard_write(self, text: str) -> None:
        encoded = (str(text) + "\x00").encode("utf-16-le")
        if not self.user32.OpenClipboard(None):
            raise OSError("Could not open clipboard")
        try:
            self.user32.EmptyClipboard()
            hmem = self.kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
            if not hmem:
                raise OSError("GlobalAlloc failed")
            ptr = self.kernel32.GlobalLock(hmem)
            if not ptr:
                self.kernel32.GlobalFree(hmem)
                raise OSError("GlobalLock failed")
            ctypes.memmove(ptr, encoded, len(encoded))
            self.kernel32.GlobalUnlock(hmem)
            if not self.user32.SetClipboardData(CF_UNICODETEXT, hmem):
                self.kernel32.GlobalFree(hmem)
                raise OSError("SetClipboardData failed")
        finally:
            self.user32.CloseClipboard()

    def clipboard_write_image(self, png_bytes: bytes) -> None:
        from PIL import Image

        with Image.open(io.BytesIO(png_bytes)) as img:
            # Flatten RGBA transparency onto crisp white so Paint / editors don't render black backgrounds
            if img.mode in {"RGBA", "LA", "P"}:
                rgba = img.convert("RGBA")
                bg = Image.new("RGB", rgba.size, (255, 255, 255))
                bg.paste(rgba, mask=rgba.split()[3])
                rgb = bg
            else:
                rgb = img.convert("RGB")
            bmp_buf = io.BytesIO()
            rgb.save(bmp_buf, format="BMP")
            dib = bmp_buf.getvalue()[14:]  # strip BITMAPFILEHEADER
        if not self.user32.OpenClipboard(None):
            raise OSError("Could not open clipboard")
        try:
            self.user32.EmptyClipboard()
            hmem = self.kernel32.GlobalAlloc(GMEM_MOVEABLE, len(dib))
            if not hmem:
                raise OSError("GlobalAlloc failed")
            ptr = self.kernel32.GlobalLock(hmem)
            if not ptr:
                self.kernel32.GlobalFree(hmem)
                raise OSError("GlobalLock failed")
            ctypes.memmove(ptr, dib, len(dib))
            self.kernel32.GlobalUnlock(hmem)
            if not self.user32.SetClipboardData(CF_DIB, hmem):
                self.kernel32.GlobalFree(hmem)
                raise OSError("SetClipboardData(CF_DIB) failed")
        finally:
            self.user32.CloseClipboard()
