"""Fast external browser driver over Chrome DevTools Protocol (CDP).

Zero extra dependencies beyond Python stdlib + httpx (already a core Agentoodle dependency).
Works with Microsoft Edge, Google Chrome, Brave, or any Chromium browser exposing a CDP port
(e.g. ``msedge --remote-debugging-port=9222 --user-data-dir=%LOCALAPPDATA%\\Agentoodle\\EdgeProfile``).

Why this exists:
  * Driving an external Chromium browser through Windows UI Automation + screenshots takes seconds
    per step, steals focus, and pulls up to thousands of elements.
  * Direct CDP over loopback talks to the real visible browser tab in milliseconds, keeps user
    logins across sessions (dedicated persistent profile), extracts tiny interactive accessibility
    snapshots, and allows deterministic URL/title/readiness checks without vision LLM calls.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx

DEFAULT_CDP_PORT = 9222
DEFAULT_CDP_URL = f"http://127.0.0.1:{DEFAULT_CDP_PORT}"
INTERACTIVE_ROLES = frozenset({
    "button", "link", "textbox", "combobox", "searchbox", "menuitem", "menuitemcheckbox",
    "menuitemradio", "tab", "checkbox", "radio", "option", "switch", "heading",
})
_SIMPLE_NAV_RE = re.compile(
    r"^(?:please\s+)?(?:open|go\s+to|navigate\s+to|visit|load|launch|show)\b", re.IGNORECASE
)
_ACTION_FOLLOWUP_RE = re.compile(
    r"\b(?:click|type|write|fill|submit|search|buy|order|add\s+to\s+cart|checkout|pay|send|reply|"
    r"delete|remove|download|upload|screenshot|summarize|read|extract|compare|find|check\s+if|"
    r"log\s*in|sign\s*in|then)\b",
    re.IGNORECASE,
)


def cdp_base_url(base_url: str | None = None) -> str:
    url = (base_url or os.getenv("AGENTOODLE_CDP_URL") or DEFAULT_CDP_URL).strip().rstrip("/")
    return url


def default_profile_dir(browser: str = "msedge") -> str:
    override = (os.getenv("AGENTOODLE_BROWSER_PROFILE_DIR") or "").strip()
    if override:
        return override
    name = "EdgeProfile" if "edge" in browser.lower() else "ChromeProfile"
    if sys.platform == "win32":
        local = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return str(Path(local) / "Agentoodle" / name)
    return str(Path.home() / ".agentoodle" / name.lower())


def auto_launch_enabled() -> bool:
    return (os.getenv("AGENTOODLE_AUTO_CDP_EDGE") or "").strip().lower() in {"1", "true", "yes", "on"}


def _resolve_browser_binary(browser: str = "msedge") -> str | None:
    key = (browser or "msedge").strip().lower()
    if key in {"edge", "msedge", "microsoft edge"}:
        candidates = [
            "msedge",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
    elif key in {"chrome", "google chrome"}:
        candidates = [
            "chrome",
            "google-chrome",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    elif key in {"brave", "brave browser"}:
        local = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        candidates = [
            "brave",
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            str(Path(local) / "BraveSoftware" / "Brave-Browser" / "Application" / "brave.exe"),
        ]
    elif key in {"opera", "opera browser", "opera gx"}:
        local = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        candidates = [
            "opera",
            str(Path(local) / "Programs" / "Opera" / "opera.exe"),
            str(Path(local) / "Programs" / "Opera GX" / "opera.exe"),
            r"C:\Program Files\Opera\opera.exe",
        ]
    else:
        candidates = [browser]
    for cand in candidates:
        found = shutil.which(cand)
        if found:
            return found
        if os.path.isabs(cand) and os.path.exists(cand):
            return cand
    return None


def build_browser_launch_args(
    url: str = "about:blank",
    *,
    port: int = DEFAULT_CDP_PORT,
    profile_dir: str | None = None,
    browser: str = "msedge",
) -> list[str]:
    """Build command-line arguments for a visible, persistent, CDP-enabled external browser."""
    exe = _resolve_browser_binary(browser) or browser
    profile = profile_dir or default_profile_dir(browser)
    Path(profile).mkdir(parents=True, exist_ok=True)
    args = [
        exe,
        f"--remote-debugging-port={int(port)}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if url:
        args.append(url)
    return args


def normalize_host(url: str) -> str:
    s = str(url or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    try:
        host = (urlparse(s).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def host_matches(url: str, hosts: list[str]) -> bool:
    actual = normalize_host(url)
    if not actual:
        return False
    for h in hosts:
        want = normalize_host(h)
        if want and (actual == want or actual.endswith("." + want)):
            return True
    return False


def is_simple_navigation_goal(goal: str) -> bool:
    """True only for pure open/navigate/visit requests with no follow-up action words."""
    text = (goal or "").strip()
    if not text:
        return False
    return bool(_SIMPLE_NAV_RE.match(text)) and not bool(_ACTION_FOLLOWUP_RE.search(text))


# ------------------------------------------------------------------ HTTP discovery


def is_cdp_alive(base_url: str | None = None, timeout: float = 0.15) -> bool:
    """Fast synchronous probe checking whether a CDP endpoint is listening."""
    try:
        r = httpx.get(f"{cdp_base_url(base_url)}/json/version", timeout=timeout)
        return r.status_code == 200 and "webSocketDebuggerUrl" in r.text
    except Exception:
        return False


async def cdp_version(base_url: str | None = None, timeout: float = 0.2) -> dict[str, Any] | None:
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(f"{cdp_base_url(base_url)}/json/version")
            if r.status_code == 200:
                data = r.json()
                return data if isinstance(data, dict) else None
    except Exception:
        return None
    return None


async def list_targets(base_url: str | None = None, timeout: float = 0.4) -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(f"{cdp_base_url(base_url)}/json/list")
            if r.status_code == 200:
                items = r.json()
                if isinstance(items, list):
                    return [t for t in items if isinstance(t, dict) and t.get("type") == "page"]
    except Exception:
        return []
    return []


async def ensure_browser_with_cdp(
    url: str = "",
    *,
    browser: str = "msedge",
    port: int | None = None,
    profile_dir: str | None = None,
    wait_seconds: float = 6.0,
) -> dict[str, Any] | None:
    """Return CDP /json/version if alive, else launch persistent external Edge/Chrome and wait."""
    base = cdp_base_url(f"http://127.0.0.1:{port}" if port else None)
    ver = await cdp_version(base, timeout=0.15)
    if ver:
        return ver
    parsed_port = urlparse(base).port or DEFAULT_CDP_PORT
    cmd = build_browser_launch_args(
        url or "about:blank",
        port=parsed_port,
        profile_dir=profile_dir,
        browser=browser,
    )
    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) if sys.platform == "win32" else 0
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            start_new_session=(sys.platform != "win32"),
        )
    except OSError:
        return None
    deadline = time.monotonic() + max(0.5, wait_seconds)
    while time.monotonic() < deadline:
        ver = await cdp_version(base, timeout=0.2)
        if ver:
            return ver
        await asyncio.sleep(0.1)
    return None


# ------------------------------------------------------------------ minimal RFC 6455 client


class _CdpSocket:
    """Tiny async RFC 6455 WebSocket client for loopback CDP JSON-RPC (zero extra packages)."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._reader = reader
        self._writer = writer
        self._next_id = 0

    @classmethod
    async def connect(cls, ws_url: str, timeout: float = 3.0) -> _CdpSocket:
        parsed = urlparse(ws_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=timeout)
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        writer.write(req.encode("ascii"))
        await writer.drain()
        header = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout)
        first_line = header.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        if " 101 " not in first_line:
            writer.close()
            raise ConnectionError(f"CDP WebSocket handshake failed: {first_line}")
        # Verify Sec-WebSocket-Accept per RFC 6455
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected.lower() not in header.decode("latin-1", errors="replace").lower():
            writer.close()
            raise ConnectionError("CDP WebSocket handshake returned invalid Sec-WebSocket-Accept")
        return cls(reader, writer)

    async def __aenter__(self) -> _CdpSocket:
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        mask = secrets.token_bytes(4)
        length = len(payload)
        head = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            head.append(0x80 | length)
        elif length < 65536:
            head.append(0x80 | 126)
            head.extend(struct.pack("!H", length))
        else:
            head.append(0x80 | 127)
            head.extend(struct.pack("!Q", length))
        head.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self._writer.write(bytes(head) + masked)
        await self._writer.drain()

    async def _recv_frame(self) -> tuple[int, bytes]:
        hdr = await self._reader.readexactly(2)
        opcode = hdr[0] & 0x0F
        masked = bool(hdr[1] & 0x80)
        length = hdr[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", await self._reader.readexactly(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", await self._reader.readexactly(8))[0]
        mask = await self._reader.readexactly(4) if masked else b""
        data = await self._reader.readexactly(length) if length else b""
        if masked:
            data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
        return opcode, data

    async def recv_text(self) -> str:
        chunks: list[bytes] = []
        while True:
            opcode, data = await self._recv_frame()
            if opcode == 0x8:  # close
                raise ConnectionError("CDP WebSocket closed")
            if opcode == 0x9:  # ping
                await self._send_frame(0xA, data)
                continue
            if opcode == 0xA:  # pong
                continue
            chunks.append(data)
            if opcode == 0x1 or opcode == 0x0:
                text = b"".join(chunks)
                try:
                    return text.decode("utf-8")
                except UnicodeDecodeError:
                    continue

    async def send_cmd(
        self, method: str, params: dict[str, Any] | None = None, *, timeout: float = 5.0
    ) -> dict[str, Any]:
        self._next_id += 1
        cid = self._next_id
        msg = json.dumps({"id": cid, "method": method, **({"params": params} if params else {})})
        await self._send_frame(0x1, msg.encode("utf-8"))
        deadline = time.monotonic() + timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"CDP command {method} timed out after {timeout}s")
            raw = await asyncio.wait_for(self.recv_text(), timeout=rem)
            parsed = json.loads(raw)
            if parsed.get("id") == cid:
                if "error" in parsed:
                    raise RuntimeError(f"CDP {method} error: {parsed['error']}")
                res = parsed.get("result")
                return res if isinstance(res, dict) else {}

    async def close(self) -> None:
        try:
            await self._send_frame(0x8, b"")
        except Exception:
            pass
        try:
            self._writer.close()
            await self._writer.wait_closed()
        except Exception:
            pass


