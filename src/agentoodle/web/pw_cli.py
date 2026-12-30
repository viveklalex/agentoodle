"""Default browser engine powered by official Microsoft ``@playwright/cli`` (0.1.x).

Uses token-efficient YAML accessibility snapshots, targeted ``find`` searches, exact
``eval`` JavaScript extraction, and persistent daemon sessions with zero custom CDP code
and zero debugging ports.

Modes:
- **Extension mode** (``DESKTOP_HOST_BROWSER_EXTENSION=true`` or ``PLAYWRIGHT_MCP_EXTENSION_TOKEN`` set):
  attaches straight to the user's real logged-in Microsoft Edge / Chrome browser via the
  official Playwright Extension (``playwright-cli -s=<session> attach --extension=<channel>``).
  Never silently falls back to a different browser (e.g. Brave or bundled Chromium) when the
  extension is missing — returns a clear, actionable install message instead.
- **Isolated mode** (default when extension mode is off):
  launches a persistent session via ``playwright-cli -s=<session> open --browser=<channel> --persistent``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import time
from typing import Any

from agentoodle.web.browser_controller import detect_block, normalize_host

logger = logging.getLogger(__name__)

DEFAULT_SESSION = "agentoodle"
EXTENSION_CHANNELS = {"msedge", "chrome"}


def _env_truthy(name: str) -> bool | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    return None


def extension_mode() -> bool:
    flag = _env_truthy("DESKTOP_HOST_BROWSER_EXTENSION")
    if flag is not None:
        return flag
    return bool((os.environ.get("PLAYWRIGHT_MCP_EXTENSION_TOKEN") or "").strip())


def cli_binary() -> str | None:
    """Locate ``playwright-cli`` across Windows, macOS, and Linux."""
    candidates = ("playwright-cli.cmd", "playwright-cli") if sys.platform == "win32" else ("playwright-cli",)
    for name in candidates:
        found = shutil.which(name)
        if found:
            return found
    return None


def cli_available() -> bool:
    return cli_binary() is not None


def configured_backend() -> str:
    raw = (os.environ.get("AGENTOODLE_BROWSER_BACKEND") or "cli").strip().lower()
    if raw in {"cli", "playwright-cli", "playwright_cli", "default"}:
        return "cli"
    if raw in {"mcp", "playwright-mcp", "playwright_mcp"}:
        return "mcp"
    if raw in {"controller", "python", "playwright"}:
        return "controller"
    return "cli"


def cli_backend_enabled() -> bool:
    return configured_backend() == "cli" and cli_available()


def session_name() -> str:
    raw = (os.environ.get("AGENTOODLE_PLAYWRIGHT_SESSION") or DEFAULT_SESSION).strip()
    return re.sub(r"[^a-zA-Z0-9_-]", "-", raw) or DEFAULT_SESSION


def resolve_channel(browser_hint: str = "") -> str:
    hint = (browser_hint or "").strip().lower()
    if hint in {"edge", "msedge", "microsoft edge"}:
        return "msedge"
    if hint in {"chrome", "google chrome"}:
        return "chrome"
    if hint in {"firefox", "mozilla firefox"}:
        return "firefox"
    if hint in {"webkit", "safari"}:
        return "webkit"
    if hint in {"brave", "brave browser"}:
        return "brave"
    env_ch = (os.environ.get("DESKTOP_HOST_BROWSER") or os.environ.get("AGENTOODLE_BROWSER_CHANNEL") or "").strip().lower()
    if env_ch in {"edge", "msedge", "microsoft edge"}:
        return "msedge"
    if env_ch in {"chrome", "google chrome"}:
        return "chrome"
    if env_ch in {"firefox", "webkit"}:
        return env_ch
    # Default: Edge on Windows (primary target for logged-in extension tabs), Chrome elsewhere.
    return "msedge" if sys.platform == "win32" else "chrome"


def _channel_label(channel: str) -> str:
    return {
        "msedge": "Microsoft Edge",
        "chrome": "Google Chrome",
        "firefox": "Mozilla Firefox",
        "webkit": "WebKit/Safari",
        "brave": "Brave",
    }.get(channel, channel)


def _normalize_ref_target(target: str) -> str:
    raw = str(target or "").strip()
    m_ref = re.match(r"^\[(e\d+)\]", raw)
    if m_ref:
        return m_ref.group(1)
    return raw


def _build_command(binary: str, args: list[str], *, session: str | None = None, as_json: bool = False) -> list[str]:
    cmd = [binary]
    if session:
        cmd.append(f"-s={session}")
    cmd.extend(args)
    if as_json and "--json" not in args:
        cmd.append("--json")
    return cmd


def _parse_json_stdout(stdout: str) -> dict[str, Any] | list[Any] | None:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        pass
    # Handle trailing or prefixed non-JSON status lines cleanly.
    for marker in ("{", "["):
        idx = text.find(marker)
        if idx >= 0:
            try:
                return json.loads(text[idx:])
            except ValueError:
                continue
    return None


def _extract_page_meta(text: str) -> tuple[str, str]:
    url, title = "", ""
    m_url = re.search(r"(?:Page URL|URL):\s*(\S+)", text or "")
    if m_url:
        url = m_url.group(1).strip()
    m_title = re.search(r"(?:Page Title|Title):\s*(.+)", text or "")
    if m_title:
        title = m_title.group(1).strip()
    return url, title


class PlaywrightCLI:
    """Thin async wrapper around the official ``@playwright/cli`` daemon."""

    def __init__(self, *, session: str | None = None) -> None:
        self._session = session or session_name()
        self._attached_channel: str = ""
        self._preferred_channel: str = ""
        self._blocked_hosts: dict[str, float] = {}
        self._lock = asyncio.Lock()

    def set_preferred_browser(self, browser_hint: str) -> None:
        if browser_hint:
            self._preferred_channel = resolve_channel(browser_hint)

    def _effective_channel(self, browser_hint: str = "") -> str:
        if browser_hint:
            return resolve_channel(browser_hint)
        if self._attached_channel:
            return self._attached_channel
        if self._preferred_channel:
            return self._preferred_channel
        return resolve_channel("")

    async def _exec(
        self,
        args: list[str],
        *,
        use_session: bool = True,
        as_json: bool = False,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        binary = cli_binary()
        if not binary:
            return {
                "ok": False,
                "error": (
                    "@playwright/cli is not installed on this computer. "
                    "Install it with: npm install -g @playwright/cli@latest"
                ),
            }
        cmd = _build_command(binary, args, session=self._session if use_session else None, as_json=as_json)
        env = dict(os.environ)
        # Forward optional Playwright Extension token cleanly without logging it.
        if (os.environ.get("PLAYWRIGHT_MCP_EXTENSION_TOKEN") or "").strip():
            env["PLAYWRIGHT_MCP_EXTENSION_TOKEN"] = os.environ["PLAYWRIGHT_MCP_EXTENSION_TOKEN"].strip()
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            return {"ok": False, "error": f"playwright-cli timed out after {int(timeout)}s ({args[0] if args else ''})"}
        except OSError as exc:
            return {"ok": False, "error": f"Failed to run playwright-cli: {exc}"}

        stdout = (stdout_b or b"").decode("utf-8", errors="replace").strip()
        stderr = (stderr_b or b"").decode("utf-8", errors="replace").strip()
        parsed = _parse_json_stdout(stdout) if as_json else None
        if proc.returncode != 0:
            err_text = stderr or stdout or f"exit code {proc.returncode}"
            return {"ok": False, "error": err_text[:1200], "stdout": stdout, "stderr": stderr, "returncode": proc.returncode}
        return {"ok": True, "stdout": stdout, "stderr": stderr, "json": parsed, "returncode": 0}

    async def list_all(self) -> dict[str, Any]:
        res = await self._exec(["list", "--all"], use_session=False, as_json=True, timeout=10.0)
        if not res.get("ok"):
            return res
        data = res.get("json")
        if not isinstance(data, dict):
            return {"ok": False, "error": "Unexpected output from playwright-cli list --all --json"}
        return {"ok": True, **data}

    async def status(self) -> dict[str, Any]:
        binary = cli_binary()
        if not binary:
            return {
                "installed": False,
                "backend": configured_backend(),
                "mode": "extension" if extension_mode() else "isolated",
                "session": self._session,
                "install_hint": "npm install -g @playwright/cli@latest",
            }
        ver_res = await self._exec(["--version"], use_session=False, timeout=5.0)
        version = (ver_res.get("stdout") or "").splitlines()[0].strip() if ver_res.get("ok") else ""
        listing = await self.list_all()
        profiles: dict[str, list[dict[str, Any]]] = {}
        if listing.get("ok"):
            for entry in listing.get("channelSessions") or []:
                ch = str(entry.get("channel") or "")
                if ch:
                    profiles[ch] = [
                        {
                            "dirName": str(p.get("dirName") or ""),
                            "name": str(p.get("name") or ""),
                            "extensionInstalled": bool(p.get("extensionInstalled")),
                        }
                        for p in (entry.get("profiles") or [])
                    ]
        return {
            "installed": True,
            "version": version,
            "backend": configured_backend(),
            "mode": "extension" if extension_mode() else "isolated",
            "session": self._session,
            "attached_channel": self._attached_channel,
            "extension_profiles": profiles,
            "active_sessions": listing.get("browsers") or [] if listing.get("ok") else [],
        }

    def _extension_installed_for(self, listing: dict[str, Any], channel: str) -> tuple[bool, list[str]]:
        names: list[str] = []
        for entry in listing.get("channelSessions") or []:
            if str(entry.get("channel") or "").lower() != channel.lower():
                continue
            for p in entry.get("profiles") or []:
                p_name = str(p.get("dirName") or p.get("name") or "Default")
                names.append(p_name)
                if p.get("extensionInstalled"):
                    return True, names
        return False, names

    def _session_exists(self, listing: dict[str, Any]) -> bool:
        for b in listing.get("browsers") or []:
            if isinstance(b, dict):
                if str(b.get("name") or b.get("session") or "") == self._session:
                    return True
            elif str(b) == self._session:
                return True
        return False

    async def ensure_session(self, browser_hint: str = "", *, initial_url: str = "") -> dict[str, Any]:
        """Ensure the ``playwright-cli`` daemon session is attached (extension mode) or opened (isolated mode)."""
        async with self._lock:
            channel = self._effective_channel(browser_hint)
            use_ext = extension_mode()
            listing = await self.list_all()
            if not listing.get("ok"):
                return listing

            if self._session_exists(listing) and (not browser_hint or self._attached_channel == channel):
                return {"ok": True, "session": self._session, "channel": channel, "mode": "extension" if use_ext else "isolated", "reused": True}

            if use_ext:
                if channel not in EXTENSION_CHANNELS:
                    return {
                        "ok": False,
                        "needs_extension": True,
                        "channel": channel,
                        "error": (
                            f"Playwright Extension mode supports Microsoft Edge and Google Chrome (not {_channel_label(channel)}). "
                            "Install the official Playwright Extension in Edge or Chrome, or disable DESKTOP_HOST_BROWSER_EXTENSION."
                        ),
                    }
                installed, profiles = self._extension_installed_for(listing, channel)
                if not installed:
                    prof_hint = f" (checked profiles: {', '.join(profiles)})" if profiles else ""
                    return {
                        "ok": False,
                        "needs_extension": True,
                        "channel": channel,
                        "error": (
                            f"The official Playwright Extension is not installed in {_channel_label(channel)}{prof_hint}. "
                            f"Install 'Playwright Extension' from the Chrome Web Store in {_channel_label(channel)}, "
                            "click Approve when prompted, and retry. (Refusing to silently open a different browser or blank profile.)"
                        ),
                    }
                attach_args = ["attach", f"--extension={channel}", "--session-color=blue"]
                res = await self._exec(attach_args, use_session=True, timeout=30.0)
                if not res.get("ok"):
                    return {
                        "ok": False,
                        "needs_extension": True,
                        "channel": channel,
                        "error": (
                            f"Could not attach playwright-cli to {_channel_label(channel)} via Playwright Extension: "
                            f"{res.get('error')}. Make sure {_channel_label(channel)} is open and approve the extension prompt."
                        ),
                    }
                self._attached_channel = channel
                return {"ok": True, "session": self._session, "channel": channel, "mode": "extension", "driver": "playwright-cli+extension"}

            # Isolated persistent session mode.
            open_args = ["open"]
            if initial_url:
                open_args.append(initial_url)
            open_args.extend(["--browser", channel, "--persistent"])
            if (os.environ.get("AGENTOODLE_BROWSER_HEADLESS") or "").strip().lower() in {"0", "false", "no", "off"}:
                open_args.append("--headed")
            res = await self._exec(open_args, use_session=True, timeout=45.0)
            if not res.get("ok"):
                return {
                    "ok": False,
                    "channel": channel,
                    "error": f"playwright-cli failed to open {_channel_label(channel)}: {res.get('error')}",
                }
            self._attached_channel = channel
            url, title = _extract_page_meta(str(res.get("stdout") or ""))
            return {
                "ok": True,
                "session": self._session,
                "channel": channel,
                "mode": "isolated",
                "driver": "playwright-cli",
                "url": url or initial_url,
                "title": title,
            }

    async def goto(self, url: str, *, browser_hint: str = "") -> dict[str, Any]:
        target = str(url or "").strip()
        if not target:
            return {"ok": False, "error": "empty_url"}
        if "://" not in target:
            target = "https://" + target
        want_host = normalize_host(target)

        blocked_until = self._blocked_hosts.get(want_host, 0.0)
        if want_host and blocked_until > time.monotonic():
            wait_s = max(1, int(blocked_until - time.monotonic()))
            return {
                "ok": False,
                "blocked": True,
                "url": target,
                "error": (
                    f"{want_host} recently blocked automation or required human verification "
                    f"(cooldown {wait_s}s). Do not retry-loop; ask the user to complete it directly."
                ),
            }

        ensured = await self.ensure_session(browser_hint=browser_hint, initial_url=target)
        if not ensured.get("ok"):
            return ensured

        # If `open` already loaded the initial URL in isolated mode, avoid a duplicate reload.
        if not ensured.get("reused") and ensured.get("mode") == "isolated" and ensured.get("url"):
            out_url, out_title = str(ensured.get("url") or target), str(ensured.get("title") or "")
        else:
            res = await self._exec(["goto", target], use_session=True, timeout=30.0)
            if not res.get("ok"):
                return {**res, "driver": f"playwright-cli+{ensured.get('mode')}"}
            out_url, out_title = _extract_page_meta(str(res.get("stdout") or ""))
            out_url = out_url or target

        reason = detect_block(None, out_title)
        if reason:
            if want_host:
                self._blocked_hosts[want_host] = time.monotonic() + 120.0
            return {
                "ok": False,
                "blocked": True,
                "url": out_url,
                "title": out_title,
                "driver": f"playwright-cli+{ensured.get('mode')}",
                "channel": ensured.get("channel"),
                "error": (
                    f"{want_host or target} returned {reason}. Stop automating this page immediately — "
                    "ask the user to complete login/verification in the visible browser window."
                ),
            }
        if want_host:
            self._blocked_hosts.pop(want_host, None)
        return {
            "ok": True,
            "url": out_url,
            "title": out_title,
            "driver": f"playwright-cli+{ensured.get('mode')}",
            "channel": ensured.get("channel"),
        }

    async def snapshot(self, *, target: str = "", depth: int = 0, max_chars: int = 8000) -> dict[str, Any]:
        args = ["snapshot"]
        norm_target = _normalize_ref_target(target)
        if norm_target:
            args.append(norm_target)
        if depth and depth > 0:
            args.extend(["--depth", str(int(depth))])
        res = await self._exec(args, use_session=True, timeout=20.0)
        if not res.get("ok"):
            return res
        text = str(res.get("stdout") or "")
        cap = max(500, min(int(max_chars or 8000), 30000))
        truncated = len(text) > cap
        url, title = _extract_page_meta(text)
        return {
            "ok": True,
            "url": url,
            "title": title,
            "snapshot": text[:cap] + ("\n…[truncated; use browser_find(text=...) or snapshot(target=ref, depth=N)]" if truncated else ""),
            "truncated": truncated,
            "driver": "playwright-cli",
        }

    async def find(self, text: str, *, max_results: int = 20, regex: bool = False) -> dict[str, Any]:
        query = str(text or "").strip()
        if not query:
            return {"ok": False, "error": "empty_query"}
        args = ["find", "--regex", query] if regex else ["find", query]
        if max_results and max_results > 0:
            args.extend(["--max-results", str(min(int(max_results), 100))])
        res = await self._exec(args, use_session=True, timeout=15.0)
        if not res.get("ok"):
            return res
        return {"ok": True, "query": query, "matches": str(res.get("stdout") or ""), "driver": "playwright-cli"}

    async def click(self, target: str) -> dict[str, Any]:
        norm = _normalize_ref_target(target)
        if not norm:
            return {"ok": False, "error": "empty_target"}
        res = await self._exec(["click", norm], use_session=True, timeout=15.0)
        if not res.get("ok"):
            return res
        url, title = _extract_page_meta(str(res.get("stdout") or ""))
        return {"ok": True, "target": norm, "url": url, "title": title, "driver": "playwright-cli"}

    async def fill(self, target: str, text: str, *, submit: bool = False) -> dict[str, Any]:
        norm = _normalize_ref_target(target)
        if not norm:
            res = await self._exec(["type", str(text)], use_session=True, timeout=15.0)
        else:
            res = await self._exec(["fill", norm, str(text)], use_session=True, timeout=15.0)
        if not res.get("ok"):
            return res
        if submit:
            pr = await self.press("Enter")
            if not pr.get("ok"):
                return pr
        return {"ok": True, "target": norm, "submitted": bool(submit), "driver": "playwright-cli"}

    async def press(self, key: str) -> dict[str, Any]:
        k = str(key or "Enter").strip() or "Enter"
        res = await self._exec(["press", k], use_session=True, timeout=10.0)
        if not res.get("ok"):
            return res
        return {"ok": True, "key": k, "driver": "playwright-cli"}

    async def scroll(self, direction: str = "down", amount: int = 600) -> dict[str, Any]:
        amt = max(100, min(int(amount or 600), 3000))
        dy = -amt if str(direction or "down").lower() == "up" else amt
        res = await self._exec(["mousewheel", "0", str(dy)], use_session=True, timeout=10.0)
        if not res.get("ok"):
            return res
        return {"ok": True, "direction": direction, "amount": amt, "driver": "playwright-cli"}

    async def eval_js(self, js_func: str, *, target: str = "", fmt: str = "default") -> dict[str, Any]:
        expr = str(js_func or "").strip()
        if not expr:
            return {"ok": False, "error": "empty_js"}
        args = ["eval", expr]
        norm = _normalize_ref_target(target)
        if norm:
            args.append(norm)
        if fmt in {"json", "string", "default"} and fmt != "default":
            args.extend(["--format", fmt])
        res = await self._exec(args, use_session=True, timeout=20.0)
        if not res.get("ok"):
            return res
        return {"ok": True, "result": str(res.get("stdout") or ""), "driver": "playwright-cli"}

    async def run_steps(
        self,
        steps: list[dict[str, Any]],
        *,
        browser_hint: str = "",
        max_chars: int = 8000,
    ) -> dict[str, Any]:
        """Execute multiple ``playwright-cli`` operations in ONE tool call (composite workflow)."""
        if not isinstance(steps, list) or not steps:
            return {"ok": False, "error": "steps must be a non-empty list"}
        results: list[dict[str, Any]] = []
        last_snapshot = ""
        last_matches = ""
        extracted = ""
        last_url = ""
        last_title = ""
        for idx, raw in enumerate(steps[:20]):
            if not isinstance(raw, dict):
                results.append({"step": idx + 1, "ok": False, "error": "step must be an object"})
                break
            op = str(raw.get("op") or raw.get("action") or "").strip().lower()
            if op in {"goto", "navigate", "open"}:
                res = await self.goto(str(raw.get("url") or ""), browser_hint=browser_hint)
                last_url = res.get("url") or last_url
                last_title = res.get("title") or last_title
                results.append({"step": idx + 1, "op": "goto", "ok": bool(res.get("ok")), "url": last_url, **({"error": res.get("error")} if not res.get("ok") else {})})
                if not res.get("ok"):
                    break
            elif op in {"fill", "type", "type_text"}:
                res = await self.fill(str(raw.get("target") or ""), str(raw.get("text") or ""), submit=bool(raw.get("submit", False)))
                results.append({"step": idx + 1, "op": "fill", "ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})})
                if not res.get("ok"):
                    break
            elif op == "click":
                res = await self.click(str(raw.get("target") or ""))
                last_url = res.get("url") or last_url
                last_title = res.get("title") or last_title
                results.append({"step": idx + 1, "op": "click", "ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})})
                if not res.get("ok"):
                    break
            elif op in {"press", "press_key"}:
                res = await self.press(str(raw.get("key") or "Enter"))
                results.append({"step": idx + 1, "op": "press", "ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})})
                if not res.get("ok"):
                    break
            elif op == "scroll":
                res = await self.scroll(str(raw.get("direction") or "down"), int(raw.get("amount") or 600))
                results.append({"step": idx + 1, "op": "scroll", "ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})})
                if not res.get("ok"):
                    break
            elif op in {"wait", "wait_for"}:
                secs = max(0.1, min(float(raw.get("seconds") or raw.get("time") or 1.0), 10.0))
                await asyncio.sleep(secs)
                results.append({"step": idx + 1, "op": "wait", "ok": True, "seconds": secs})
            elif op == "snapshot":
                res = await self.snapshot(target=str(raw.get("target") or ""), depth=int(raw.get("depth") or 0), max_chars=max_chars)
                last_snapshot = str(res.get("snapshot") or "")
                last_url = res.get("url") or last_url
                last_title = res.get("title") or last_title
                results.append({"step": idx + 1, "op": "snapshot", "ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})})
                if not res.get("ok"):
                    break
            elif op == "find":
                res = await self.find(str(raw.get("text") or raw.get("query") or ""), max_results=int(raw.get("max_results") or 20), regex=bool(raw.get("regex", False)))
                last_matches = str(res.get("matches") or "")
                results.append({"step": idx + 1, "op": "find", "ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})})
                if not res.get("ok"):
                    break
            elif op == "eval":
                res = await self.eval_js(str(raw.get("js") or raw.get("func") or ""), target=str(raw.get("target") or ""), fmt=str(raw.get("format") or "default"))
                extracted = str(res.get("result") or "")[:max(500, min(int(max_chars or 8000), 30000))]
                results.append({"step": idx + 1, "op": "eval", "ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})})
                if not res.get("ok"):
                    break
            elif op in {"extract_text", "text", "inner_text"}:
                res = await self.eval_js("() => (document.body ? document.body.innerText : '')", fmt="string")
                extracted = str(res.get("result") or "")[:max(500, min(int(max_chars or 8000), 30000))]
                results.append({"step": idx + 1, "op": "extract_text", "ok": bool(res.get("ok")), "chars": len(extracted), **({"error": res.get("error")} if not res.get("ok") else {})})
                if not res.get("ok"):
                    break
            else:
                results.append({"step": idx + 1, "op": op, "ok": False, "error": f"unsupported op: {op}"})
                break
        return {
            "ok": bool(results) and all(r.get("ok") for r in results),
            "url": last_url,
            "title": last_title,
            "driver": "playwright-cli+extension" if extension_mode() else "playwright-cli",
            "steps": results,
            **({"text": extracted} if extracted else {}),
            **({"matches": last_matches} if last_matches else {}),
            **({"snapshot": last_snapshot} if last_snapshot else {}),
        }

    async def close(self) -> None:
        self._attached_channel = ""
        await self._exec(["detach" if extension_mode() else "close"], use_session=True, timeout=10.0)


_GLOBAL_CLI: PlaywrightCLI | None = None


def get_playwright_cli() -> PlaywrightCLI:
    global _GLOBAL_CLI
    if _GLOBAL_CLI is None:
        _GLOBAL_CLI = PlaywrightCLI()
    return _GLOBAL_CLI
