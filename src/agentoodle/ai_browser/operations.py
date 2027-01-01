"""Every operation of the AI Browser: tab ownership, one step at a time in a tab, what a step changed, an audit log, and no secret in what is told."""
from __future__ import annotations

import asyncio
import base64
import contextvars
import inspect
import ipaddress
import json
import logging
import re
import secrets
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agentoodle.ai_browser import page as pages
from agentoodle.ai_browser.interaction import (
    click_coordinates,
    detect_modals,
    drag_and_drop as smooth_drag_and_drop,
    drawn,
    get_scroll_info,
    scroll_to_load as lazy_scroll_to_load,
    smooth_click_element,
)
from agentoodle.ai_browser.manager import BrowserManager
from agentoodle.ai_browser.security import (
    detect_user_input_needed,
    is_allowed_url,
    redact_cookies,
    redact_kv_map,
    redact_storage_state,
    requires_confirmation,
    untrusted_payload,
)
from agentoodle.ai_browser.sessions import FREE, PERSON, ManagedTab
from agentoodle.ai_browser.verifier import capture_page_state, classify_failure

logger = logging.getLogger(__name__)
SHOWN = 300                                                # elements told in one look; the file beside it has all of them
ARRIVES = 10.0                                             # seconds an entry of a list may take until its server has answered; one that is there is read at once
INLINE = 40_000                                            # characters of collected items told at once; more are in the file
_BOX: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("ai_browser_tab", default=None)


class QuestionOpen(RuntimeError):
    """The page asks yes or no and does nothing until it has an answer."""


def address(url: str) -> str:
    """The address as it is opened: without a scheme it is https, and http for this computer and the home network."""
    raw = url.strip()
    if raw.lower().startswith(("http://", "https://", "about:")):
        return raw
    host = (urlsplit(f"//{raw}").hostname or "").lower()
    try:
        near = ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
    except ValueError:
        near = host == "localhost" or host.endswith((".localhost", ".local"))
    return f"{'http' if near else 'https'}://{raw}"


def _same(a: str, b: str) -> bool:
    """Whether two addresses are the same page. The part after # counts: many apps keep their page there."""
    x, y = urlsplit(a), urlsplit(b)
    return (x.scheme, x.netloc.lower(), x.path.rstrip("/"), x.query, x.fragment) == (y.scheme, y.netloc.lower(), y.path.rstrip("/"), y.query, y.fragment)


