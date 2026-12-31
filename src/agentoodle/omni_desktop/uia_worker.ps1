$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName WindowsBase
# Without these a checkbox, a button and a text field of an older program are all told as "Pane" (2026-12-31).
try {
  $asm = [System.Reflection.Assembly]::LoadWithPartialName('UIAutomationClientsideProviders')
  [void][System.Windows.Automation.AutomationElement]::RootElement      # it refuses them before the first question
  if ($null -ne $asm) { [System.Windows.Automation.ClientSettings]::RegisterClientSideProviderAssembly($asm.GetName()) }
} catch {}
# The console speaks an old alphabet: "Uber Rs 50" came as "?ber ? 50", and was written so into a field (2026-12-31).
$utf8 = New-Object System.Text.UTF8Encoding($false)
$stdin = New-Object System.IO.StreamReader([Console]::OpenStandardInput(), $utf8)
$stdout = New-Object System.IO.StreamWriter([Console]::OpenStandardOutput(), $utf8)
$stdout.AutoFlush = $true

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
    [System.Windows.Automation.AutomationElement]::IsTextPatternAvailableProperty,
    [System.Windows.Automation.ValuePattern]::ValueProperty,
    [System.Windows.Automation.TogglePattern]::ToggleStateProperty,
    [System.Windows.Automation.SelectionItemPattern]::IsSelectedProperty,
    [System.Windows.Automation.ExpandCollapsePattern]::ExpandCollapseStateProperty
  )) { $cache.Add($prop) }

  $list = New-Object System.Collections.Generic.List[object]
  $q = ([string]$Query).ToLower().Trim()
  $idxRef = @{ v = 0 }
  $AE = [System.Windows.Automation.AutomationElement]
  $VP = [System.Windows.Automation.ValuePattern]
  $more = @{ v = $false }

  function WalkCached([System.Windows.Automation.AutomationElement]$el, [int]$depth) {
    if ($list.Count -ge $MaxElements -or $depth -gt $MaxDepth) { $more.v = $true; return }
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
      $state = @()
      $actions = New-Object System.Collections.Generic.List[string]
      if ($el.GetCachedPropertyValue($AE::IsInvokePatternAvailableProperty) -eq $true) { $actions.Add('invoke') }
      if ($el.GetCachedPropertyValue($AE::IsTogglePatternAvailableProperty) -eq $true) { $actions.Add('toggle'); $state += [string]$el.GetCachedPropertyValue([System.Windows.Automation.TogglePattern]::ToggleStateProperty) }
      if ($el.GetCachedPropertyValue($AE::IsSelectionItemPatternAvailableProperty) -eq $true) { $actions.Add('select'); if ($el.GetCachedPropertyValue([System.Windows.Automation.SelectionItemPattern]::IsSelectedProperty) -eq $true) { $state += 'Selected' } }
      if ($el.GetCachedPropertyValue($AE::IsExpandCollapsePatternAvailableProperty) -eq $true) { $actions.Add('expand'); $state += [string]$el.GetCachedPropertyValue([System.Windows.Automation.ExpandCollapsePattern]::ExpandCollapseStateProperty) }
      if ($el.GetCachedPropertyValue($AE::IsValuePatternAvailableProperty) -eq $true) {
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
          state = [string]($state -join ',')
        })
      }
      $children = $el.CachedChildren
      # A document tells its text in another way than a field does: what stood in Notepad was not told at all (2026-12-31).
      if ($match -and $val -eq '' -and $ct -in 'Document','Edit' -and ($null -eq $children -or $children.Count -eq 0) -and $list.Count -gt 0 -and $el.GetCachedPropertyValue($AE::IsTextPatternAvailableProperty) -eq $true) {
        $text = Get-Text $root ($list[$list.Count - 1].runtime_id)
        if ($text) { $list[$list.Count - 1].value = [string]$text }
      }
      if ($null -ne $children) {
        for ($i = 0; $i -lt $children.Count; $i++) {
          if ($list.Count -ge $MaxElements) { $more.v = $true; break }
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
    more = [bool]$more.v
    elements = $list.ToArray()
  } | ConvertTo-Json -Depth 4 -Compress)
}

function Get-Text($root, [string]$RuntimeId) {
  try {
    $cond = New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::RuntimeIdProperty, [int[]]($RuntimeId.Split('.') | ForEach-Object { [int]$_ }))
    $live = $root.FindFirst([System.Windows.Automation.TreeScope]::Subtree, $cond)
    if ($null -eq $live) { return '' }
    return [string]$live.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern).DocumentRange.GetText(-1)
  } catch { return '' }
}