# ------------------------------------------------------------------ high-level actions


async def open_or_focus_url(
    url: str,
    *,
    base_url: str | None = None,
    reuse_host: bool = True,
    timeout: float = 3.0,
) -> dict[str, Any]:
    """Open URL in the external CDP browser, reusing a matching-host tab when possible."""
    base = cdp_base_url(base_url)
    target_url = str(url or "").strip()
    if not target_url:
        return {"ok": False, "error": "empty_url"}
    if "://" not in target_url:
        target_url = "https://" + target_url
    want_host = normalize_host(target_url)
    targets = await list_targets(base, timeout=min(0.6, timeout))

    async with httpx.AsyncClient(timeout=timeout) as client:
        if reuse_host and want_host:
            exact = next((t for t in targets if str(t.get("url") or "").rstrip("/") == target_url.rstrip("/")), None)
            same = exact or next((t for t in targets if host_matches(str(t.get("url") or ""), [want_host])), None)
            if same and same.get("id"):
                tid = str(same["id"])
                try:
                    await client.get(f"{base}/json/activate/{tid}")
                except Exception:
                    pass
                ws_url = str(same.get("webSocketDebuggerUrl") or "")
                if not exact and ws_url:
                    try:
                        async with await _CdpSocket.connect(ws_url, timeout=timeout) as ws:
                            await ws.send_cmd("Page.navigate", {"url": target_url}, timeout=timeout)
                    except Exception:
                        pass
                return {
                    "ok": True,
                    "reused": True,
                    "target_id": tid,
                    "url": target_url,
                    "title": str(same.get("title") or ""),
                    "ws_url": ws_url,
                }

        encoded = quote(target_url, safe="")
        try:
            r = await client.put(f"{base}/json/new?{encoded}")
            if r.status_code >= 400:
                r = await client.get(f"{base}/json/new?{encoded}")
            r.raise_for_status()
            data = r.json()
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        tid = str(data.get("id") or "")
        if tid:
            try:
                await client.get(f"{base}/json/activate/{tid}")
            except Exception:
                pass
        return {
            "ok": True,
            "reused": False,
            "target_id": tid,
            "url": str(data.get("url") or target_url),
            "title": str(data.get("title") or ""),
            "ws_url": str(data.get("webSocketDebuggerUrl") or ""),
        }


