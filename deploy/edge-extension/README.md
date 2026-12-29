# Agentoodle Edge/Chrome Fast Control

Two fast options for driving a real, visible external Microsoft Edge window (with your logins saved):

## Option A — Dedicated Persistent CDP Edge Profile (recommended, fastest)
Run:
```powershell
.\scripts\launch-edge-cdp.ps1
```
Sign into your sites (Blinkit, Gmail, etc.) once in that window. Sessions persist in `%LOCALAPPDATA%\Agentoodle\EdgeProfile`, and Agentoodle connects instantly over `http://127.0.0.1:9222` (no UIAutomation walks, no focus stealing, no headless bot flags).

Optional env vars:
- `AGENTOODLE_CDP_URL` (default `http://127.0.0.1:9222`)
- `AGENTOODLE_AUTO_CDP_EDGE=1` (auto-launches persistent Edge on URL tasks if port 9222 isn't open yet)
- `AGENTOODLE_BROWSER_PROFILE_DIR` (override profile folder)

## Option B — Control Your Existing Default Edge Profile (extension relay, Priority 0!)
Chromium 136+ blocks `--remote-debugging-port` on the default profile directory. The Agentoodle extension relay connects straight to your **already-open, already-logged-in Edge window** via `ws://127.0.0.1:9223` (served automatically by `extension_relay.py` — zero new empty browser window, zero login walls!):
1. Open `edge://extensions`
2. Enable **Developer mode**
3. Click **Load unpacked** and select `deploy/edge-extension`

Once loaded, `BrowserController` detects it automatically as **Priority 0** (`driver: "extension_relay"`).
