"""Unified Browser Controller managed internally by Agentoodle.

Architecture:
    AI Agent
       |
    BrowserController (this module — lazy warm lifecycle, zero external scripts)
       |
    Playwright (persistent context so logins stay saved)
       |
    +-------------------+-------------------+-------------------+
    | Chromium          | Firefox           | WebKit            |
    | (Edge / Chrome /  | (Playwright       | (Playwright       |
    |  bundled Chromium)|  Firefox / BiDi)  |  WebKit engine*)  |
    | -> CDP session    | -> PW ARIA/DOM    | -> PW ARIA/DOM    |
    +-------------------+-------------------+-------------------+

*Note: Playwright's WebKit engine is not the same as automating the installed Safari browser.

If Playwright is not installed in the current Python environment, Chromium/Edge tasks
transparently fall back to ``agentoodle.web.cdp_browser`` (stdlib RFC 6455 CDP client).
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any

from agentoodle.web import cdp_browser

logger = logging.getLogger(__name__)

VALID_ENGINES = ("chromium", "firefox", "webkit")


def configured_engine() -> str:
    raw = (os.getenv("AGENTOODLE_BROWSER_ENGINE") or "chromium").strip().lower()
    if raw in {"edge", "msedge", "chrome", "chromium", "brave"}:
        return "chromium"
    if raw == "firefox":
        return "firefox"
    if raw in {"webkit", "safari"}:
        return "webkit"
    return "chromium"


def configured_channel(engine: str | None = None) -> str | None:
    eng = engine or configured_engine()
    if eng != "chromium":
        return None
    env_ch = os.getenv("AGENTOODLE_BROWSER_CHANNEL")
    if env_ch is not None:
        ch = env_ch.strip().lower()
        if ch in {"", "none", "chromium", "bundled"}:
            return None
        if ch in {"edge", "msedge", "microsoft edge"}:
            return "msedge"
        if ch in {"chrome", "google chrome"}:
            return "chrome"
        return ch
    raw_engine = (os.getenv("AGENTOODLE_BROWSER_ENGINE") or "").strip().lower()
    if raw_engine in {"edge", "msedge"}:
        return "msedge"
    if raw_engine == "chrome":
        return "chrome"
    # Default on Windows: honor the user's real OS default browser from the registry
    # (MSEdgeHTM -> msedge, ChromeHTML -> chrome, BraveHTML -> brave, OperaStable -> opera),
    # falling back to installed Edge, then bundled Chromium.
    if sys.platform == "win32":
        detected = _windows_default_browser_channel()
        if detected:
            return detected
        if cdp_browser._resolve_browser_binary("msedge"):
            return "msedge"
    return None


def _windows_default_browser_channel() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice",
        ) as key:
            prog_id = str(winreg.QueryValueEx(key, "ProgId")[0] or "").lower()
        if "msedge" in prog_id:
            return "msedge"
        if "brave" in prog_id:
            return "brave"
        if "opera" in prog_id:
            return "opera"
        if "chrome" in prog_id:
            return "chrome"
    except Exception:
        pass
    return None


def browser_headless() -> bool:
    return (os.getenv("AGENTOODLE_BROWSER_HEADLESS") or "").strip().lower() in {"1", "true", "yes", "on"}


def controller_enabled() -> bool:
    raw = os.getenv("AGENTOODLE_USE_BROWSER_CONTROLLER")
    if raw is not None:
        return raw.strip().lower() not in {"0", "false", "no", "off"}
    return "PYTEST_CURRENT_TEST" not in os.environ


def auto_install_enabled() -> bool:
    raw = os.getenv("AGENTOODLE_AUTO_INSTALL_BROWSERS")
    if raw is not None:
        return raw.strip().lower() not in {"0", "false", "no", "off"}
    return "PYTEST_CURRENT_TEST" not in os.environ


async def ensure_engine_installed(engine: str, *, timeout: float = 300.0) -> bool:
    """Automatically install a missing Playwright browser engine (chromium/firefox/webkit) with no user script."""
    eng = (engine or "").strip().lower()
    if eng not in VALID_ENGINES:
        return False
    logger.info("Auto-installing Playwright browser engine: %s", eng)
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "playwright",
            "install",
            eng,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode == 0
    except Exception as exc:
        logger.warning("Auto-install for Playwright engine %s failed: %s", eng, exc)
        return False


def profile_dir_for(engine: str, channel: str | None = None) -> str:
    override = (os.getenv("AGENTOODLE_BROWSER_PROFILE_DIR") or "").strip()
    if override:
        return override
    folder = f"{engine}-{channel}" if channel else engine
    if sys.platform == "win32":
        local = os.getenv("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return str(Path(local) / "Agentoodle" / "BrowserProfiles" / folder)
    return str(Path.home() / ".agentoodle" / "browser-profiles" / folder)


def playwright_available() -> bool:
    try:
        import playwright.async_api  # noqa: F401
        return True
    except ImportError:
        return False


def _resolve_engine_and_channel(browser_hint: str = "") -> tuple[str, str | None]:
    hint = (browser_hint or "").strip().lower()
    if hint in {"firefox", "mozilla firefox"}:
        return "firefox", None
    if hint in {"webkit", "safari"}:
        return "webkit", None
    if hint in {"edge", "msedge", "microsoft edge"}:
        return "chromium", "msedge"
    if hint in {"chrome", "google chrome"}:
        return "chromium", "chrome"
    if hint in {"brave", "brave browser"}:
        return "chromium", "brave"
    if hint in {"opera", "opera browser", "opera gx"}:
        return "chromium", "opera"
    eng = configured_engine()
    return eng, configured_channel(eng)


def _driver_name_for(engine: str, *, using_cdp: bool = False) -> str:
    if engine == "chromium":
        return "cdp" if using_cdp else "playwright+cdp"
    if engine == "firefox":
        return "playwright+bidi"
    return "playwright+webkit"


def _parse_aria_snapshot_refs(aria_text: str, *, url: str = "", title: str = "", max_nodes: int = 120) -> str:
    """Turn Playwright's aria_snapshot() YAML into compact [eN] interactive lines."""
    lines: list[str] = []
    if url:
        lines.append(f"URL: {url}")
    if title:
        lines.append(f"Title: {title}")
    pattern = re.compile(
        r"^\s*-\s+(button|link|textbox|combobox|searchbox|menuitem|tab|checkbox|radio|option|switch|heading)\b(?:\s+\"([^\"]*)\")?",
        re.IGNORECASE,
    )
    count = 0
    for line in (aria_text or "").splitlines():
        m = pattern.match(line)
        if not m:
            continue
        role = m.group(1).lower()
        name = (m.group(2) or "").strip()
        if not name and role not in {"textbox", "searchbox", "combobox"}:
            continue
        count += 1
        lines.append(f'[e{count}] {role} "{name}"' if name else f"[e{count}] {role}")
        if count >= max_nodes:
            break
    return "\n".join(lines)