async def page_info(ws_url: str, *, timeout: float = 1.5) -> dict[str, Any]:
    """Return live {url, title, ready} from the page in a single CDP Runtime.evaluate call."""
    async with await _CdpSocket.connect(ws_url, timeout=timeout) as ws:
        res = await ws.send_cmd(
            "Runtime.evaluate",
            {
                "expression": "({url: location.href, title: document.title, ready: document.readyState})",
                "returnByValue": True,
            },
            timeout=timeout,
        )
    val = ((res.get("result") or {}).get("value")) or {}
    return {
        "ok": True,
        "url": str(val.get("url") or ""),
        "title": str(val.get("title") or ""),
        "ready": str(val.get("ready") or ""),
    }


def format_ax_snapshot(
    ax_nodes: list[dict[str, Any]],
    *,
    url: str = "",
    title: str = "",
    max_nodes: int = 120,
) -> tuple[str, dict[str, int]]:
    """Compact raw CDP Accessibility.getFullAXTree nodes into short interactive refs."""
    lines: list[str] = []
    if url:
        lines.append(f"URL: {url}")
    if title:
        lines.append(f"Title: {title}")
    refs: dict[str, int] = {}
    count = 0
    for node in ax_nodes:
        if node.get("ignored"):
            continue
        role = str(((node.get("role") or {}).get("value")) or "").lower()
        if role not in INTERACTIVE_ROLES:
            continue
        name = str(((node.get("name") or {}).get("value")) or "").strip()
        if not name and role not in {"textbox", "searchbox", "combobox"}:
            continue
        if len(name) > 120:
            name = name[:117] + "..."
        count += 1
        ref = f"e{count}"
        backend_id = node.get("backendDOMNodeId")
        if isinstance(backend_id, int):
            refs[ref] = backend_id
        lines.append(f'[{ref}] {role} "{name}"' if name else f"[{ref}] {role}")
        if count >= max_nodes:
            break
    return "\n".join(lines), refs