function Get-TextPayload([Int64]$Hwnd) {
  $AE = [System.Windows.Automation.AutomationElement]
  $root = $AE::FromHandle([IntPtr]$Hwnd)
  $kind = New-Object System.Windows.Automation.OrCondition((New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)), (New-Object System.Windows.Automation.PropertyCondition($AE::ControlTypeProperty, [System.Windows.Automation.ControlType]::Edit)))
  $cond = New-Object System.Windows.Automation.AndCondition($kind, (New-Object System.Windows.Automation.PropertyCondition($AE::IsTextPatternAvailableProperty, $true)), (New-Object System.Windows.Automation.PropertyCondition($AE::IsPasswordProperty, $false)))
  $parts = New-Object System.Collections.Generic.List[object]
  foreach ($el in $root.FindAll([System.Windows.Automation.TreeScope]::Subtree, $cond)) {
    try {
      $text = [string]$el.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern).DocumentRange.GetText(-1)
      if ($text.Trim() -eq '') { continue }
      $parts.Add([pscustomobject]@{ role = ($el.Current.ControlType.ProgrammaticName -replace '^ControlType\.', ''); name = [string]$el.Current.Name; shown = -not [bool]$el.Current.IsOffscreen; text = $text })
    } catch {}
  }
  return ([pscustomobject]@{ ok = $true; parts = $parts.ToArray() } | ConvertTo-Json -Depth 4 -Compress)
}

function Invoke-UiaAction([Int64]$Hwnd, [string]$RuntimeId, [string]$Action, [string]$Value) {
  $targetIds = [int[]]($RuntimeId.Split('.') | ForEach-Object { [int]$_ })
  $cond = New-Object System.Windows.Automation.PropertyCondition(
    [System.Windows.Automation.AutomationElement]::RuntimeIdProperty, $targetIds
  )
  $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Hwnd)
  $el = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
  if ($null -eq $el) { return '{"ok":false,"error":"element_not_found"}' }
  if ($Action -eq 'focus') { $el.SetFocus(); return '{"ok":true,"has_keyboard":' + ([string]$el.Current.HasKeyboardFocus).ToLower() + '}' }
  if ($Action -eq 'read') {
    $p = $null; $text = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) { $text = [string]$p.Current.Value }
    elseif ($el.TryGetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern, [ref]$p)) { $text = [string]$p.DocumentRange.GetText(-1) }
    return ([pscustomobject]@{ ok = ($null -ne $text); text = $text } | ConvertTo-Json -Compress)
  }
  if ($Action -eq 'invoke') {
    $p = $null
    if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) { $p.Invoke(); return '{"ok":true,"method":"InvokePattern"}' }
    if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p)) { $p.Select(); return '{"ok":true,"method":"SelectionItemPattern"}' }
    if ($el.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$p)) {
      $p.Toggle()                                   # a box that is ticked is unticked by a click; that was refused, and told as done (2026-12-31)
      return '{"ok":true,"method":"TogglePattern","now":"' + [string]$p.Current.ToggleState + '"}'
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
    name = $name
    value = $val
    x = $rx; y = $ry; width = $rw; height = $rh
  }
  return ($out | ConvertTo-Json -Compress)
}

function Get-AtPayload([double]$X, [double]$Y) {
  $el = [System.Windows.Automation.AutomationElement]::FromPoint((New-Object System.Windows.Point $X, $Y))
  $walk = [System.Windows.Automation.TreeWalker]::ControlViewWalker
  for ($i = 0; $i -lt 3 -and $null -ne $el -and -not $el.Current.Name; $i++) { $el = $walk.GetParent($el) }   # a picture on a button has no name, the button has
  if ($null -eq $el) { return '{"ok":false}' }
  return ([pscustomobject]@{ ok = $true; role = ($el.Current.ControlType.ProgrammaticName -replace '^ControlType\.', ''); name = [string]$el.Current.Name } | ConvertTo-Json -Compress)
}

$stdout.WriteLine('{"ready":true}')

while ($true) {
  $line = $stdin.ReadLine()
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
    } elseif ($req.op -eq 'text') {
      $resp = Get-TextPayload ([Int64]$req.hwnd)
    } elseif ($req.op -eq 'at') {
      $resp = Get-AtPayload ([double]$req.x) ([double]$req.y)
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
  $stdout.WriteLine($resp)
}