_BLOCK_TITLE_RE = re.compile(
    r"\b(?:just\s+a\s+moment|attention\s+required|access\s+denied|sorry,\s*you\s+have\s+been\s+blocked|"
    r"verify\s+you\s+are\s+human|are\s+you\s+a\s+robot|captcha|security\s+check)\b",
    re.IGNORECASE,
)


def detect_block(status: int | None, title: str = "") -> str:
    """Return a concise block reason if the page returned a bot/rate-limit/challenge response."""
    if status in {403, 429, 503}:
        return f"HTTP {status}"
    m = _BLOCK_TITLE_RE.search(title or "")
    if m:
        return f"challenge/block page ({m.group(0)})"
    return ""


_DOM_INTERACTIVE_JS = """(maxNodes) => {
  const prev = document.querySelectorAll('[data-ag-ref]');
  for (const p of prev) p.removeAttribute('data-ag-ref');
  const modalEls = Array.from(document.querySelectorAll('[role="dialog"],[aria-modal="true"],[class*="Overlay"],[class*="Modal"]'));
  const hasOverlay = modalEls.some(m => {
    const r = m.getBoundingClientRect();
    const st = getComputedStyle(m);
    return r.width > 120 && r.height > 80 && st.visibility !== 'hidden' && st.display !== 'none' && st.opacity !== '0';
  });
  const sel = 'a,button,input:not([type="hidden"]),select,textarea,[role="button"],[role="link"],[role="tab"],[role="menuitem"],div,span';
  const els = document.querySelectorAll(sel);
  const found = [];
  const seen = new Set();
  for (const el of els) {
    if (found.length >= maxNodes * 2) break;
    const r = el.getBoundingClientRect();
    if (!r || r.width < 12 || r.height < 12 || r.bottom < 0 || r.top > Math.max(window.innerHeight * 2.5, 1600)) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0' || st.pointerEvents === 'none') continue;
    const tag = el.tagName.toLowerCase();
    const isNative = ['a','button','input','select','textarea'].includes(tag) || el.hasAttribute('role');
    if (!isNative && st.cursor !== 'pointer') continue;
    if (!isNative && el.children.length > 3) continue;
    const raw = el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.innerText || el.textContent || el.value || '';
    const label = String(raw).replace(/\\s+/g, ' ').trim();
    if (!label && !['input','textarea','select'].includes(tag)) continue;
    if (label.length > 100) continue;
    const role = (el.getAttribute('role') || (tag === 'a' ? 'link' : tag)).toLowerCase();
    const key = role + '|' + label.toLowerCase();
    if (label && seen.has(key)) continue;
    if (label) seen.add(key);
    found.push({el, role, label, top: Math.round(r.top), left: Math.round(r.left)});
  }
  found.sort((a, b) => (a.top - b.top) || (a.left - b.left));
  const picked = found.slice(0, maxNodes);
  return {
    overlay: hasOverlay,
    items: picked.map((it, i) => {
      const ref = 'e' + (i + 1);
      it.el.setAttribute('data-ag-ref', ref);
      return {ref, role: it.role, label: it.label};
    }),
  };
}"""