class AIBrowserOperations:
    """Async implementation of every AI Browser capability backed by one ``BrowserManager``."""

    def __init__(self, manager: BrowserManager) -> None:
        self.manager = manager

    async def _tab(self, tab_id: str = "", agent_id: str = "", *, mutate: bool = False, fresh: bool = False) -> ManagedTab:
        """The tab a step works in. Without a tab_id it is the agent's own; `fresh`: one is opened for it when it has none, rather than taking the page somebody else has open."""
        await self.manager.ensure_started()
        self.manager.sync_tabs()
        tabs = self.manager.tabs
        tab = tabs.get(tab_id, agent_id=agent_id) if tab_id else tabs.at_hand(agent_id, empty=fresh)
        if tab is None and tab_id:
            raise LookupError(f"There is no tab {tab_id!r} any more; it was closed. Leave tab_id away to work in your own tab, or open one with browser_navigate.")
        if tab is None:
            if not fresh:
                raise LookupError("No tab of yours is open yet: open a page with browser_navigate.")
            tab = self._own(await self.manager.context.new_page(), agent_id)
        elif mutate:
            tabs.require_tab(tab.tab_id, agent_id=agent_id, mutate=True)
            tabs.claim_if_shared(tab, agent_id)
        box = _BOX.get()
        if box is not None:
            box["tab"] = tab
        if tab.question is not None and tab.waiting is not None and tab.waiting.done():
            tab.question = tab.waiting = None              # somebody answered it in the window itself
        if tab.question is not None:
            raise QuestionOpen(f"The page asks: {tab.question['message']!r} ({tab.question['type']}). Nothing else works in this tab until it is answered with browser_answer_dialog.")
        return tab

    def _own(self, page: Any, agent_id: str) -> ManagedTab:
        tab = self.manager.tabs.register(page, owner_agent_id=agent_id or "shared", make_active=True)
        self.manager._attach_page_listeners(tab)
        return tab

    def _err(self, exc: Exception) -> dict[str, Any]:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "failure": classify_failure(exc)}

    def _write_data_file(self, prefix: str, payload: dict[str, Any]) -> str:
        """Keep everything that was read as a file in the shared workspace, so that programs read it there and it need not pass through a model.
        Returns the path as the workspace knows it (`_browser_data/<file>.json`). The name is short: of text_1798770389_79e7cf an agent made another one when it wrote it down, and read three pages anew (2027-01-01)."""
        self.manager.config.ensure_dirs()
        said = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        while True:
            fname = f"{prefix}_{''.join(secrets.choice('abcdefghkmnpqrstuvwxyz') for _ in range(4))}.json"
            try:
                with (self.manager.config.data_dir / fname).open("x", encoding="utf-8") as f:
                    f.write(said)
                return f"_browser_data/{fname}"
            except FileExistsError:
                continue

    # ------------------------------------------------------------------ Finding an element
    @staticmethod
    def _css(selector: str) -> str:
        raw = str(selector or "").strip()
        ref = pages.REF.match(raw)
        return f'[data-ab-ref="{ref[1].lower()}"]' if ref else raw

    def _in(self, frame: Any, selector: str) -> Any:
        css = self._css(selector)
        return frame.get_by_text(css[5:], exact=False) if css.startswith("text=") else frame.locator(css)

    async def _found(self, page: Any, selector: str) -> tuple[Any, int]:
        """(what the selector means, how many of it can be seen): on the page itself, else in the first frame that has it."""
        hidden = None
        for frame in await pages.frames(page):
            base = self._in(frame, selector)
            if n := await base.filter(visible=True).count():
                return base.filter(visible=True), n
            if hidden is None and await base.count():
                hidden = base
        return hidden if hidden is not None else self._in(page.main_frame, selector), 0

    async def _locate_best(self, page: Any, selector: str) -> Any:
        """The element a step is for. A handle that is gone is told at once, not after the whole waiting time."""
        if not str(selector or "").strip():
            raise ValueError("a non-empty selector or ref (e.g. 'e12') is needed")
        found, seen = await self._found(page, selector)
        if not seen and pages.REF.match(str(selector).strip()) and not await found.count():
            raise LookupError(self._gone(selector))
        return found.first

    @staticmethod
    def _gone(selector: str) -> str:
        return f"Element ref {selector!r} is no longer on the page: look again with browser_get_dom_snapshot."

    async def _resolve_click_target(self, tab: ManagedTab, selector: str) -> tuple[Any | None, str, dict[str, Any]]:
        """(element, how it was found, what is worth telling about it). A selector that matches nothing is taken as the words on the element, and only when they fit exactly one."""
        page, raw = tab.page, str(selector or "").strip()
        is_ref = bool(pages.REF.match(raw))
        try:
            found, seen = await self._found(page, raw)
            if not seen and not is_ref:                                    # a page still building itself
                await pages.quiet(page, 1.5)
                found, seen = await self._found(page, raw)
        except Exception as exc:  # noqa: BLE001 - not a selector at all: then they are words
            if is_ref or "selector" not in str(exc).lower():
                raise
            found, seen = None, 0
        if seen == 1 or is_ref and found is not None and await found.count():
            return found.first, "ref" if is_ref else "dom", {}
        if is_ref:
            return None, "ref", {"error": self._gone(raw)}
        if seen > 1:
            # The words also stand in every box around the element: the smallest is the one that is meant.
            at = int(await found.evaluate_all("""els => { let best = 0, least = Infinity; els.forEach((e, i) => { const r = e.getBoundingClientRect(), a = r.width * r.height; if (r.width >= 8 && r.height >= 8 && a < least) { least = a; best = i; } }); return best; }""")
                     or 0) if ":has-text(" in raw and ":nth-" not in raw else 0
            return found.nth(at), "dom_innermost" if ":has-text(" in raw else "dom", {"matched": seen, "note": f"{seen} elements match this selector; the {'innermost' if ':has-text(' in raw else 'first'} was taken. If it was the wrong one, use its ref."}
        inner = pages.HAS_TEXT.search(raw)
        words = (inner[2] if inner else raw[5:] if raw.startswith("text=") else raw).strip()
        if inner or raw.startswith("text=") or not re.search(r"[#.\[\]>=:]", raw):
            for frame in await pages.frames(page):
                for how, base in [*((f"accessibility_fallback({r})", frame.get_by_role(r, name=re.compile(re.escape(words), re.IGNORECASE))) for r in ("button", "link", "tab", "menuitem")),
                                  ("text_fallback", frame.get_by_text(words, exact=False))]:
                    if await base.filter(visible=True).count() == 1:
                        return base.filter(visible=True).first, how, {}
        near = pages.nearest(await pages.elements(tab), words, 8)
        return None, "dom", {"error": f"Nothing that can be seen on the page matches {raw!r}.",
                             **({"candidates": pages.lines(near), "hint": "These come closest. Click one of them by its ref (e.g. 'e12')."} if near else {})}

    # ------------------------------------------------------------------ Doing a step and seeing what it did
    async def _audit_run(self, action: str, coro_fn, *, agent_id: str = "", task_id: str = "", tab_id: str = "", method: str = "dom") -> dict[str, Any]:
        op_id, t0 = self.manager.audit.start(action=action, agent_id=agent_id, task_id=task_id, tab_id=tab_id, method=method)
        box: dict[str, Any] = {}
        token = _BOX.set(box)
        try:
            step = asyncio.create_task(coro_fn())
        finally:
            _BOX.reset(token)
        try:
            # A page that asks yes or no stands still, and the step that made it ask with it: that is told at once, and the step goes on when the question is answered.
            while not step.done():
                await asyncio.wait({step}, timeout=0.15)
                tab = box.get("tab")
                if not step.done() and tab is not None and tab.question is not None and tab.waiting is None:
                    tab.waiting = step
                    step.add_done_callback(lambda t: t.cancelled() or t.exception())
                    out = {"ok": True, "tab_id": tab.tab_id, "page_asks": dict(tab.question), "note": "The page asks this and waits. Answer with browser_answer_dialog (accept true or false, text for a prompt)."}
                    self.manager.audit.finish(op_id, t0, ok=True, tab_id=tab.tab_id, method=method)
                    return out
            result = step.result()
        except asyncio.CancelledError:
            step.cancel()
            self.manager.audit.finish(op_id, t0, ok=False, tab_id=tab_id, method=method, failure_reason="cancelled")
            raise
        except Exception as exc:  # noqa: BLE001
            result = self._err(exc)
        tab = box.get("tab")
        if tab is not None and tab.said:
            result["page_said"], tab.said = tab.said, []   # a notice the page put up; it was closed
        self.manager.audit.finish(
            op_id, t0, ok=bool(result.get("ok")), tab_id=str(result.get("tab_id") or tab_id), method=str(result.get("method") or method),
            verified=result.get("verified"), failure_reason="" if result.get("ok") else str(result.get("error") or ""), recovery_attempts=int(result.get("recovery_attempts") or 0),
        )
        return result

    async def _press(self, page: Any, loc: Any, primary: float) -> str:
        """One click. The mouse waits for the page to hold still, which one without a picture never does; there the element itself is pressed. "" or how it was done instead."""
        if await self._draws(page, 6):
            try:
                await loc.click(timeout=primary)
                return ""
            except Exception as exc:  # noqa: BLE001
                told = str(exc)
                if "performing click" in told or not told.rstrip().endswith("visible, enabled and stable"):
                    raise                                      # it is covered, hidden or not to be used, or it was pressed already
            if await self._draws(page, 2):                     # the pictures had stopped for a moment
                await loc.click(timeout=primary)
                return ""
        await loc.evaluate("el => { el.scrollIntoView({block: 'center'}); el.click(); }", timeout=primary)
        return "+without_picture"

    _draws = staticmethod(drawn)

    async def _into(self, page: Any, loc: Any, act: Any) -> Any:
        """Put something into a field. The browser looks at it picture by picture first; without a picture it is enough that the field is there and may be changed."""
        limit = self.manager.config.action_timeout_ms
        usable = lambda: loc.evaluate("el => { const r = el.getBoundingClientRect(); return el.isConnected && r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden' && !el.matches(':disabled') && !el.readOnly; }", timeout=limit)  # noqa: E731
        if await self._draws(page, 3):
            try:
                return await act(timeout=limit)
            except Exception:  # noqa: BLE001
                if not await usable():
                    raise
        elif not await usable():
            return await act(timeout=limit)                    # tells what is the matter with it
        return await act(timeout=limit, force=True)

    async def _doing(self, tab: ManagedTab, agent_id: str, step: Any, most: float = 1.0) -> dict[str, Any]:
        """Do a step and tell what it changed. The answer to a click often comes a moment later: it is waited for up to a second, and not at all once something changed."""
        page, loop = tab.page, asyncio.get_running_loop()
        before, open_, loads = await capture_page_state(page), list(self.manager.context.pages), len(tab.downloads)
        await step()
        until = loop.time() + most
        while True:
            after = None if page.is_closed() else await capture_page_state(page)
            changes = after.changed_from(before) if after and before else {}
            new = [p for p in self.manager.context.pages if p not in open_]
            moved = any(v for k, v in changes.items() if k != "focus_changed")
            if moved or new or len(tab.downloads) > loads or page.is_closed() or loop.time() >= until:
                break
            await asyncio.sleep(0.08)
        out: dict[str, Any] = {}
        if not page.is_closed() and (after is None or changes.get("url_changed")):
            await pages.quiet(page, was=before)
            after = await capture_page_state(page)
            changes = after.changed_from(before) if after and before else changes
        for p in new:
            try:
                if await p.opener() != page:
                    continue
                opened = self._own(p, agent_id)
                await p.wait_for_load_state("domcontentloaded", timeout=8_000)
                await pages.quiet(p)
                out["new_tab"] = {"tab_id": opened.tab_id, "url": p.url, "title": await p.title(), "note": "It opened in a new tab, which is yours now; the next step without a tab_id works there."}
            except Exception as exc:  # noqa: BLE001
                out["new_tab"] = {"url": p.url, "error": f"{type(exc).__name__}: {exc}"}
        if len(tab.downloads) > loads:
            entry = tab.downloads[-1]
            for _ in range(50):
                if entry["status"] != "in_progress":
                    break
                await asyncio.sleep(0.1)
            out["download"] = entry
        if page.is_closed():
            return {**out, "tab_closed": True, "verified": True, "changes": {}}
        into_field = bool(after and changes.get("focus_changed") and after.takes_text)
        verified = bool(moved or out or any(v for k, v in changes.items() if k != "focus_changed") or into_field)
        url = str(page.url or "")
        seen = self.manager.record_url(agent_id, url) if changes.get("url_changed") else {}
        modals = await detect_modals(page) if verified else []
        return {"url": url, "verified": verified, "changes": {k: v for k, v in changes.items() if v}, **out,
                **({} if verified else {"note": "Nothing on the page changed within a second. Look at the page before you do it again."}),
                **({"already_read_in_task": True} if seen.get("already_read") else {}), **({"modals": modals} if modals else {})}

    async def _check_user_input_needed(self, page: Any) -> str | None:
        try:
            info = await page.evaluate("""() => ({title: document.title || '', url: location.href || '', hasPwd: !!document.querySelector('input[type="password"]'), sample: document.body ? document.body.innerText : ''})""")
            return detect_user_input_needed(title=str(info.get("title") or ""), url=str(info.get("url") or ""), visible_text=str(info.get("sample") or ""), has_password_field=bool(info.get("hasPwd")))
        except Exception:  # noqa: BLE001
            return None

    # ------------------------------------------------------------------ Navigation
    async def navigate(self, url: str, tab_id: str = "", agent_id: str = "", wait_until: str = "domcontentloaded") -> dict[str, Any]:
        ok, err = is_allowed_url(url)
        if not ok:
            return {"ok": False, "error": err}
        target = address(url)
        mode = wait_until if wait_until in {"load", "domcontentloaded", "networkidle", "commit"} else "domcontentloaded"

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True, fresh=True)
            async with tab.lock:
                page, here = tab.page, str(tab.page.url or "")
                if not here.startswith("about:") and _same(here, target) and await page.evaluate("document.readyState") != "loading":      # one that did not get through is opened anew
                    seen = self.manager.record_url(agent_id, here)
                    return {"ok": True, "tab_id": tab.tab_id, "url": here, "title": await page.title(), "already_on_url": True, "skipped_reload": True, "verified": True,
                            **({"already_read_in_task": True} if seen["already_read"] else {})}
                inside = "#" in target and here.split("#")[0].rstrip("/") == target.split("#")[0].rstrip("/")
                was = await capture_page_state(page) if inside else None
                resp = await pages.goto(page, target, wait_until=mode, timeout=self.manager.config.nav_timeout_ms)
                await pages.quiet(page, was=was)
                self.manager.save_tabs()
                final, status = str(page.url or target), getattr(resp, "status", None) if resp is not None else None
                seen = self.manager.record_url(agent_id, final)
                needed = await self._check_user_input_needed(page)
                return {
                    "ok": True, "tab_id": tab.tab_id, "url": final, "title": await page.title(), "status": status,
                    "verified": status is None or status < 400,
                    **({"note": f"The site answered with the error {status}: this is not the page that was asked for."} if status and status >= 400 else {}),
                    **({"already_visited_in_task": True} if seen["already_visited"] else {}),
                    **({"already_read_in_task": True} if seen["already_read"] else {}),
                    **({"user_input_needed": needed} if needed else {}),
                }

        return await self._audit_run("navigate", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def open_for_person(self, url: str) -> dict[str, Any]:
        """A page the person wants to see: in front, in a tab of its own that stays when the job is over. When it is open already it only comes to the front."""
        ok, err = is_allowed_url(url)
        if not ok:
            return {"ok": False, "error": err}

        async def _go() -> dict[str, Any]:
            await self.manager.ensure_started()
            self.manager.sync_tabs()
            free = [t for t in self.manager.tabs.all() if t.owner_agent_id in FREE]
            tab = next((t for t in free if _same(str(t.page.url or ""), address(url))), None)
            there = tab is not None
            tab = tab or self.manager.tabs.at_hand("", empty=True) or self._own(await self.manager.context.new_page(), PERSON)
            tab.owner_agent_id = PERSON
            self.manager.tabs._set_active(tab.tab_id)
            await tab.page.bring_to_front()
            if not there:
                async with tab.lock:
                    await pages.goto(tab.page, address(url), wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                self.manager.save_tabs()
            return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or ""), "title": await tab.page.title(), "verified": True, **({"already_open": True} if there else {})}

        return await self._audit_run("open_for_person", _go, agent_id=PERSON, method="playwright")

    async def _history(self, way: str, tab_id: str, agent_id: str) -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                before = str(tab.page.url or "")
                await getattr(tab.page, way)(wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                await pages.quiet(tab.page)
                self.manager.save_tabs()
                now = str(tab.page.url or "")
                return {"ok": True, "tab_id": tab.tab_id, "url": now, "title": await tab.page.title(), "verified": now != before,
                        **({} if now != before else {"note": "The address is the same as before: there may be no page to go to in that direction."})}

        return await self._audit_run(way, _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def go_back(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        return await self._history("go_back", tab_id, agent_id)

    async def go_forward(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        return await self._history("go_forward", tab_id, agent_id)

    async def reload(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                resp = await tab.page.reload(wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                await pages.quiet(tab.page)
                return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or ""), "title": await tab.page.title(),
                        "status": getattr(resp, "status", None) if resp is not None else None, "verified": True}

        return await self._audit_run("reload", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def stop_loading(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await tab.page.evaluate("() => window.stop()")
                return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or ""), "stopped": True}

        return await self._audit_run("stop_loading", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def wait_for(self, text: str = "", selector: str = "", url_contains: str = "", gone: bool = False, timeout_seconds: float = 15.0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        if not (text or selector or url_contains):
            return {"ok": False, "error": "say what to wait for: text, selector or url_contains"}

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            while True:
                try:
                    there = ((not text or text.lower() in (await pages.text(tab.page)).lower()) and (not selector or (await self._found(tab.page, selector))[1] > 0)
                             and (not url_contains or url_contains.lower() in str(tab.page.url or "").lower()))
                except Exception:  # noqa: BLE001 - the page is changing
                    there = gone
                if there != gone:
                    return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or ""), "waited_seconds": round(loop.time() - t0, 1)}
                if loop.time() - t0 >= timeout_seconds:
                    return {"ok": False, "tab_id": tab.tab_id, "url": str(tab.page.url or ""), "error": f"After {timeout_seconds:g} seconds it is {'still there' if gone else 'not there yet'}."}
                await asyncio.sleep(0.2)

        return await self._audit_run("wait_for", _go, agent_id=agent_id, tab_id=tab_id)

    # ------------------------------------------------------------------ Tab Management
    async def get_tabs(self) -> dict[str, Any]:
        try:
            await self.manager.ensure_started()
            self.manager.sync_tabs()
            tabs = self.manager.tabs.list_tabs()
            return {"ok": True, "count": len(tabs), "tabs": tabs}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_url(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or "")}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_title(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, "title": await tab.page.title()})
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_active_tab(self, agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab("", agent_id, mutate=False)
            return {"ok": True, "tab": tab.meta(active_tab_id=self.manager.tabs.active_tab_id)}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def new_tab(self, url: str = "about:blank", agent_id: str = "") -> dict[str, Any]:
        if url and url != "about:blank":
            ok, err = is_allowed_url(url)
            if not ok:
                return {"ok": False, "error": err}

        async def _go() -> dict[str, Any]:
            await self.manager.ensure_started()
            tab = self._own(await self.manager.context.new_page(), agent_id)
            out: dict[str, Any] = {"ok": True, "tab_id": tab.tab_id, "owner_agent_id": tab.owner_agent_id}
            if url and url != "about:blank":
                async with tab.lock:
                    try:
                        resp = await pages.goto(tab.page, address(url), wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                    except Exception as exc:  # noqa: BLE001 - the tab is there all the same, and is told
                        return {**out, **self._err(exc)}
                    await pages.quiet(tab.page)
                    self.manager.record_url(agent_id, str(tab.page.url or ""))
                    out.update(title=await tab.page.title(), status=getattr(resp, "status", None) if resp is not None else None)
            self.manager.save_tabs()
            return {**out, "url": str(tab.page.url or "")}

        return await self._audit_run("new_tab", _go, agent_id=agent_id, method="playwright")

    async def switch_tab(self, tab_id: str, agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            await self.manager.ensure_started()
            self.manager.sync_tabs()
            tab = self.manager.tabs.switch(tab_id, agent_id=agent_id)
            try:
                await tab.page.bring_to_front()
            except Exception:  # noqa: BLE001
                pass
            return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or "")}

        return await self._audit_run("switch_tab", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def close_tab(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await tab.page.close()
            self.manager.tabs.remove(tab.tab_id)
            self.manager.save_tabs()
            return {"ok": True, "closed_tab_id": tab.tab_id, "tab_id": tab.tab_id}

        return await self._audit_run("close_tab", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def duplicate_tab(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            src = await self._tab(tab_id, agent_id, mutate=False)
            return await self.new_tab(url=str(src.page.url or "about:blank"), agent_id=agent_id)
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    # ------------------------------------------------------------------ Page Interaction
    def _to_confirm(self, tab: ManagedTab, label: str) -> dict[str, Any] | None:
        """A step that pays, sends, deletes or the like is not done before somebody has looked at it. The gate of the platform sees to that; a model cannot say yes to itself."""
        reason = requires_confirmation(label)
        return {"ok": False, "requires_confirmation": True, "tab_id": tab.tab_id, "what": label, "url": str(tab.page.url or ""), "error": reason} if reason else None

    async def _label(self, loc: Any) -> str:
        """The words on what is about to be clicked, or "" for a whole card or the title of an article: there they say what it is about, not what the click does."""
        try:
            said = " ".join(str(await loc.evaluate("el => { const t = (el.innerText || el.value || el.getAttribute('aria-label') || el.title || '').trim(); return el.tagName === 'A' && /^https?:/.test(el.href) && t.length > 30 ? '' : t; }", timeout=1500) or "").split())
        except Exception:  # noqa: BLE001
            return ""
        return said if len(said) <= 80 else ""

    async def click(self, selector: str, tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False, human_like: bool = False, clicks: int = 1) -> dict[str, Any]:
        sel = str(selector or "").strip()
        if not sel:
            return {"ok": False, "error": "click requires a non-empty selector or ref handle (e.g. 'e12')"}

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc, method, more = await self._resolve_click_target(tab, sel)
                if loc is None:
                    return {"ok": False, "tab_id": tab.tab_id, "selector": sel, **more}
                label = await self._label(loc)
                if not confirm_sensitive and (ask := self._to_confirm(tab, label)):
                    return ask
                try:
                    if lost := await self._not_kept(tab, loc):
                        return {**lost, "selector": sel}
                except Exception:  # noqa: BLE001 - what cannot be looked at does not hold up the click
                    logger.warning("the fields of a form could not be looked at before it was sent", exc_info=True)
                primary = min(self.manager.config.action_timeout_ms, 5000)

                async def step() -> None:
                    nonlocal method
                    if clicks == 2:
                        await loc.dblclick(timeout=primary)
                    elif human_like:
                        method = f"{method}+{(await smooth_click_element(tab.page, loc, timeout_ms=primary)).get('method') or 'smooth_mouse'}"
                    else:
                        method += await self._press(tab.page, loc, primary)

                try:
                    did = await self._doing(tab, agent_id, step)
                except Exception as exc:  # noqa: BLE001
                    modals = await detect_modals(tab.page)
                    return {"tab_id": tab.tab_id, "selector": sel, **self._err(exc), **({"modals": modals} if modals else {})}
                return {"ok": True, "tab_id": tab.tab_id, "selector": sel, **({"clicked": label} if label else {}), "method": method, **more, **did, **({"note": more["note"]} if more.get("note") else {})}

        return await self._audit_run("double_click" if clicks == 2 else "click", _go, agent_id=agent_id, tab_id=tab_id, method="dom+smooth_mouse" if human_like else "dom")

    async def double_click(self, selector: str, tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False) -> dict[str, Any]:
        return await self.click(selector, tab_id, agent_id, confirm_sensitive, clicks=2)

    async def click_at(self, x: float, y: float, button: str = "left", click_count: int = 1, tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False) -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                label = str(await tab.page.evaluate("([x, y]) => { let e = document.elementFromPoint(x, y); while (e && !(e.innerText || e.value || '').trim()) e = e.parentElement; return e ? (e.innerText || e.value || '') : ''; }", [float(x), float(y)]) or "")
                label = " ".join(label.split())
                if not confirm_sensitive and len(label) <= 80 and (ask := self._to_confirm(tab, label)):
                    return ask
                meta: dict[str, Any] = {}

                async def step() -> None:
                    meta.update(await click_coordinates(tab.page, x, y, button=button, click_count=click_count))

                did = await self._doing(tab, agent_id, step)
                return {"ok": True, "tab_id": tab.tab_id, **({"clicked": label} if label and len(label) <= 80 else {}), **meta, **did}

        return await self._audit_run("click_at", _go, agent_id=agent_id, tab_id=tab_id, method="coordinates")

    async def drag_and_drop(self, source_selector: str, target_selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                src, dst = await self._locate_best(tab.page, source_selector), await self._locate_best(tab.page, target_selector)
                meta: dict[str, Any] = {}

                async def step() -> None:
                    meta.update(await smooth_drag_and_drop(tab.page, src, dst, timeout_ms=self.manager.config.action_timeout_ms))

                did = await self._doing(tab, agent_id, step)
                return {"ok": True, "tab_id": tab.tab_id, **meta, **did}

        return await self._audit_run("drag_and_drop", _go, agent_id=agent_id, tab_id=tab_id, method="smooth_drag")

    async def _field(self, page: Any, selector: str) -> Any:
        """The field itself, also when the handle is that of the box round it."""
        loc = await self._locate_best(page, selector)
        if not await loc.evaluate("el => /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || el.isContentEditable", timeout=self.manager.config.action_timeout_ms):
            inside = loc.locator("input:not([type=hidden]), textarea, [contenteditable=''], [contenteditable=true]")
            if await inside.count() == 1:
                return inside.first
        return loc

    @staticmethod
    async def _stands(loc: Any) -> tuple[str, bool]:
        """(what stands in a field now, whether it is a secret one)"""
        got = await loc.evaluate("el => [el.isContentEditable ? el.innerText : (el.value ?? ''), el.type === 'password' || /password|^cc-|one-time-code/.test(el.getAttribute('autocomplete') || '')]", timeout=1500)
        return str(got[0]), bool(got[1])

    async def fill(self, selector: str, value: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._field(tab.page, selector)
                await self._into(tab.page, loc, lambda **how: loc.fill(value, **how))
                try:
                    if await loc.evaluate("el => /^(text|search|tel|url|email|password|number)$/.test(el.type)", timeout=1500):
                        await loc.press("Shift", timeout=1500)     # many fields, calendars above all, only take notice of what is written when a key goes up
                    now, secret = await self._stands(loc)
                except Exception:  # noqa: BLE001 - the page went on by itself
                    return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "verified": None}
                same = now.strip() == str(value).strip()
                await self._keep(tab, selector, loc, now, secret)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "verified": same,
                        **({} if same else {"note": "The field holds something else than was filled in: the page changed it."} if secret else {"stands_there_now": now})}

        return await self._audit_run("fill", _go, agent_id=agent_id, tab_id=tab_id)

    # Whether a click would send a form. What a page does the moment the button goes down is let happen first: a calendar throws away a date it cannot read only then.
    _SENDS = """el => { const b = el.closest('button, input'); if (!b || !b.form || !/^(submit|image)$/.test(b.type)) return false;
        b.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true, composed: true, view: window})); b.focus(); return true; }"""

    @staticmethod
    async def _keep(tab: ManagedTab, selector: str, loc: Any, now: str, secret: bool) -> None:
        """Keep in mind what stands in a field after it was filled in, for the look before the form is sent."""
        tab.filled.pop(selector, None)
        if now.strip():
            tab.filled[selector] = (await loc.element_handle(timeout=5000), now, secret)

    async def _not_kept(self, tab: ManagedTab, loc: Any) -> dict[str, Any] | None:
        """Before a form is sent: the fields that no longer hold what was filled in. Another way of writing the same is no change. It is told once; the same click again sends the form as it is."""
        if not tab.filled or not await loc.evaluate(self._SENDS, timeout=min(self.manager.config.action_timeout_ms, 5000)):
            return None
        await asyncio.sleep(0.05)
        held, tab.filled, lost = tab.filled, {}, []
        bare = lambda s: re.sub(r"[\W_]+", "", str(s)).lower()  # noqa: E731
        for selector, (field, put, secret) in held.items():
            try:
                now, there = await field.evaluate("el => [el.isContentEditable ? el.innerText : (el.value ?? ''), el.isConnected]")
            except Exception:  # noqa: BLE001 - it went with its page
                continue
            if there and (not str(now).strip() or bare(put) not in bare(now)):
                lost.append({"selector": selector, **({} if secret else {"put_in": put, "stands_there_now": now})})
        if not lost:
            return None
        told = ", ".join(f"{x['selector']} (put in: {x['put_in']!r}, stands there now: {x['stands_there_now']!r})" if "put_in" in x else f"{x['selector']} (a secret field)" for x in lost)
        return {"ok": False, "tab_id": tab.tab_id, "not_kept": lost,
                "error": f"The form was not sent, because the page changed what was filled in: {told}. It often wants it written another way, or picked from what it offers. "
                         "Fill it in anew, look at what stands there, and click again; the same click again sends the form as it is now."}

    async def type_text(self, selector: str, text: str, delay_ms: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._field(tab.page, selector)
                delay = max(0, min(int(delay_ms or 0), 250))
                await loc.press_sequentially(text, delay=delay, timeout=self.manager.config.action_timeout_ms + len(text) * (delay + 20))
                try:
                    now, secret = await self._stands(loc)
                except Exception:  # noqa: BLE001
                    return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "verified": None}
                await self._keep(tab, selector, loc, now, secret)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "verified": text.strip() in now, **({} if secret or text.strip() in now else {"stands_there_now": now})}

        return await self._audit_run("type", _go, agent_id=agent_id, tab_id=tab_id)

    async def press_key(self, key: str, selector: str = "", tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False) -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._locate_best(tab.page, selector) if selector else None
                if key.lower().endswith("enter") and not confirm_sensitive:
                    # Enter in a box for messages sends what stands in it; in a search field it only searches.
                    js = "el => { while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement; return el && (el.isContentEditable || el.tagName === 'TEXTAREA') ? (el.isContentEditable ? el.innerText : el.value) : ''; }"
                    typed = str(await (loc.evaluate(js, timeout=1500) if loc is not None else tab.page.evaluate(f"() => ({js})(document.activeElement)")) or "").strip()
                    if typed:
                        return {"ok": False, "requires_confirmation": True, "tab_id": tab.tab_id, "what": f"Enter in a text box, which may send: {typed}", "url": str(tab.page.url or ""), "error": "Enter may send what stands in this box."}

                async def step() -> None:
                    await (loc.press(key, timeout=self.manager.config.action_timeout_ms) if loc is not None else tab.page.keyboard.press(key))

                did = await self._doing(tab, agent_id, step)
                if not did["verified"]:
                    did["note"] = "Nothing on the page changed within a second."
                return {"ok": True, "tab_id": tab.tab_id, "key": key, **did}

        return await self._audit_run("press_key", _go, agent_id=agent_id, tab_id=tab_id)

    async def select_option(self, selector: str, value: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._locate_best(tab.page, selector)
                options = await loc.evaluate("el => el.tagName === 'SELECT' ? Array.from(el.options).map(o => [o.value, o.text.replace(/\\s+/g, ' ').trim()]) : null", timeout=self.manager.config.action_timeout_ms)
                if options is None:
                    return {"ok": False, "tab_id": tab.tab_id, "error": "This is not a list of the browser's own. Click it to open it, look at the page, and click the entry."}
                wanted = str(value).strip().lower()
                fits = [o for o in options if str(value) in o] or [o for o in options if wanted in (o[0].lower(), o[1].lower())] or [o for o in options if wanted and wanted in o[1].lower()]
                if len(fits) != 1 and not (fits and str(value) in fits[0]):
                    return {"ok": False, "tab_id": tab.tab_id, "error": f"{len(fits) or 'None'} of the entries fit{'' if fits else 's'} {value!r}.", "options": [o[1] or o[0] for o in fits or options]}
                chosen = await self._into(tab.page, loc, lambda **how: loc.select_option(value=fits[0][0], **how))
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "selected": chosen, "label": fits[0][1], "verified": chosen == [fits[0][0]]}

        return await self._audit_run("select_option", _go, agent_id=agent_id, tab_id=tab_id)

    async def _tick(self, selector: str, on: bool, tab_id: str, agent_id: str) -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._locate_best(tab.page, selector)
                try:
                    await loc.set_checked(on, timeout=min(self.manager.config.action_timeout_ms, 4000))
                except Exception:  # noqa: BLE001 - often the box is drawn by its label, which lies over it
                    label = await loc.evaluate_handle("el => (el.labels && el.labels[0]) || el.closest('label') || el")
                    if await loc.is_checked() != on:
                        await label.as_element().click(timeout=4000)
                now = await loc.is_checked()
                return {"ok": now == on, "tab_id": tab.tab_id, "selector": selector, "checked": now, "verified": now == on, **({} if now == on else {"error": "It did not change."})}

        return await self._audit_run("check" if on else "uncheck", _go, agent_id=agent_id, tab_id=tab_id)

    async def check(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        return await self._tick(selector, True, tab_id, agent_id)

    async def uncheck(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        return await self._tick(selector, False, tab_id, agent_id)

    async def hover(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._locate_best(tab.page, selector)
                did = await self._doing(tab, agent_id, lambda: loc.hover(timeout=self.manager.config.action_timeout_ms), most=0.4)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "changes": did.get("changes")}

        return await self._audit_run("hover", _go, agent_id=agent_id, tab_id=tab_id)

    async def answer_dialog(self, accept: bool, text: str = "", tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False) -> dict[str, Any]:
        await self.manager.ensure_started()
        tabs = self.manager.tabs
        tab = tabs.get(tab_id, agent_id=agent_id) if tab_id else tabs.at_hand(agent_id)
        if tab is None or tab.question is None:
            return {"ok": False, "error": "No question of a page is open."}
        try:
            tabs.require_tab(tab.tab_id, agent_id=agent_id, mutate=True)
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)
        asked, step = tab.question, tab.waiting
        if accept and not confirm_sensitive:
            return {"ok": False, "requires_confirmation": True, "tab_id": tab.tab_id, "what": f"Yes to the question of the page: {asked['message']}", "url": str(tab.page.url or ""), "error": "The page asks for a yes."}
        tab.question = tab.waiting = None
        try:
            await (tab.answer_to.accept(text) if accept and text else tab.answer_to.accept() if accept else tab.answer_to.dismiss())
        except Exception as exc:  # noqa: BLE001 - it was answered in the window meanwhile
            return {"ok": False, "tab_id": tab.tab_id, "error": f"It could not be answered; it may have been answered in the window already. {type(exc).__name__}"}
        out: dict[str, Any] = {"ok": True, "tab_id": tab.tab_id, "answered": "yes" if accept else "no", "asked": asked["message"]}
        if step is not None:
            await asyncio.wait({step}, timeout=8)
            if step.done() and not step.cancelled() and step.exception() is None and isinstance(step.result(), dict):
                out["the_step_before"] = step.result()
        return out

    async def scroll(self, direction: str = "down", amount: int = 600, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        amt = max(1, int(amount or 600))
        d = str(direction or "down").strip().lower()
        dx, dy = {"up": (0, -amt), "left": (-amt, 0), "right": (amt, 0)}.get(d, (0, amt))

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await tab.page.mouse.wheel(dx, dy)
                await asyncio.sleep(0.15)
                return {"ok": True, "tab_id": tab.tab_id, "direction": d, "amount": amt, "scroll_info": await get_scroll_info(tab.page)}

        return await self._audit_run("scroll", _go, agent_id=agent_id, tab_id=tab_id)

    async def scroll_to_load(self, max_scrolls: int = 0, pause_seconds: float = 0.5, max_seconds: float = 60.0, stop_when_regex: str = "", stop_when_selector: str = "",
                             target_count: int = 0, item_selector: str = "", container_selector: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                info = await lazy_scroll_to_load(tab.page, max_scrolls=max_scrolls, pause_seconds=pause_seconds, max_seconds=max_seconds, stop_when_regex=stop_when_regex,
                                                 stop_when_selector=stop_when_selector, target_count=target_count, item_selector=item_selector, container_selector=container_selector)
                return {"ok": info.get("ok") is not False, "tab_id": tab.tab_id, **info}

        return await self._audit_run("scroll_to_load", _go, agent_id=agent_id, tab_id=tab_id, method="dom")

    # ------------------------------------------------------------------ Several steps in one call
    STEPS = {"goto": "navigate", "type": "type_text", **{n: n for n in (
        "navigate", "go_back", "go_forward", "reload", "new_tab", "switch_tab", "close_tab", "click", "double_click", "click_at", "fill", "press_key", "select_option", "check", "uncheck", "hover", "scroll",
        "scroll_to_load", "scroll_into_view", "drag_and_drop", "wait_for", "answer_dialog", "get_visible_text", "get_dom_snapshot", "get_accessibility_tree", "get_links", "get_forms", "collect_items", "screenshot")}}
    _ALSO = {"selector": ("target", "ref", "selector_or_ref"), "value": ("text",), "text": ("value",)}

    @staticmethod
    def _op(raw: dict[str, Any]) -> str:
        return next((v.strip() for k in ("op", "action", "tool", "name") if isinstance(v := raw.get(k), str) and v.strip()), "")

    async def _step(self, raw: dict[str, Any], tab_id: str, agent_id: str) -> dict[str, Any]:
        op = self._op(raw).lower().removeprefix("browser_")
        if op == "wait" and not any(raw.get(k) for k in ("text", "selector", "url_contains")):
            seconds = max(0.0, float(raw["seconds"] if raw.get("seconds") is not None else 0.5))
            await asyncio.sleep(seconds)
            return {"ok": True, "seconds": seconds, "tab_id": tab_id}
        name = self.STEPS.get("wait_for" if op == "wait" else op)
        if name is None:
            return {"ok": False, "error": f"Unsupported step op: {op!r}. There are: wait, {', '.join(sorted(self.STEPS))}"}
        does = getattr(self, name)
        takes = inspect.signature(does).parameters
        args: dict[str, Any] = {}
        for key, param in takes.items():
            given = next((raw[k] for k in (key, *self._ALSO.get(key, ())) if raw.get(k) is not None and not (k == "text" and key == "value" and "value" in raw)), None)
            if key in {"tab_id", "agent_id"} or given is None:
                continue
            args[key] = str(given) if param.annotation == "str" else given
        missing = [k for k, p in takes.items() if p.default is inspect.Parameter.empty and k not in args and k not in {"tab_id", "agent_id"}]
        if missing:
            return {"ok": False, "error": f"The step {op!r} needs {' and '.join(missing)}."}
        if "tab_id" in takes:
            args["tab_id"] = str(raw.get("tab_id") or tab_id)
        return await does(**args, **({"agent_id": agent_id} if "agent_id" in takes else {}))

    async def run_steps(self, steps: list[dict[str, Any]], tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """A sequence of steps in ONE call. A step is flat (``{"op": "click", "selector": "e12"}``) or has its arguments under ``params``/``args``. It stops at the first that does not work."""
        if not isinstance(steps, list) or not steps:
            return {"ok": False, "error": "steps must be a non-empty list"}
        op_id, t0 = self.manager.audit.start(action="run_steps", agent_id=agent_id, tab_id=tab_id, method="batch_dom")
        results: list[dict[str, Any]] = []
        active, fail = tab_id, ""
        for at, given in enumerate(steps, start=1):
            if not isinstance(given, dict):
                r: dict[str, Any] = {"ok": False, "error": "step must be an object"}
                raw: dict[str, Any] = {}
            else:
                nested = given.get("params") or given.get("args") or given.get("arguments")
                raw = {**nested, **given} if isinstance(nested, dict) else given
                try:
                    r = await self._step(raw, active, agent_id)
                except Exception as exc:  # noqa: BLE001
                    r = self._err(exc)
            active = str((r.get("new_tab") or {}).get("tab_id") or r.get("tab_id") or active)
            if r.get("closed_tab_id"):
                active = ""
            results.append({"step": at, "op": self._op(raw), **{k: v for k, v in r.items() if k not in {"untrusted_content", "security_note"}}})
            if not r.get("ok"):
                fail = str(r.get("error") or "it did not work")
                break
        self.manager.audit.finish(op_id, t0, ok=not fail, tab_id=active, method="batch_dom", verified=not fail, failure_reason=fail)
        done = sum(1 for x in results if x.get("ok"))
        return untrusted_payload({"ok": not fail, "tab_id": active, "completed_steps": done, "total_steps": len(steps),
                                  **({"error": f"Step {len(results)} did not work: {fail}" + (f" The {len(steps) - len(results)} after it were not done." if len(steps) > len(results) else "")} if fail else {}), "steps": results})

    # ------------------------------------------------------------------ Page Understanding
    async def get_dom_snapshot(self, max_nodes: int = SHOWN, find: str = "", save_to_file: bool = True, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            nodes = await pages.elements(tab)
            words = find.lower().split()
            seen = [n for n in nodes if n.get("picture")]
            wanted = [n for n in nodes if all(w in pages.line(n).lower() or w in str(n.get("text") or "").lower() for w in words)] if words else [n for n in nodes if not n.get("picture")]
            shown = wanted[:max(1, int(max_nodes or SHOWN))]
            title, scroll, modals = await tab.page.title(), await get_scroll_info(tab.page), await detect_modals(tab.page)
            out: dict[str, Any] = {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or ""), "title": title, "elements": pages.lines(shown), "shown": len(shown), "total_found": len(nodes) - len(seen),
                                   **({"matching": len(wanted)} if words else {}), **({"pictures": f'{len(seen)} more pictures are on the page; find="picture" (or a word of one, like "logo") lists them with their address'} if seen and not words else {}), "truncated": len(shown) < len(wanted), **({} if words else {"words": "Only what can be used is listed here. What the page says (names, amounts, texts) is told by browser_get_visible_text."}), "scroll_info": scroll, **({"modals": modals} if modals else {})}
            if len(shown) < len(wanted):
                out["note"] = f"{len(wanted) - len(shown)} more are not shown: ask with find (words that stand on the element) or a larger max_nodes, or read data_path. Every ref works."
            if save_to_file:
                out["data_path"] = self._write_data_file("dom", {"url": out["url"], "title": title, "nodes": nodes, "scroll_info": scroll})
                out["data_schema"] = "dict: {url, title, nodes: [{ref, tag, role?, id?, name?, type?, text?, value?, options?, checked?, href?, src?, picture?, frame?}], scroll_info}; nothing is cut there"
            return untrusted_payload(out)

        return await self._audit_run("get_dom_snapshot", _go, agent_id=agent_id, tab_id=tab_id, method="dom")

    def _whole(self, kind: str, key: str, value: str, most: int, more: dict[str, Any], save: bool = True) -> dict[str, Any]:
        """A long text: its beginning here, the whole in a file, and both said."""
        out = {**more, key: value[:most], "truncated": len(value) > most, "total_chars": len(value)}
        if save and value:
            out["data_path"] = self._write_data_file(kind, {**more, "total_chars": len(value), key: value})
            out["data_schema"] = f"dict: {{{', '.join([*more, 'total_chars', key])}}}"
        return out

    def _most(self, max_chars: int) -> int:
        return int(max_chars) if max_chars and int(max_chars) > 0 else self.manager.config.max_text_chars

    async def get_accessibility_tree(self, selector: str = "body", tab_id: str = "", agent_id: str = "", max_chars: int = 0) -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            aria = str(await (await self._locate_best(tab.page, selector or "body")).aria_snapshot() or "")
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, **self._whole("tree", "accessibility_tree", aria, self._most(max_chars), {"url": str(tab.page.url or ""), "scroll_info": await get_scroll_info(tab.page)})})

        return await self._audit_run("get_accessibility_tree", _go, agent_id=agent_id, tab_id=tab_id, method="accessibility")

    async def get_visible_text(self, max_chars: int = 0, save_to_file: bool = True, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            said, url = await pages.text(tab.page), str(tab.page.url or "")
            self.manager.record_url(agent_id, url, read=True)
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, **self._whole("text", "text", said, self._most(max_chars), {"url": url, "title": await tab.page.title(), "scroll_info": await get_scroll_info(tab.page)}, save_to_file)})

        return await self._audit_run("get_visible_text", _go, agent_id=agent_id, tab_id=tab_id, method="dom")

    # ------------------------------------------------------------------ A list and what is behind each of its entries
    _ITEMS = r"""(them, refs) => {
      const clean = s => (s || '').trim(), out = [];
      const all = refs ? refs.map(r => document.querySelector(`[data-ab-ref="${r}"]`)) : them;
      const same = new Map();
      for (const el of all) {
        if (!el) { out.push(null); continue; }
        const r = el.getBoundingClientRect();
        if (!refs && (r.width < 1 || r.height < 1 || getComputedStyle(el).visibility !== 'visible')) continue;
        const links = new Set(Array.from(el.querySelectorAll('a[href]')).map(a => a.href)), up = el.closest('a[href]');
        const href = el.tagName === 'A' ? el.href : up ? up.href : links.size === 1 ? [...links][0] : '';
        const text = clean(el.innerText || el.getAttribute('aria-label')), tag = el.tagName.toLowerCase(), k = tag + '\n' + text, nth = same.get(k) || 0;
        same.set(k, nth + 1);
        out.push({text, tag, href, nth, plain: !/^(button|a|input)$/.test(tag) && el.getAttribute('role') !== 'button'});
      }
      return out;
    }"""
    _AGAIN = r"""(them, [tag, text, nth]) => {
      const mine = them.filter(e => e.tagName.toLowerCase() === tag && (e.innerText || e.getAttribute('aria-label') || '').trim() === text);
      const el = mine[nth] || null;
      document.querySelectorAll('[data-ab-item]').forEach(e => e.removeAttribute('data-ab-item'));
      if (el) el.setAttribute('data-ab-item', '1');
      return !!el;
    }"""

    # What on this page repeats, for a call whose selector fitted nothing: an app of today has no buttons and links where one expects them, and an agent gave up on the whole list (2026-12-31).
    _LISTS = r"""() => {
      const seen = new Map();
      for (const el of document.querySelectorAll('body *')) {
        if (/^(script|style|option|path|br)$/i.test(el.tagName) || !el.parentElement) continue;
        const cls = Array.from(el.classList), css = el.tagName.toLowerCase() + cls.map(c => '.' + CSS.escape(c)).join('');
        if (!cls.length && !/^(li|tr|article)$/i.test(el.tagName) || seen.has(css)) continue;
        const all = Array.from(document.querySelectorAll(css)).filter(e => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1 && (e.innerText || '').trim(); });
        seen.set(css, null);
        const texts = all.map(e => e.innerText.trim().replace(/\s+/g, ' '));
        if (all.length < 3 || new Set(texts).size < 3) continue;
        const long = texts.reduce((n, t) => n + t.length, 0) / texts.length;
        seen.set(css, {item_selector: css, entries: all.length, first: texts[0].slice(0, 160), weight: Math.min(long, 300) * Math.min(all.length, 50)});
      }
      return Array.from(seen.values()).filter(Boolean).sort((a, b) => b.weight - a.weight).slice(0, 12).map(({weight, ...x}) => x);
    }"""

    async def _list_of(self, page: Any, css: str) -> Any:
        """The entries a selector means, in the frame that has them: any selector a click takes is good here too (button:has-text('Dec'), text=..., an XPath)."""
        for frame in await pages.frames(page):
            if await self._in(frame, css).count():
                return self._in(frame, css)
        return self._in(page.main_frame, css)

    async def _entries(self, page: Any, script: str, css: str, arg: Any) -> Any:
        """The script over all entries; once more when the page was just changing to another one."""
        for last in (False, True):
            try:
                return await (await self._list_of(page, css or "body")).evaluate_all(script, arg)
            except Exception as exc:  # noqa: BLE001
                if last or not any(w in str(exc).lower() for w in ("context was destroyed", "navigat", "cannot find context")):
                    raise
                await pages.quiet(page)

    async def _no_entries(self, page: Any, why: str) -> str:
        there = await pages.ask(page, self._LISTS)
        return why + (" These repeat on the page; call again with the item_selector that stands for one entry: " + json.dumps(there, ensure_ascii=False) if there else
                      " Nothing repeats on the page yet: it may still be loading (wait_for), or the list is further down (scroll_to_load).")

    async def _loaded_to(self, page: Any, css: str, items: list[Any], number: int, in_time: Any) -> tuple[list[Any], bool]:
        """The entries of a list that loads as one scrolls, scrolled on until entry `number` is there; and whether it went to the end of the list."""
        more = True
        while len(items) < number and more and in_time():
            more = bool((await lazy_scroll_to_load(page, max_scrolls=4, pause_seconds=0.4, max_seconds=10)).get("has_more_possible"))
            items = await self._entries(page, self._ITEMS, css, None)
        return items, not more

    async def collect_items(self, refs: list[str] | None = None, item_selector: str = "", mode: str = "detail", max_items: int = 0, start: int = 1, max_seconds: float = 120.0,
                            wait_ms: int = 300, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Every entry of a list (`refs` from get_dom_snapshot, or `item_selector`), and with mode="detail" the whole text behind each: a link is opened beside the list, three at a time,
        anything else is clicked, read and closed again. What could not be read is said, entry by entry."""
        use = str(mode or "detail").strip().lower()
        if use not in {"summary", "detail"}:
            return {"ok": False, "error": f"Unsupported mode {mode!r}; use 'detail' or 'summary'"}
        asked = [m[1].lower() if (m := pages.REF.match(str(r).strip())) else str(r).strip() for r in refs or [] if str(r).strip()]
        css = str(item_selector or "").strip()
        if not asked and not css:
            return {"ok": False, "error": "collect_items requires either refs (e.g. ['e12', 'e18']) or item_selector"}

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=use == "detail")
            async with tab.lock:
                page, list_url, t0 = tab.page, str(tab.page.url or ""), time.perf_counter()
                try:
                    items = await self._entries(page, self._ITEMS, css, asked or None)
                except Exception as exc:  # noqa: BLE001 - not a selector at all
                    if "selector" not in str(exc).lower() and "token" not in str(exc).lower():
                        raise
                    return untrusted_payload({"ok": False, "tab_id": tab.tab_id, "matched": 0, "error": await self._no_entries(page, f"{css!r} is no selector the browser understands.")})
                first, ended = max(1, int(start or 1)), False
                in_time = lambda: time.perf_counter() - t0 < max(2.0, float(max_seconds or 120.0))  # noqa: E731
                if items and not asked and first > 1:       # the list stands at its beginning again once entries of it were opened: it is loaded on to the ones asked for
                    items, ended = await self._loaded_to(page, css, items, first - 1 + max(1, int(max_items or 0)), in_time)
                chosen = list(enumerate(items, start=1))[first - 1:]
                chosen = chosen[:int(max_items)] if max_items and int(max_items) > 0 else chosen
                if not chosen:
                    return untrusted_payload({"ok": False, "tab_id": tab.tab_id, "matched": len(items), "error": (f"The list ends with its entry {len(items)}; there is none from number {first} on." if ended else
                                              f"{len(items)} entries of the list are loaded and number {first} is not among them; it may have more.") if items else
                                              await self._no_entries(page, "No visible items matched item_selector.")})
                records: dict[int, dict[str, Any]] = {}
                by_link: list[tuple[int, dict[str, Any]]] = []
                by_click: list[tuple[int, dict[str, Any]]] = []
                for at, it in chosen:
                    if it is None:
                        records[at] = {"index": at, "ref": asked[at - 1], "ok": False, "error": self._gone(asked[at - 1])}
                        continue
                    records[at] = {"index": at, **({"ref": asked[at - 1]} if asked else {}), "ok": use == "summary", "summary_text": it["text"], **({"href": it["href"]} if it["href"] else {})}
                    if use == "detail":
                        page_of_its_own = it["href"].startswith(("http://", "https://")) and it["href"].split("#")[0] != list_url.split("#")[0]
                        (by_link if page_of_its_own else by_click).append((at, it))
                await self._read_links(tab, agent_id, by_link, records, in_time, max(0.0, wait_ms / 1000))
                await self._read_clicks(tab, agent_id, by_click, records, css, list_url, in_time, max(0.05, wait_ms / 1000))
                for r in records.values():
                    if not r["ok"] and not r.get("error"):
                        r["error"] = "not reached in the time given"
                left = [at for at, r in records.items() if r.get("error") == "not reached in the time given"]
                done, good = [records[at] for at in sorted(records)], sum(1 for r in records.values() if r["ok"])
                more = {"list_url": list_url, "mode": use, "matched": len(items), "count": len(done), "succeeded": good, "failed": len(done) - good}
                out: dict[str, Any] = {"ok": good > 0, "tab_id": tab.tab_id, **more, "stop_reason": "max_seconds" if left else "completed", "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
                                       "data_path": self._write_data_file("collected", {**more, "items": done}),
                                       "data_schema": "dict: {list_url, mode, matched, count, succeeded, failed, items: [{index, ref?, ok, summary_text, href?, detail_mode?, detail_url?, detail_text?, error?}]}; nothing is cut there"}
                if plain := [at for at, r in records.items() if r.get("error") == self._PLAIN]:
                    out.update(ok=True, stop_reason="nothing_behind", note=f"The first three entries did nothing when they were clicked, so the others were not clicked. What stands on all {len(done)} of them was read: it is their summary_text. "
                                                                           f"If there is something behind the others all the same, call again with start={min(plain)}.")
                if left:
                    out["go_on_with"] = {"start": min(left), "note": f"{len(left)} entries were not reached in time, those named here; what of them you need is still missing: call again with start={min(left)}"
                                                                    " (max_items for how many).", "entries": [{"index": at, "summary_text": records[at].get("summary_text", "")} for at in left]}
                if first + len(done) - 1 < len(items):
                    out["not_asked_for"] = len(items) - (first + len(done) - 1)
                if by_click and not asked and _same(str(page.url or ""), list_url) and (now := len(await self._entries(page, self._ITEMS, css, None))) < len(items):
                    out["list_now"] = {"entries": now, "note": f"Opening the entries brought the page back to the beginning of its list: {now} of the {len(items)} stand there now. Every entry counted once and keeps its number;"
                                                               " with start= the list is loaded on again by itself."}
                if bad := [{"index": r["index"], "error": r["error"]} for r in done if not r["ok"] and r["index"] not in left]:
                    out["not_read"] = [b for b in bad if b["index"] not in plain]
                if len(json.dumps(done, ensure_ascii=False)) <= INLINE:
                    out["items"] = done
                else:
                    out["sample"] = done[:2]                   # whole: the first 240 characters of a page are its menu, and who takes the text apart has to see how it is laid out
                    out["note"] = " ".join(filter(None, (out.get("note"), "Only the first two are told here, each as it stands in the file; all of them are in data_path.")))
                return untrusted_payload(out)

        return await self._audit_run("collect_items", _go, agent_id=agent_id, tab_id=tab_id, method="batch_dom")

    async def _read_links(self, tab: ManagedTab, agent_id: str, todo: list[tuple[int, dict[str, Any]]], records: dict[int, dict[str, Any]], in_time: Any, settle: float) -> None:
        """Entries that are links: each opened in a tab beside the list, which stays as it is."""
        line = iter(todo)

        async def reader() -> None:
            beside = self.manager.tabs.register(await self.manager.context.new_page(), owner_agent_id=agent_id or "shared")
            self.manager._attach_page_listeners(beside)
            try:
                for at, it in line:
                    if not in_time():
                        return
                    try:
                        resp = await pages.goto(beside.page, it["href"], wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                        said, url = await pages.settled(beside.page, ARRIVES, settle, whole=True), str(beside.page.url or "")
                        status = getattr(resp, "status", None) if resp is not None else None
                        self.manager.record_url(agent_id, it["href"], read=True)
                        self.manager.record_url(agent_id, url, read=True)
                        records[at].update(ok=not (status and status >= 400), detail_mode="page", detail_url=url, detail_text=said, **({"error": f"the site answered with the error {status}"} if status and status >= 400 else {}))
                    except Exception as exc:  # noqa: BLE001
                        records[at]["error"] = f"{type(exc).__name__}: {exc}"
            finally:
                try:
                    await beside.page.close()
                except Exception:  # noqa: BLE001
                    pass
                self.manager.tabs.remove(beside.tab_id)

        await asyncio.gather(*(reader() for _ in range(min(3, len(todo)))))

    _PLAIN = "not clicked: the first three of the list had nothing behind them"

    async def _read_clicks(self, tab: ManagedTab, agent_id: str, todo: list[tuple[int, dict[str, Any]]], records: dict[int, dict[str, Any]], css: str, list_url: str, in_time: Any, settle: float) -> None:
        """Entries without an address: each is clicked, what comes up is read, and the list is brought back. An entry is found again by its own words, never by its place."""
        page, still = tab.page, 0
        for nth, (at, it) in enumerate(todo):
            if not in_time():
                return
            if still == nth == 3:                              # a hundred quotes were clicked one by one for two minutes, and none had anything behind it (2027-01-01)
                for rest, _ in todo[nth:]:
                    records[rest]["error"] = self._PLAIN
                return
            rec = records[at]
            try:
                if not _same(str(page.url or ""), list_url):
                    await pages.goto(page, list_url, wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                    await pages.quiet(page)
                again, more = [it["tag"], it["text"], it["nth"]], True
                there = await self._entries(page, self._AGAIN, css or it["tag"], again)
                if not there:
                    await pages.quiet(page)
                    there = await self._entries(page, self._AGAIN, css or it["tag"], again)
                while not there and more and in_time():        # a list that loads as one scrolls begins from the top again when one comes back to it: down to where the entry was
                    more = bool((await lazy_scroll_to_load(page, max_scrolls=4, pause_seconds=0.4, max_seconds=10)).get("has_more_possible"))
                    there = await self._entries(page, self._AGAIN, css or it["tag"], again)
                if not there:
                    rec["error"] = "not reached in the time given" if more else "it is not in the list any more after the entry before it was opened"
                    continue
                if (not it["plain"] or len(it["text"]) <= 80) and (reason := requires_confirmation(it["text"])):
                    rec.update(skipped_sensitive=True, error=reason)
                    continue
                before = (await pages.text(page)).strip()
                loc = (await self._list_of(page, '[data-ab-item="1"]')).first
                await loc.evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})", timeout=4000)
                boxes = len(await detect_modals(page))
                did = await self._doing(tab, agent_id, lambda: self._press(page, loc, min(self.manager.config.action_timeout_ms, 5000)), most=2.0 + settle)
                if did.get("new_tab", {}).get("tab_id"):
                    other = self.manager.tabs.get(did["new_tab"]["tab_id"])
                    rec.update(ok=True, detail_mode="new_tab", detail_url=str(other.page.url or ""), detail_text=await pages.settled(other.page, ARRIVES, settle, whole=True))
                    await other.page.close()
                    self.manager.tabs.remove(other.tab_id)
                    self.manager.tabs._set_active(tab.tab_id, agent_id)
                    continue
                now = await pages.settled(page, ARRIVES, settle, whole=bool(did["changes"].get("url_changed")))
                if not did["verified"] or now == before and not did["changes"].get("url_changed"):
                    rec["error"] = "clicking it changed nothing on the page"
                    still += 1
                    continue
                if len(await detect_modals(page)) > boxes:
                    said = str(await page.evaluate("""() => { const m = Array.from(document.querySelectorAll('[role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog[open]')).filter(e => { const r = e.getBoundingClientRect(); return r.width >= 80 && r.height >= 60; }).pop(); return m ? m.innerText : ''; }""") or "").strip()
                    rec.update(ok=True, detail_mode="modal", detail_url=str(page.url or ""), detail_text=said or now)
                    await page.keyboard.press("Escape")
                    await asyncio.sleep(0.2)
                    if len(await detect_modals(page)) > boxes:                  # it does not go away with Escape: the list is loaded anew
                        await pages.goto(page, list_url, wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                        await pages.quiet(page)
                    continue
                moved = bool(did["changes"].get("url_changed"))
                url = str(page.url or "")
                self.manager.record_url(agent_id, url, read=True)
                rec.update(ok=True, detail_mode="page" if moved else "inline", detail_url=url, detail_text=now)
                if moved:
                    await page.go_back(wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                    await pages.quiet(page)
            except Exception as exc:  # noqa: BLE001
                rec["error"] = f"{type(exc).__name__}: {exc}"

    async def get_page_html(self, max_chars: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, **self._whole("html", "html", str(await tab.page.content() or ""), self._most(max_chars), {"url": str(tab.page.url or "")})})

        return await self._audit_run("get_page_html", _go, agent_id=agent_id, tab_id=tab_id, method="dom")

    async def read_page(self, url: str, picture: bool = False, max_seconds: float = 25.0) -> dict[str, Any]:
        """For the platform itself: a page read once, in a tab of its own that is gone afterwards: opened, scrolled to its end, its whole source, and a picture of its beginning if asked for."""
        ok, err = is_allowed_url(url)
        if not ok:
            return {"ok": False, "error": err}
        mine = f"read_page:{uuid.uuid4().hex[:8]}"
        self.manager.acquire_job(mine)

        async def _go() -> dict[str, Any]:
            await self.manager.ensure_started()
            tab = self.manager.tabs.register(await self.manager.context.new_page(), owner_agent_id=mine)
            self.manager._attach_page_listeners(tab)
            page = tab.page
            resp = await pages.goto(page, address(url), wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
            await pages.quiet(page)
            shot = base64.b64encode(await page.screenshot(type="png")).decode("ascii") if picture else ""
            scrolled = await lazy_scroll_to_load(page, pause_seconds=0.25, max_seconds=max_seconds)
            return {"ok": True, "url": str(page.url or ""), "title": await page.title(), "status": getattr(resp, "status", None) if resp is not None else None, "html": await page.content(),
                    "to_its_end": not scrolled.get("has_more_possible"), **({"picture": shot} if shot else {})}

        try:
            return await self._audit_run("read_page", _go, agent_id=mine, method="playwright")
        finally:
            await self.manager.release_job(mine)

    async def _all(self, kind: str, script: str, limit: int, tab_id: str, agent_id: str) -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            found = await pages.ask(tab.page, script) or []
            shown = found[:int(limit)] if limit and int(limit) > 0 else found
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, "count": len(shown), "total": len(found), kind: shown,
                                      **({"note": f"{len(found) - len(shown)} more: ask with a larger limit, or read data_path.", "data_path": self._write_data_file(kind, {"url": str(tab.page.url or ""), kind: found})} if len(shown) < len(found) else {})})
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_links(self, limit: int = 200, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        js = """() => { const seen = new Set(), out = []; for (const a of document.querySelectorAll('a[href]')) { const text = (a.innerText || a.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim(), k = text + '\\n' + a.href; if (seen.has(k)) continue; seen.add(k); out.push({text, href: a.href}); } return out; }"""
        return await self._all("links", js, limit, tab_id, agent_id)

    async def get_buttons(self, limit: int = 200, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        js = """() => Array.from(document.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"]')).filter(b => { const r = b.getBoundingClientRect(); return r.width >= 1 && r.height >= 1; }).map(b => ({
          text: (b.innerText || b.value || b.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim(), id: b.id || '', name: b.getAttribute('name') || '', disabled: !!b.disabled}))"""
        return await self._all("buttons", js, limit, tab_id, agent_id)

    async def get_forms(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        js = """() => Array.from(document.querySelectorAll('form')).map((f, i) => ({
          index: i, id: f.id || '', action: f.getAttribute('action') || '', method: (f.getAttribute('method') || 'get').toUpperCase(),
          fields: Array.from(f.querySelectorAll('input, select, textarea')).map(el => ({
            tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || '', name: el.getAttribute('name') || '', id: el.id || '',
            label: el.labels && el.labels.length ? el.labels[0].innerText.replace(/\\s+/g, ' ').trim() : '', placeholder: el.getAttribute('placeholder') || '', required: !!el.required}))}))"""
        return await self._all("forms", js, 0, tab_id, agent_id)

    async def get_page_metadata(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        js = """() => {
          const meta = {};
          for (const m of document.querySelectorAll('meta[name], meta[property]')) { const k = m.getAttribute('name') || m.getAttribute('property'); if (k) meta[k] = m.getAttribute('content') || ''; }
          const canonical = document.querySelector('link[rel="canonical"]');
          return {url: location.href, title: document.title, lang: document.documentElement.lang || '', canonical: canonical ? canonical.href : '', meta};
        }"""
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, **(await pages.ask(tab.page, js) or {})})
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    # ------------------------------------------------------------------ Visual Capabilities (On Demand Only)
    async def screenshot(self, full_page: bool = False, return_base64: bool = False, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            self.manager.config.ensure_dirs()
            out_path = self.manager.config.screenshot_dir / f"{tab.tab_id}_{int(time.time() * 1000)}.png"
            data = await tab.page.screenshot(path=str(out_path), full_page=bool(full_page), type="png")
            res: dict[str, Any] = {"ok": True, "tab_id": tab.tab_id, "path": str(out_path), "bytes": len(data)}
            if return_base64:
                res["base64_png"] = base64.b64encode(data).decode("ascii")
            return res

        return await self._audit_run("screenshot", _go, agent_id=agent_id, tab_id=tab_id, method="vision")

    async def screenshot_element(self, selector: str, return_base64: bool = False, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            self.manager.config.ensure_dirs()
            out_path = self.manager.config.screenshot_dir / f"{tab.tab_id}_el_{int(time.time() * 1000)}.png"
            data = await (await self._locate_best(tab.page, selector)).screenshot(path=str(out_path), type="png", timeout=self.manager.config.action_timeout_ms)
            res: dict[str, Any] = {"ok": True, "tab_id": tab.tab_id, "selector": selector, "path": str(out_path), "bytes": len(data)}
            if return_base64:
                res["base64_png"] = base64.b64encode(data).decode("ascii")
            return res

        return await self._audit_run("screenshot_element", _go, agent_id=agent_id, tab_id=tab_id, method="vision")

    async def get_viewport(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            dims = await tab.page.evaluate("() => ({width: window.innerWidth, height: window.innerHeight, dpr: window.devicePixelRatio, scrollX: window.scrollX, scrollY: window.scrollY})")
            return {"ok": True, "tab_id": tab.tab_id, **(dims or {})}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def set_viewport(self, width: int = 0, height: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """The page as it looks on a screen of this size; without a size it has that of its window again."""
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                if tab.cdp is None:
                    tab.cdp = await tab.page.context.new_cdp_session(tab.page)       # the size lasts as long as this stands
                if width and height:
                    await tab.cdp.send("Emulation.setDeviceMetricsOverride", {"width": int(width), "height": int(height), "deviceScaleFactor": 0, "mobile": False})
                else:
                    await tab.cdp.send("Emulation.clearDeviceMetricsOverride")
            return await self.get_viewport(tab_id=tab.tab_id, agent_id=agent_id)
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_console(self, only_errors: bool = False, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            said = [m for m in tab.telemetry.messages if not only_errors or m["type"] in {"error", "page error", "not loaded"}]
            return {"ok": True, "tab_id": tab.tab_id, "count": len(said), "messages": said}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def scroll_into_view(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})", timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector}

        return await self._audit_run("scroll_into_view", _go, agent_id=agent_id, tab_id=tab_id)

    # ------------------------------------------------------------------ Network Capabilities
    async def monitor_requests(self, url_contains: str = "", limit: int = 50, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            items = tab.telemetry.list_requests(url_contains=url_contains, limit=int(limit or 50))
            return {"ok": True, "tab_id": tab.tab_id, "count": len(items), "requests": items}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def monitor_responses(self, url_contains: str = "", status: int | None = None, limit: int = 50, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            items = tab.telemetry.list_responses(url_contains=url_contains, status=status, limit=int(limit or 50))
            return {"ok": True, "tab_id": tab.tab_id, "count": len(items), "responses": items}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_request_details(self, request_id: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            item = tab.telemetry.get_request(request_id)
            if item is None:
                return {"ok": False, "error": f"Unknown request_id: {request_id}"}
            return {"ok": True, "tab_id": tab.tab_id, "request": item}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_response_details(self, response_id: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            item = tab.telemetry.get_response(response_id)
            if item is None:
                return {"ok": False, "error": f"Unknown response_id: {response_id}"}
            return {"ok": True, "tab_id": tab.tab_id, "response": item}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    # ------------------------------------------------------------------ File Operations
    async def upload_file(self, selector: str, file_path: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        path = Path(file_path).expanduser()
        if not path.is_file():
            return {"ok": False, "error": f"File not found: {path}"}

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._locate_best(tab.page, selector)
                await loc.set_input_files(str(path), timeout=self.manager.config.action_timeout_ms)
                there = await loc.evaluate("el => Array.from(el.files || []).map(f => f.name)")
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "file": str(path), "verified": path.name in there}

        return await self._audit_run("upload_file", _go, agent_id=agent_id, tab_id=tab_id)

    async def download_file(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            self.manager.config.ensure_dirs()
            async with tab.lock:
                loc, had = await self._locate_best(tab.page, selector), len(tab.downloads)
                await loc.click(timeout=self.manager.config.action_timeout_ms)
                loop = asyncio.get_running_loop()
                begin = loop.time() + self.manager.config.nav_timeout_ms / 1000
                while len(tab.downloads) == had and loop.time() < begin:                 # the listener of the tab saves it, once
                    await asyncio.sleep(0.05)
                if len(tab.downloads) == had:
                    return {"ok": False, "tab_id": tab.tab_id, "error": "The click started no download."}
                entry, until = tab.downloads[-1], loop.time() + 120
                while entry["status"] == "in_progress" and loop.time() < until:
                    await asyncio.sleep(0.05)
                if entry["status"] == "in_progress":
                    return {"ok": True, "tab_id": tab.tab_id, "download": entry, "verified": False, "note": "It is still coming in; browser_get_downloads tells when it is there."}
                done = entry["status"] == "completed"
                return {"ok": done, "tab_id": tab.tab_id, "download": entry, "verified": done, **({} if done else {"error": str(entry.get("error") or "The download did not come to its end.")})}

        return await self._audit_run("download_file", _go, agent_id=agent_id, tab_id=tab_id)

    async def get_downloads(self, limit: int = 50) -> dict[str, Any]:
        items = self.manager.downloads.list_downloads(limit=int(limit or 50))
        return {"ok": True, "download_dir": str(self.manager.config.download_dir), "count": len(items), "downloads": items}

    # ------------------------------------------------------------------ Browser State (Redacted by Default)
    async def get_cookies(self, urls: list[str] | None = None) -> dict[str, Any]:
        try:
            await self.manager.ensure_started()
            raw = await self.manager.context.cookies(urls or None)
            redacted = redact_cookies(raw)
            return {"ok": True, "redacted": True, "count": len(redacted), "cookies": redacted}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_storage_state(self) -> dict[str, Any]:
        try:
            await self.manager.ensure_started()
            state = await self.manager.context.storage_state()
            return {"ok": True, **redact_storage_state(state)}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_storage_metadata(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Return strictly non-sensitive storage counts & key/database names (never raw values/tokens)."""
        js = """async () => {
          const ls_keys = [];
          for (let i = 0; i < localStorage.length; i++) ls_keys.push(localStorage.key(i));
          const ss_keys = [];
          for (let i = 0; i < sessionStorage.length; i++) ss_keys.push(sessionStorage.key(i));
          let idb_names = [];
          try {
            if (indexedDB.databases) idb_names = (await indexedDB.databases()).map(d => d.name || '').filter(Boolean);
          } catch (e) {}
          return {
            origin: location.origin,
            local_storage_count: localStorage.length,
            local_storage_keys: ls_keys,
            session_storage_count: sessionStorage.length,
            session_storage_keys: ss_keys,
            indexed_db_databases: idb_names,
          };
        }"""
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            meta = await tab.page.evaluate(js)
            cookie_count = len(await self.manager.context.cookies([str(tab.page.url or "")])) if str(tab.page.url or "").startswith(("http://", "https://")) else 0
            return {"ok": True, "tab_id": tab.tab_id, "redacted": True, "cookie_count": cookie_count, **(meta or {})}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_permissions(self, origin: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        names = ["geolocation", "notifications", "clipboard-read", "camera", "microphone"]
        js = """async (names) => {
          const out = {};
          for (const n of names) {
            try { out[n] = (await navigator.permissions.query({name: n})).state; }
            catch (e) { out[n] = 'unavailable'; }
          }
          return out;
        }"""
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            perms = await tab.page.evaluate(js, names)
            return {"ok": True, "tab_id": tab.tab_id, "origin": origin or str(tab.page.url or ""), "permissions": perms or {}}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_local_storage(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        js = """() => {
          const out = {};
          for (let i = 0; i < localStorage.length; i++) {
            const k = localStorage.key(i);
            if (k !== null) out[k] = localStorage.getItem(k);
          }
          return out;
        }"""
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            raw = await tab.page.evaluate(js)
            return {"ok": True, "tab_id": tab.tab_id, "redacted": True, "local_storage": redact_kv_map(raw if isinstance(raw, dict) else {})}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    # ------------------------------------------------------------------ Zero-Knowledge Credential Vault (LLM never sees secrets)
    async def list_credentials(self, domain: str = "") -> dict[str, Any]:
        """Return ONLY redacted credential metadata (domain, label, masked username, has_totp)."""
        from agentoodle.ai_browser.credential_vault import get_credential_vault

        vault = get_credential_vault()
        items = vault.list_metadata(domain=domain)
        return {"ok": True, "count": len(items), "credentials": items, "vault": vault.status()}

    async def fill_credential(
        self,
        credential_id: str,
        username_selector: str = "",
        password_selector: str = "",
        totp_selector: str = "",
        submit: bool = False,
        tab_id: str = "",
        agent_id: str = "",
    ) -> dict[str, Any]:
        """Decrypt and inject a saved login directly into Chrome DOM (strict origin-binding; zero secrets returned to LLM)."""
        from agentoodle.ai_browser.credential_vault import domain_matches, generate_totp, get_credential_vault

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            cred = get_credential_vault().resolve(credential_id)
            if cred is None:
                return {"ok": False, "error": f"Unknown credential_id: {credential_id}"}
            current_url = str(tab.page.url or "")
            if not domain_matches(current_url, cred.domain):
                return {
                    "ok": False,
                    "blocked_origin_mismatch": True,
                    "tab_id": tab.tab_id,
                    "error": (
                        f"Refused to fill credential for {cred.domain!r} into {current_url!r} "
                        "(strict HTTPS origin-binding mismatch — protects against phishing/prompt injection)."
                    ),
                }
            filled_user = False
            filled_pass = False
            filled_totp = False
            async with tab.lock:
                # Username / email / phone input
                user_sel = username_selector or 'input[autocomplete="username"], input[type="email"], input[name*="email" i], input[name*="user" i], input[type="tel"]'
                try:
                    uloc = await self._locate_best(tab.page, user_sel)
                    if await uloc.count() > 0:
                        await uloc.fill(cred.username, timeout=4000)
                        filled_user = True
                except Exception:
                    pass
                # Password input
                pass_sel = password_selector or 'input[type="password"]'
                try:
                    ploc = await self._locate_best(tab.page, pass_sel)
                    if await ploc.count() > 0:
                        await ploc.fill(cred.password, timeout=4000)
                        filled_pass = True
                except Exception:
                    pass
                # Optional RFC 6238 TOTP input (generated strictly in host memory)
                if cred.totp_secret:
                    t_sel = totp_selector or 'input[autocomplete="one-time-code"], input[name*="otp" i], input[name*="totp" i], input[name*="2fa" i]'
                    try:
                        tloc = await self._locate_best(tab.page, t_sel)
                        if await tloc.count() > 0:
                            await tloc.fill(generate_totp(cred.totp_secret), timeout=4000)
                            filled_totp = True
                    except Exception:
                        pass
                if submit and (filled_pass or filled_totp or filled_user):
                    await tab.page.keyboard.press("Enter")
                user_needed = await self._check_user_input_needed(tab.page) if submit else None
                return {
                    "ok": bool(filled_user or filled_pass or filled_totp),
                    "tab_id": tab.tab_id,
                    "credential_id": cred.credential_id,
                    "domain": cred.domain,
                    "source": cred.source,
                    "filled_username": filled_user,
                    "filled_password": filled_pass,
                    "filled_totp": filled_totp,
                    "submitted": bool(submit),
                    "secrets_exposed": False,
                    **({"user_input_needed": user_needed} if user_needed else {}),
                }

        return await self._audit_run("fill_credential", _go, agent_id=agent_id, tab_id=tab_id, method="zero_knowledge_vault")

    # ------------------------------------------------------------------ Lifecycle / Health / Monitor / Handover
    async def handover_to_user(
        self,
        reason: str = "Manual login, signup, OTP, or CAPTCHA needed",
        tab_id: str = "",
        agent_id: str = "",
        wait_for_takeover: bool = False,
        timeout_seconds: int = 600,
    ) -> dict[str, Any]:
        """Hand control of the visible Chrome AI Browser to the user and keep it open across job completion."""
        return await self._audit_run(
            "handover_to_user",
            lambda: self.manager.handover_to_user(
                reason,
                tab_id=tab_id,
                waiting_agent_id=agent_id,
                wait_for_takeover=wait_for_takeover,
                timeout_seconds=timeout_seconds,
            ),
            agent_id=agent_id,
            tab_id=tab_id,
            method="user_handover",
        )

    async def release_user_hold(self, close_when_idle: bool = True, agent_id: str = "") -> dict[str, Any]:
        """Release the user hold once manual input is finished (closes Chrome only if no active jobs remain)."""
        return await self._audit_run(
            "release_user_hold",
            lambda: self.manager.release_user_hold(close_when_idle=close_when_idle),
            agent_id=agent_id,
            method="user_handover",
        )

    async def get_health(self) -> dict[str, Any]:
        return {"ok": True, **self.manager.health()}

    async def get_browser_status(self) -> dict[str, Any]:
        return {"ok": True, **self.manager.monitor(recent_limit=20)}