async def snapshot_aom(ws_url: str, *, max_nodes: int = 120, timeout: float = 3.0) -> dict[str, Any]:
    """Fetch a compact interactive accessibility snapshot + ref->backendDOMNodeId map over CDP."""
    async with await _CdpSocket.connect(ws_url, timeout=timeout) as ws:
        meta_res = await ws.send_cmd(
            "Runtime.evaluate",
            {"expression": "({url: location.href, title: document.title})", "returnByValue": True},
            timeout=timeout,
        )
        ax_res = await ws.send_cmd("Accessibility.getFullAXTree", timeout=timeout)
    meta = ((meta_res.get("result") or {}).get("value")) or {}
    nodes = ax_res.get("nodes") or []
    text, refs = format_ax_snapshot(
        nodes,
        url=str(meta.get("url") or ""),
        title=str(meta.get("title") or ""),
        max_nodes=max_nodes,
    )
    return {
        "ok": True,
        "url": str(meta.get("url") or ""),
        "title": str(meta.get("title") or ""),
        "snapshot": text,
        "refs": refs,
    }


async def click_backend_node(ws_url: str, backend_node_id: int, *, timeout: float = 3.0) -> dict[str, Any]:
    """Click a DOM node directly via CDP without moving the OS cursor or stealing focus."""
    async with await _CdpSocket.connect(ws_url, timeout=timeout) as ws:
        resolved = await ws.send_cmd("DOM.resolveNode", {"backendNodeId": int(backend_node_id)}, timeout=timeout)
        object_id = str(((resolved.get("object") or {}).get("objectId")) or "")
        if not object_id:
            return {"ok": False, "error": "node_not_found"}
        await ws.send_cmd(
            "Runtime.callFunctionOn",
            {
                "objectId": object_id,
                "functionDeclaration": "function(){ this.scrollIntoView({block:'center'}); this.click(); return true; }",
                "returnByValue": True,
            },
            timeout=timeout,
        )
    return {"ok": True, "backend_node_id": int(backend_node_id)}