def _format_dom_items(items: list[dict[str, Any]], *, url: str = "", title: str = "", overlay: bool = False) -> str:
    lines: list[str] = []
    if url:
        lines.append(f"URL: {url}")
    if title:
        lines.append(f"Title: {title}")
    if overlay:
        lines.append("NOTE: A modal/overlay is open on top of the page (handle or dismiss it before clicking background header controls).")
    for it in items:
        ref = str(it.get("ref") or "")
        role = str(it.get("role") or "el")
        label = str(it.get("label") or "").strip()
        lines.append(f'[{ref}] {role} "{label}"' if label else f"[{ref}] {role}")
    return "\n".join(lines)


class BrowserController:
    """Warm, Agentoodle-managed browser controller: Playwright + CDP (Chromium), BiDi (Firefox), WebKit."""

    def __init__(
        self,
        *,
        engine: str | None = None,
        channel: str | None = None,
        headless: bool | None = None,
        cdp_url: str | None = None,
    ) -> None:
        self.engine = engine or configured_engine()
        self.channel = channel if channel is not None else configured_channel(self.engine)
        self.headless = browser_headless() if headless is None else bool(headless)
        self.cdp_url = (
            cdp_base
            if (cdp_base := (cdp_url or os.getenv("AGENTOODLE_CDP_URL") or "").strip())
            else cdp_browser.cdp_base_url()
        )

        self._lock = asyncio.Lock()
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._cdp_session: Any = None
        self._mode: str = ""  # "playwright+cdp" | "playwright+bidi" | "playwright+webkit" | "cdp_fallback"
        self._cdp_target: dict[str, Any] | None = None
        self._refs: dict[str, int] = {}
        self._ref_labels: dict[str, tuple[str, str]] = {}
        self._auto_install_tried: set[str] = set()
        self._blocked_hosts: dict[str, float] = {}  # host -> monotonic timestamp until which retries are refused

    @property
    def is_running(self) -> bool:
        if self._mode == "cdp_fallback":
            return self._cdp_target is not None
        return self._context is not None and self._page is not None

    def set_preferred_browser(self, browser_hint: str) -> None:
        """Remember the user's last explicitly requested browser (only while not yet running)."""
        if not self.is_running and browser_hint:
            eng, ch = _resolve_engine_and_channel(browser_hint)
            self.engine, self.channel = eng, ch

    def backend_info(self) -> dict[str, Any]:
        return {
            "engine": self.engine,
            "channel": self.channel,
            "driver": self._mode or _driver_name_for(self.engine),
            "headless": self.headless,
            "running": self.is_running,
            "playwright_installed": playwright_available(),
        }

    def _active_page(self) -> Any:
        if self._page is not None and not self._page.is_closed():
            return self._page
        if self._context is not None:
            pages = [p for p in self._context.pages if not p.is_closed()]
            self._page = pages[-1] if pages else None
        return self._page

    async def _attach_cdp_session(self, page: Any) -> Any:
        if self.engine != "chromium" or self._context is None:
            return None
        try:
            self._cdp_session = await self._context.new_cdp_session(page)
            return self._cdp_session
        except Exception:
            self._cdp_session = None
            return None

    async def ensure_started(self, *, browser_hint: str = "") -> dict[str, Any]:
        """Start or reuse the warm browser managed internally by Agentoodle (no manual scripts)."""
        async with self._lock:
            if self._page is not None and self._mode.startswith("playwright"):
                try:
                    if not self._page.is_closed():
                        return {"ok": True, **self.backend_info()}
                except Exception:
                    pass
                self._page = self._active_page()
                if self._page is not None:
                    return {"ok": True, **self.backend_info()}

            if browser_hint:
                eng, ch = _resolve_engine_and_channel(browser_hint)
                self.engine, self.channel = eng, ch

            # 1. Preferred path: Playwright managed internally with persistent user profile.
            if playwright_available():
                from playwright.async_api import async_playwright

                if self._pw is None:
                    self._pw = await async_playwright().start()

                # If Chromium and a CDP endpoint is already listening, attach directly over CDP.
                if self.engine == "chromium" and self.cdp_url and await cdp_browser.cdp_version(self.cdp_url, timeout=0.15):
                    self._browser = await self._pw.chromium.connect_over_cdp(self.cdp_url)
                    self._context = self._browser.contexts[0] if self._browser.contexts else await self._browser.new_context()
                    pages = [p for p in self._context.pages if not p.is_closed()]
                    self._page = pages[0] if pages else await self._context.new_page()
                    self._mode = "playwright+cdp"
                    await self._attach_cdp_session(self._page)
                    return {"ok": True, **self.backend_info()}

                launcher = getattr(self._pw, self.engine, None) or self._pw.chromium
                user_dir = profile_dir_for(self.engine, self.channel)
                Path(user_dir).mkdir(parents=True, exist_ok=True)
                launch_kwargs: dict[str, Any] = {"headless": self.headless}
                if self.engine == "chromium":
                    launch_kwargs["args"] = ["--no-first-run", "--no-default-browser-check"]
                    if self.channel in {"brave", "opera"}:
                        exe = cdp_browser._resolve_browser_binary(self.channel)
                        if exe:
                            launch_kwargs["executable_path"] = exe
                        else:
                            logger.info("Executable for %s not found; falling back to bundled Chromium", self.channel)
                            self.channel = None
                    elif self.channel:
                        launch_kwargs["channel"] = self.channel

                try:
                    self._context = await launcher.launch_persistent_context(user_dir, **launch_kwargs)
                except Exception as exc:
                    msg = str(exc).lower()
                    # Only fall back to bundled Chromium when the requested browser/channel executable
                    # is genuinely missing — never on a profile lock, downgrade_utils error, or exitCode!=0.
                    is_profile_error = any(
                        tok in msg for tok in ("downgrade_utils", "shaderCache", "user data directory", "already in use", "exitcode=33", "access is denied")
                    ) or "downgrade" in msg or "access is denied" in msg
                    missing_browser = (not is_profile_error) and any(
                        tok in msg for tok in ("executable doesn't exist", "distribution 'msedge' is not found", "distribution 'chrome' is not found", "is not installed")
                    )
                    removed_ch = launch_kwargs.pop("channel", None) if missing_browser else None
                    removed_exe = launch_kwargs.pop("executable_path", None) if missing_browser else None
                    if self.engine == "chromium" and (removed_ch or removed_exe):
                        logger.info("Browser %s not installed (%s); falling back to bundled Chromium", self.channel, exc)
                        self.channel = None
                        try:
                            self._context = await launcher.launch_persistent_context(user_dir, **launch_kwargs)
                        except Exception as exc2:
                            if (
                                ("executable doesn't exist" in str(exc2).lower() or "playwright install" in str(exc2).lower())
                                and auto_install_enabled()
                                and self.engine not in self._auto_install_tried
                            ):
                                self._auto_install_tried.add(self.engine)
                                if await ensure_engine_installed(self.engine):
                                    self._context = await launcher.launch_persistent_context(user_dir, **launch_kwargs)
                                else:
                                    raise
                            else:
                                raise
                    elif (
                        ("executable doesn't exist" in msg or "playwright install" in msg)
                        and auto_install_enabled()
                        and self.engine not in self._auto_install_tried
                    ):
                        self._auto_install_tried.add(self.engine)
                        if await ensure_engine_installed(self.engine):
                            self._context = await launcher.launch_persistent_context(user_dir, **launch_kwargs)
                        else:
                            raise
                    else:
                        raise

                pages = [p for p in self._context.pages if not p.is_closed()]
                self._page = pages[0] if pages else await self._context.new_page()
                self._mode = _driver_name_for(self.engine)
                await self._attach_cdp_session(self._page)
                return {"ok": True, **self.backend_info()}

            # 2. Fallback when Playwright is not installed in this venv: stdlib CDP for Chromium/Edge.
            if self.engine == "chromium":
                ver = await cdp_browser.cdp_version(self.cdp_url, timeout=0.15)
                if not ver:
                    ver = await cdp_browser.ensure_browser_with_cdp(browser=self.channel or "msedge")
                if ver:
                    self._mode = "cdp_fallback"
                    return {"ok": True, **self.backend_info()}

            return {"ok": False, "error": f"No browser backend available for engine={self.engine!r}"}

    async def open_url(self, url: str, *, browser_hint: str = "", reuse_host: bool = True) -> dict[str, Any]:
        """Open or navigate to URL in the managed warm browser (never retry-loops blocked hosts)."""
        import time

        target = str(url or "").strip()
        if not target:
            return {"ok": False, "error": "empty_url"}
        if "://" not in target:
            target = "https://" + target
        want_host = cdp_browser.normalize_host(target)

        # Hard anti-retry-loop guard: refuse hammering a host that just returned 403/429/CAPTCHA.
        blocked_until = self._blocked_hosts.get(want_host, 0.0)
        if want_host and blocked_until > time.monotonic():
            wait_s = max(1, int(blocked_until - time.monotonic()))
            return {
                "ok": False,
                "blocked": True,
                "url": target,
                "error": (
                    f"{want_host} recently blocked automation or required human verification "
                    f"(cooldown {wait_s}s). Do not retry-loop or switch browsers; ask the user to complete it directly."
                ),
            }

        started = await self.ensure_started(browser_hint=browser_hint)
        if not started.get("ok"):
            return started

        if self._mode == "cdp_fallback":
            opened = await cdp_browser.open_or_focus_url(target, base_url=self.cdp_url, reuse_host=reuse_host)
            if opened.get("ok"):
                self._cdp_target = opened
            return {**opened, "driver": self._mode, "engine": self.engine, "channel": self.channel}

        page = None
        reused = False
        if reuse_host and want_host and self._context is not None:
            for p in self._context.pages:
                if not p.is_closed() and cdp_browser.host_matches(p.url or "", [want_host]):
                    page = p
                    reused = True
                    break
        if page is None:
            page = self._active_page() or await self._context.new_page()

        self._page = page
        if self.engine == "chromium":
            await self._attach_cdp_session(page)

        status: int | None = None
        if not reused or (page.url or "").rstrip("/") != target.rstrip("/"):
            resp = await page.goto(target, wait_until="domcontentloaded", timeout=30000)
            status = getattr(resp, "status", None) if resp is not None else None
        try:
            await page.bring_to_front()
        except Exception:
            pass
        title = ""
        try:
            title = await page.title()
        except Exception:
            pass
        reason = detect_block(status, title)
        if reason:
            if want_host:
                self._blocked_hosts[want_host] = time.monotonic() + 120.0
            return {
                "ok": False,
                "blocked": True,
                "status": status,
                "url": page.url or target,
                "title": title,
                "driver": self._mode,
                "engine": self.engine,
                "channel": self.channel,
                "error": (
                    f"{want_host or target} returned {reason}. Stop automating this page immediately — "
                    "ask the user to complete login/verification in the visible browser window."
                ),
            }
        if want_host:
            self._blocked_hosts.pop(want_host, None)
        return {
            "ok": True,
            "reused": reused,
            "status": status,
            "url": page.url or target,
            "title": title,
            "driver": self._mode,
            "engine": self.engine,
            "channel": self.channel,
        }

    async def page_info(self) -> dict[str, Any]:
        if self._mode == "cdp_fallback":
            ws_url = str((self._cdp_target or {}).get("ws_url") or "")
            if not ws_url:
                return {"ok": False, "error": "no_active_target"}
            info = await cdp_browser.page_info(ws_url)
            return {**info, "driver": self._mode, "engine": self.engine, "channel": self.channel}
        page = self._active_page()
        if page is None:
            return {"ok": False, "error": "no_active_page"}
        try:
            data = await page.evaluate("() => ({url: location.href, title: document.title, ready: document.readyState})")
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        return {
            "ok": True,
            "url": str((data or {}).get("url") or page.url or ""),
            "title": str((data or {}).get("title") or ""),
            "ready": str((data or {}).get("ready") or ""),
            "driver": self._mode,
            "engine": self.engine,
            "channel": self.channel,
        }

    async def snapshot(self, *, max_nodes: int = 120) -> dict[str, Any]:
        """Return a tiny interactive accessibility snapshot (CDP AXTree on Chromium, ARIA on Firefox/WebKit)."""
        if self._mode == "cdp_fallback":
            ws_url = str((self._cdp_target or {}).get("ws_url") or "")
            if not ws_url:
                return {"ok": False, "error": "no_active_target"}
            snap = await cdp_browser.snapshot_aom(ws_url, max_nodes=max_nodes)
            self._refs = dict(snap.get("refs") or {})
            return {**snap, "driver": self._mode}

        page = self._active_page()
        if page is None:
            return {"ok": False, "error": "no_active_page"}

        # Primary fast snapshot: visible semantic controls + clickable cursor:pointer div/span
        # controls (React sites like Blinkit render header "Account"/"Login" as clickable <div>s
        # that CDP's Accessibility.getFullAXTree omits!).
        try:
            info = await self.page_info()
            raw = await page.evaluate(_DOM_INTERACTIVE_JS, int(max_nodes))
            items = raw.get("items") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
            overlay = bool(raw.get("overlay")) if isinstance(raw, dict) else False
            if isinstance(items, list) and items:
                self._refs = {}
                self._ref_labels = {
                    str(it["ref"]): (str(it.get("role") or ""), str(it.get("label") or ""))
                    for it in items if isinstance(it, dict) and it.get("ref")
                }
                return {
                    "ok": True,
                    "url": info.get("url", ""),
                    "title": info.get("title", ""),
                    "overlay": overlay,
                    "snapshot": _format_dom_items(items, url=info.get("url", ""), title=info.get("title", ""), overlay=overlay),
                    "refs": {k: 0 for k in self._ref_labels},
                    "driver": self._mode,
                }
        except Exception as exc:
            logger.debug("DOM interactive snapshot failed, falling back to AX/ARIA: %s", exc)

        # Chromium/Edge fallback: direct CDP Accessibility.getFullAXTree.
        if self._cdp_session is not None:
            try:
                ax = await self._cdp_session.send("Accessibility.getFullAXTree")
                info = await self.page_info()
                text, refs = cdp_browser.format_ax_snapshot(
                    ax.get("nodes") or [],
                    url=info.get("url", ""),
                    title=info.get("title", ""),
                    max_nodes=max_nodes,
                )
                self._refs = refs
                return {
                    "ok": True,
                    "url": info.get("url", ""),
                    "title": info.get("title", ""),
                    "snapshot": text,
                    "refs": refs,
                    "driver": self._mode,
                }
            except Exception as exc:
                logger.debug("CDP AXTree failed, falling back to Playwright aria_snapshot: %s", exc)

        # Firefox (BiDi) / WebKit / fallback: Playwright aria_snapshot().
        info = await self.page_info()
        aria = await page.locator("body").aria_snapshot()
        text = _parse_aria_snapshot_refs(
            aria,
            url=info.get("url", ""),
            title=info.get("title", ""),
            max_nodes=max_nodes,
        )
        self._ref_labels = {}
        for line in text.splitlines():
            m = re.match(r'^\[(e\d+)\]\s+(\w+)(?:\s+"([^"]*)")?$', line)
            if m:
                self._ref_labels[m.group(1)] = (m.group(2), m.group(3) or "")
        return {
            "ok": True,
            "url": info.get("url", ""),
            "title": info.get("title", ""),
            "snapshot": text,
            "refs": {},
            "driver": self._mode,
        }

    async def click(self, target: str) -> dict[str, Any]:
        """Click an element by ref (``e1``) or visible text (``Account``, ``My Orders``)."""
        raw = str(target or "").strip()
        # Tolerate models copying snapshot lines like '[e2] div "Login"' or 'div "Login"'.
        m_ref = re.match(r"^\[(e\d+)\]", raw)
        if m_ref:
            raw = m_ref.group(1)
        else:
            m_lbl = re.match(r'^[a-zA-Z_-]+\s+"([^"]+)"$', raw)
            if m_lbl:
                raw = m_lbl.group(1).strip()
        if not raw:
            return {"ok": False, "error": "empty_target"}
        if self._mode == "cdp_fallback":
            ws_url = str((self._cdp_target or {}).get("ws_url") or "")
            if raw in self._refs:
                return await cdp_browser.click_backend_node(ws_url, self._refs[raw])
            return await cdp_browser.click_text(ws_url, raw)

        page = self._active_page()
        if page is None:
            return {"ok": False, "error": "no_active_page"}

        def _overlay_error(exc: Exception) -> dict[str, Any] | None:
            msg = str(exc)
            if "intercepts pointer events" in msg.lower():
                m = re.search(r"<[^>]+>", msg)
                blocker = m.group(0)[:120] if m else "a modal/overlay"
                return {
                    "ok": False,
                    "blocked_by_overlay": True,
                    "target": raw,
                    "driver": self._mode,
                    "error": (
                        f"A modal/overlay ({blocker}) is covering {raw!r} and intercepting clicks. "
                        "Do NOT fall back to blind desktop pixel clicks: dismiss the overlay using "
                        "browser_snapshot/browser_click first, or ask the user to select their location/sign in "
                        "once in the visible browser window."
                    ),
                }
            return None

        # Fast exact ref click for DOM-tagged controls (including clickable React <div>/<span/>).
        if re.fullmatch(r"e\d+", raw):
            tagged = page.locator(f'[data-ag-ref="{raw}"]').first
            try:
                if await tagged.count() > 0:
                    await tagged.scroll_into_view_if_needed(timeout=3000)
                    await tagged.click(timeout=5000)
                    return {"ok": True, "ref": raw, "driver": self._mode}
            except Exception as exc:
                ov = _overlay_error(exc)
                if ov:
                    return ov

        # Ref click via direct CDP session on Chromium/Edge (when backendDOMNodeId exists).
        if raw in self._refs and self._refs[raw] and self._cdp_session is not None:
            try:
                resolved = await self._cdp_session.send("DOM.resolveNode", {"backendNodeId": self._refs[raw]})
                obj_id = str(((resolved.get("object") or {}).get("objectId")) or "")
                if obj_id:
                    await self._cdp_session.send(
                        "Runtime.callFunctionOn",
                        {
                            "objectId": obj_id,
                            "functionDeclaration": "function(){ this.scrollIntoView({block:'center'}); this.click(); return true; }",
                            "returnByValue": True,
                        },
                    )
                    return {"ok": True, "ref": raw, "driver": self._mode}
            except Exception:
                pass

        try:
            # Ref click via role/label on Firefox/WebKit.
            if raw in self._ref_labels:
                role, label = self._ref_labels[raw]
                if role in {"button", "link", "textbox", "combobox", "searchbox", "menuitem", "tab", "checkbox", "radio", "option", "switch", "heading"}:
                    await page.get_by_role(role, name=label).first.click(timeout=5000)
                    return {"ok": True, "ref": raw, "role": role, "label": label, "driver": self._mode}

            # Text click via Playwright (exact then fuzzy).
            exact = page.get_by_text(raw, exact=True).first
            if await exact.count() > 0:
                await exact.click(timeout=5000)
                return {"ok": True, "matched": raw, "driver": self._mode}
            fuzzy = page.get_by_text(raw, exact=False).first
            await fuzzy.click(timeout=5000)
            return {"ok": True, "matched": raw, "driver": self._mode}
        except Exception as exc:
            ov = _overlay_error(exc)
            if ov:
                return ov
            raise

    async def type_text(self, target: str, text: str, *, submit: bool = False) -> dict[str, Any]:
        """Fill an input matching ``target`` (placeholder, label, name, or CSS selector)."""
        if self._mode == "cdp_fallback":
            ws_url = str((self._cdp_target or {}).get("ws_url") or "")
            return await cdp_browser.type_into(ws_url, target, text, submit=submit)
        page = self._active_page()
        if page is None:
            return {"ok": False, "error": "no_active_page"}
        q = str(target or "").strip()
        loc = None
        if q:
            for candidate in (
                page.get_by_label(q),
                page.get_by_placeholder(q),
                page.locator(f'input[name*="{q}" i], textarea[name*="{q}" i]'),
            ):
                if await candidate.count() > 0:
                    loc = candidate.first
                    break
        if loc is None:
            loc = page.locator("input:visible, textarea:visible").first
        await loc.fill(text, timeout=5000)
        if submit:
            await loc.press("Enter")
        return {"ok": True, "driver": self._mode}

    async def run_steps(
        self,
        steps: list[dict[str, Any]],
        *,
        browser_hint: str = "",
        max_chars: int = 8000,
    ) -> dict[str, Any]:
        """Execute a composite sequence of browser operations in ONE tool call (far fewer LLM roundtrips).
        Supported step ops:
          - {"op": "goto", "url": "https://..."}
          - {"op": "fill" | "type", "target": "search...", "text": "...", "submit": false}
          - {"op": "click", "target": "e2" or "Account"}
          - {"op": "press", "key": "Enter"}
          - {"op": "scroll", "direction": "down"|"up", "amount": 600}
          - {"op": "wait", "seconds": 1.0} (capped at 10s)
          - {"op": "snapshot", "max_nodes": 80}
          - {"op": "extract_text"} (exact DOM innerText, zero OCR)
        Stops early on blocked/CAPTCHA/challenge pages or step errors.
        """
        if not isinstance(steps, list) or not steps:
            return {"ok": False, "error": "steps must be a non-empty list"}
        results: list[dict[str, Any]] = []
        last_snapshot = ""
        extracted = ""
        for idx, raw in enumerate(steps[:20]):
            if not isinstance(raw, dict):
                results.append({"step": idx + 1, "ok": False, "error": "step must be an object"})
                break
            op = str(raw.get("op") or raw.get("action") or "").strip().lower()
            try:
                if op in {"goto", "navigate", "open"}:
                    res = await self.open_url(str(raw.get("url") or ""), browser_hint=browser_hint)
                    results.append({"step": idx + 1, "op": "goto", "ok": bool(res.get("ok")), "url": res.get("url"), **({"error": res.get("error")} if not res.get("ok") else {})})
                    if not res.get("ok"):
                        break
                elif op in {"fill", "type", "type_text"}:
                    res = await self.type_text(str(raw.get("target") or ""), str(raw.get("text") or ""), submit=bool(raw.get("submit", False)))
                    results.append({"step": idx + 1, "op": "fill", "ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})})
                    if not res.get("ok"):
                        break
                elif op == "click":
                    res = await self.click(str(raw.get("target") or ""))
                    results.append({"step": idx + 1, "op": "click", "ok": bool(res.get("ok")), **({"error": res.get("error")} if not res.get("ok") else {})})
                    if not res.get("ok"):
                        break
                elif op in {"press", "press_key"}:
                    key = str(raw.get("key") or "Enter")
                    page = self._active_page()
                    if page is not None:
                        await page.keyboard.press(key)
                        results.append({"step": idx + 1, "op": "press", "ok": True, "key": key})
                    else:
                        results.append({"step": idx + 1, "op": "press", "ok": False, "error": "no_active_page"})
                        break
                elif op == "scroll":
                    direction = str(raw.get("direction") or "down").lower()
                    amt = max(100, min(int(raw.get("amount") or 600), 3000))
                    dy = -amt if direction == "up" else amt
                    page = self._active_page()
                    if page is not None:
                        await page.mouse.wheel(0, dy)
                        results.append({"step": idx + 1, "op": "scroll", "ok": True, "direction": direction, "amount": amt})
                    else:
                        results.append({"step": idx + 1, "op": "scroll", "ok": False, "error": "no_active_page"})
                        break
                elif op in {"wait", "wait_for"}:
                    secs = max(0.1, min(float(raw.get("seconds") or raw.get("time") or 1.0), 10.0))
                    await asyncio.sleep(secs)
                    results.append({"step": idx + 1, "op": "wait", "ok": True, "seconds": secs})
                elif op == "snapshot":
                    snap = await self.snapshot(max_nodes=max(1, min(int(raw.get("max_nodes") or 80), 250)))
                    last_snapshot = str(snap.get("snapshot") or "")
                    results.append({"step": idx + 1, "op": "snapshot", "ok": bool(snap.get("ok"))})
                elif op in {"extract_text", "text", "inner_text"}:
                    page = self._active_page()
                    if page is not None:
                        txt = await page.evaluate("() => (document.body ? document.body.innerText : '')")
                        extracted = str(txt or "")[:max(500, min(int(max_chars or 8000), 30000))]
                        results.append({"step": idx + 1, "op": "extract_text", "ok": True, "chars": len(extracted)})
                    else:
                        results.append({"step": idx + 1, "op": "extract_text", "ok": False, "error": "no_active_page"})
                        break
                else:
                    results.append({"step": idx + 1, "op": op, "ok": False, "error": f"unsupported op: {op}"})
                    break
            except Exception as exc:  # noqa: BLE001
                results.append({"step": idx + 1, "op": op, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
                break
        info = await self.page_info() if self.is_running else {}
        return {
            "ok": bool(results) and all(r.get("ok") for r in results),
            "url": info.get("url", ""),
            "title": info.get("title", ""),
            "driver": self._mode or _driver_name_for(self.engine),
            "steps": results,
            **({"text": extracted} if extracted else {}),
            **({"snapshot": last_snapshot} if last_snapshot else {}),
        }

    async def verify_hosts(self, hosts: list[str]) -> dict[str, Any] | None:
        """Deterministic fast check verifying the active tab matches ``hosts``."""
        clean = [h for h in (cdp_browser.normalize_host(x) for x in hosts) if h]
        if not clean:
            return None
        if self._mode == "cdp_fallback":
            return await cdp_browser.verify_hosts_live(
                clean,
                base_url=self.cdp_url,
                target_ws=str((self._cdp_target or {}).get("ws_url") or ""),
            )
        info = await self.page_info()
        if info.get("ok") and cdp_browser.host_matches(info.get("url", ""), clean) and info.get("ready") != "loading":
            return info
        return None

    async def close(self) -> None:
        async with self._lock:
            self._cdp_session = None
            self._page = None
            if self._context is not None and self._browser is None:
                try:
                    await self._context.close()
                except Exception:
                    pass
            self._context = None
            if self._browser is not None:
                try:
                    await self._browser.close()
                except Exception:
                    pass
            self._browser = None
            if self._pw is not None:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
            self._pw = None
            self._cdp_target = None
            self._mode = ""


_GLOBAL_CONTROLLER: BrowserController | None = None


def get_browser_controller() -> BrowserController:
    """Return Agentoodle's shared warm BrowserController instance."""
    global _GLOBAL_CONTROLLER
    if _GLOBAL_CONTROLLER is None:
        _GLOBAL_CONTROLLER = BrowserController()
    return _GLOBAL_CONTROLLER