async def click_text(ws_url: str, label: str, *, timeout: float = 3.0) -> dict[str, Any]:
    """Click the first visible interactive element matching ``label`` (exact then substring)."""
    js = """(function(target){
      const q = String(target || '').trim().toLowerCase();
      if (!q) return {ok:false, error:'empty_label'};
      const sel = 'a,button,[role="button"],[role="link"],[role="menuitem"],[role="tab"],input[type="submit"],input[type="button"]';
      const nodes = Array.from(document.querySelectorAll(sel));
      const vis = n => {
        const r = n.getBoundingClientRect();
        if (!r || r.width === 0 || r.height === 0) return false;
        const st = getComputedStyle(n);
        return st.visibility !== 'hidden' && st.display !== 'none';
      };
      const textOf = n => (n.innerText || n.textContent || n.getAttribute('aria-label') || n.value || '').trim();
      let pick = nodes.find(n => vis(n) && textOf(n).toLowerCase() === q);
      if (!pick) pick = nodes.find(n => vis(n) && textOf(n).toLowerCase().includes(q));
      if (!pick) return {ok:false, error:'element_not_found'};
      pick.scrollIntoView({block:'center'});
      pick.click();
      return {ok:true, matched: textOf(pick).slice(0, 120), tag: pick.tagName.toLowerCase()};
    })(""" + json.dumps(label) + ")"
    async with await _CdpSocket.connect(ws_url, timeout=timeout) as ws:
        res = await ws.send_cmd("Runtime.evaluate", {"expression": js, "returnByValue": True}, timeout=timeout)
    val = ((res.get("result") or {}).get("value")) or {}
    return val if isinstance(val, dict) else {"ok": False, "error": "unexpected_result"}


async def type_into(ws_url: str, query: str, text: str, *, submit: bool = False, timeout: float = 3.0) -> dict[str, Any]:
    """Fill a matching input/textarea/contenteditable and fire input/change events (React-safe)."""
    js = """(function(query, text, submit){
      const q = String(query || '').trim().toLowerCase();
      const sel = 'input:not([type="hidden"]):not([type="submit"]):not([type="button"]),textarea,[contenteditable="true"]';
      const nodes = Array.from(document.querySelectorAll(sel));
      const labelOf = n => [n.getAttribute('aria-label'), n.getAttribute('placeholder'), n.name, n.id].filter(Boolean).join(' ').toLowerCase();
      const pick = q ? nodes.find(n => labelOf(n).includes(q)) : nodes[0];
      if (!pick) return {ok:false, error:'input_not_found'};
      pick.focus();
      if (pick.isContentEditable) {
        pick.textContent = text;
      } else {
        const proto = pick.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
        if (setter) setter.call(pick, text); else pick.value = text;
      }
      pick.dispatchEvent(new Event('input', {bubbles:true}));
      pick.dispatchEvent(new Event('change', {bubbles:true}));
      if (submit) {
        pick.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter', code:'Enter', keyCode:13, bubbles:true}));
        pick.dispatchEvent(new KeyboardEvent('keyup', {key:'Enter', code:'Enter', keyCode:13, bubbles:true}));
        if (pick.form) try { pick.form.requestSubmit ? pick.form.requestSubmit() : pick.form.submit(); } catch(e){}
      }
      return {ok:true, tag: pick.tagName.toLowerCase()};
    })(""" + f"{json.dumps(query)}, {json.dumps(text)}, {json.dumps(bool(submit))})"
    async with await _CdpSocket.connect(ws_url, timeout=timeout) as ws:
        res = await ws.send_cmd("Runtime.evaluate", {"expression": js, "returnByValue": True}, timeout=timeout)
    val = ((res.get("result") or {}).get("value")) or {}
    return val if isinstance(val, dict) else {"ok": False, "error": "unexpected_result"}


async def verify_hosts_live(
    hosts: list[str],
    *,
    base_url: str | None = None,
    target_ws: str = "",
) -> dict[str, Any] | None:
    """Fast deterministic verification that a live external browser tab matches ``hosts``."""
    clean = [h for h in (normalize_host(x) for x in hosts) if h]
    if not clean:
        return None
    if target_ws:
        try:
            info = await page_info(target_ws, timeout=0.8)
            if host_matches(info["url"], clean) and info.get("ready") != "loading":
                return info
        except Exception:
            pass
    for t in await list_targets(base_url, timeout=0.4):
        u = str(t.get("url") or "")
        if host_matches(u, clean):
            return {"ok": True, "url": u, "title": str(t.get("title") or ""), "target_id": str(t.get("id") or "")}
    return None
