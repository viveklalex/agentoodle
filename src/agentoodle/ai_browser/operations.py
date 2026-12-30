"""All 45 AI Browser operations implementing the MCP tool contract with ownership, locking, and secret redaction."""
from __future__ import annotations

import base64
import time
from pathlib import Path
from typing import Any

from agentoodle.ai_browser.manager import BrowserManager
from agentoodle.ai_browser.security import (
    is_allowed_url,
    redact_cookies,
    redact_kv_map,
    redact_storage_state,
    requires_confirmation,
    untrusted_payload,
)
from agentoodle.ai_browser.sessions import ManagedTab, TabAccessDenied


class AIBrowserOperations:
    """Async implementation of every AI Browser capability backed by one ``BrowserManager``."""

    def __init__(self, manager: BrowserManager) -> None:
        self.manager = manager

    async def _tab(self, tab_id: str = "", agent_id: str = "", *, mutate: bool = False) -> ManagedTab:
        await self.manager.ensure_started()
        self.manager.sync_tabs()
        if not self.manager.tabs.list_tabs():
            page = await self.manager.context.new_page()
            tab = self.manager.tabs.register(page, owner_agent_id=agent_id or "shared", make_active=True)
            self.manager._attach_page_listeners(tab)
            return tab
        tab = self.manager.tabs.require_tab(tab_id, agent_id=agent_id, mutate=mutate)
        if mutate:
            self.manager.tabs.claim_if_shared(tab, agent_id)
        return tab

    def _err(self, exc: Exception) -> dict[str, Any]:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------------ Navigation
    async def navigate(self, url: str, tab_id: str = "", agent_id: str = "", wait_until: str = "domcontentloaded") -> dict[str, Any]:
        ok, err = is_allowed_url(url)
        if not ok:
            return {"ok": False, "error": err}
        norm = url.strip() if (url.strip().startswith(("http://", "https://", "about:"))) else f"https://{url.strip()}"
        mode = wait_until if wait_until in {"load", "domcontentloaded", "networkidle", "commit"} else "domcontentloaded"
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                resp = await tab.page.goto(norm, wait_until=mode, timeout=self.manager.config.nav_timeout_ms)
                self.manager.save_tabs()
                return {
                    "ok": True,
                    "tab_id": tab.tab_id,
                    "url": str(tab.page.url or norm),
                    "title": await tab.page.title(),
                    "status": getattr(resp, "status", None) if resp is not None else None,
                }
        except (TabAccessDenied, LookupError, Exception) as exc:  # noqa: BLE001
            return self._err(exc)

    async def go_back(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await tab.page.go_back(wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                self.manager.save_tabs()
                return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or ""), "title": await tab.page.title()}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def go_forward(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await tab.page.go_forward(wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                self.manager.save_tabs()
                return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or ""), "title": await tab.page.title()}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def reload(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                resp = await tab.page.reload(wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                return {
                    "ok": True,
                    "tab_id": tab.tab_id,
                    "url": str(tab.page.url or ""),
                    "title": await tab.page.title(),
                    "status": getattr(resp, "status", None) if resp is not None else None,
                }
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

    # ------------------------------------------------------------------ Tab Management
    async def get_tabs(self) -> dict[str, Any]:
        try:
            await self.manager.ensure_started()
            self.manager.sync_tabs()
            tabs = self.manager.tabs.list_tabs()
            return {"ok": True, "count": len(tabs), "tabs": tabs}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def new_tab(self, url: str = "about:blank", agent_id: str = "") -> dict[str, Any]:
        if url and url != "about:blank":
            ok, err = is_allowed_url(url)
            if not ok:
                return {"ok": False, "error": err}
        try:
            await self.manager.ensure_started()
            page = await self.manager.context.new_page()
            tab = self.manager.tabs.register(page, owner_agent_id=agent_id or "shared", make_active=True)
            self.manager._attach_page_listeners(tab)
            if url and url != "about:blank":
                norm = url.strip() if url.strip().startswith(("http://", "https://")) else f"https://{url.strip()}"
                async with tab.lock:
                    await page.goto(norm, wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
            self.manager.save_tabs()
            return {"ok": True, "tab_id": tab.tab_id, "owner_agent_id": tab.owner_agent_id, "url": str(page.url or "")}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def switch_tab(self, tab_id: str, agent_id: str = "") -> dict[str, Any]:
        try:
            await self.manager.ensure_started()
            self.manager.sync_tabs()
            tab = self.manager.tabs.switch(tab_id, agent_id=agent_id)
            try:
                await tab.page.bring_to_front()
            except Exception:
                pass
            return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or "")}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def close_tab(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            closed_id = tab.tab_id
            async with tab.lock:
                await tab.page.close()
            self.manager.tabs.remove(closed_id)
            self.manager.save_tabs()
            return {"ok": True, "closed_tab_id": closed_id}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def duplicate_tab(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            src = await self._tab(tab_id, agent_id, mutate=False)
            url = str(src.page.url or "about:blank")
            return await self.new_tab(url=url, agent_id=agent_id)
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    # ------------------------------------------------------------------ Page Interaction
    def _locate(self, page: Any, selector: str) -> Any:
        raw = str(selector or "").strip()
        if raw.startswith("text="):
            return page.get_by_text(raw[5:], exact=False).first
        if raw.startswith("role="):
            return page.locator(raw).first
        return page.locator(raw).first

    async def _locate_best(self, page: Any, selector: str, *, prefer_visible: bool = True) -> Any:
        """Prefer a visible match when duplicate DOM nodes exist (e.g. collapsed nav/search boxes on Wikipedia)."""
        raw = str(selector or "").strip()
        base = page.get_by_text(raw[5:], exact=False) if raw.startswith("text=") else page.locator(raw)
        if prefer_visible:
            try:
                vis = base.and_(page.locator("visible=true"))
                if await vis.count() > 0:
                    return vis.first
            except Exception:
                pass
        return base.first

    async def click(self, selector: str, tab_id: str = "", agent_id: str = "", confirm_sensitive: bool = False) -> dict[str, Any]:
        if not confirm_sensitive:
            reason = requires_confirmation(selector)
            if reason:
                return {"ok": False, "requires_confirmation": True, "error": reason}
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._locate_best(tab.page, selector, prefer_visible=True)
                if not confirm_sensitive:
                    try:
                        txt = (await loc.inner_text(timeout=1500)) or ""
                        reason = requires_confirmation(txt)
                        if reason:
                            return {"ok": False, "requires_confirmation": True, "error": reason}
                    except Exception:
                        pass
                await loc.click(timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "url": str(tab.page.url or "")}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def double_click(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).dblclick(timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def fill(self, selector: str, value: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).fill(value, timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def type_text(self, selector: str, text: str, delay_ms: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).press_sequentially(
                    text, delay=max(0, min(int(delay_ms or 0), 250)), timeout=self.manager.config.action_timeout_ms
                )
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def press_key(self, key: str, selector: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                if selector:
                    await (await self._locate_best(tab.page, selector)).press(key, timeout=self.manager.config.action_timeout_ms)
                else:
                    await tab.page.keyboard.press(key)
                return {"ok": True, "tab_id": tab.tab_id, "key": key}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def select_option(self, selector: str, value: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                chosen = await (await self._locate_best(tab.page, selector)).select_option(value, timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "selected": chosen}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def check(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).check(timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "checked": True}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def uncheck(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).uncheck(timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "checked": False}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def hover(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).hover(timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def scroll(self, direction: str = "down", amount: int = 600, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        amt = max(50, min(int(amount or 600), 5000))
        d = str(direction or "down").strip().lower()
        dx, dy = (0, amt)
        if d == "up":
            dx, dy = (0, -amt)
        elif d == "left":
            dx, dy = (-amt, 0)
        elif d == "right":
            dx, dy = (amt, 0)
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await tab.page.mouse.wheel(dx, dy)
                return {"ok": True, "tab_id": tab.tab_id, "direction": d, "amount": amt}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    # ------------------------------------------------------------------ Page Understanding
    async def get_dom_snapshot(self, max_nodes: int = 150, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        cap = max(10, min(int(max_nodes or 150), 500))
        js = """(maxNodes) => {
          const sel = 'a,button,input:not([type="hidden"]),select,textarea,h1,h2,h3,[role="button"],[role="link"],[role="tab"],[role="textbox"]';
          const out = [];
          for (const el of document.querySelectorAll(sel)) {
            if (out.length >= maxNodes) break;
            const r = el.getBoundingClientRect();
            const st = getComputedStyle(el);
            if (r.width === 0 || r.height === 0 || st.display === 'none' || st.visibility === 'hidden') continue;
            out.push({
              tag: el.tagName.toLowerCase(),
              role: el.getAttribute('role') || '',
              id: el.id || '',
              name: el.getAttribute('name') || '',
              type: el.getAttribute('type') || '',
              text: (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
              href: el.tagName === 'A' ? (el.getAttribute('href') || '') : '',
            });
          }
          return {url: location.href, title: document.title, nodes: out};
        }"""
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            data = await tab.page.evaluate(js, cap)
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, **(data or {})})
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_accessibility_tree(self, selector: str = "body", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            aria = await self._locate(tab.page, selector or "body").aria_snapshot()
            cap = self.manager.config.max_text_chars
            return untrusted_payload({
                "ok": True,
                "tab_id": tab.tab_id,
                "url": str(tab.page.url or ""),
                "accessibility_tree": str(aria or "")[:cap],
                "truncated": len(str(aria or "")) > cap,
            })
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_visible_text(self, max_chars: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        cap = min(int(max_chars or self.manager.config.max_text_chars), 100000)
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            txt = await tab.page.evaluate("() => (document.body ? document.body.innerText : '')")
            s = str(txt or "")
            return untrusted_payload({
                "ok": True,
                "tab_id": tab.tab_id,
                "url": str(tab.page.url or ""),
                "text": s[:cap],
                "truncated": len(s) > cap,
                "total_chars": len(s),
            })
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_page_html(self, max_chars: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        cap = min(int(max_chars or self.manager.config.max_text_chars), 200000)
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            html = str(await tab.page.content() or "")
            return untrusted_payload({
                "ok": True,
                "tab_id": tab.tab_id,
                "url": str(tab.page.url or ""),
                "html": html[:cap],
                "truncated": len(html) > cap,
                "total_chars": len(html),
            })
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_links(self, limit: int = 100, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        cap = max(1, min(int(limit or 100), 500))
        js = """(cap) => Array.from(document.querySelectorAll('a[href]')).slice(0, cap).map(a => ({
          text: (a.innerText || a.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
          href: a.href
        }))"""
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            links = await tab.page.evaluate(js, cap)
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, "count": len(links or []), "links": links or []})
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_buttons(self, limit: int = 100, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        cap = max(1, min(int(limit or 100), 300))
        js = """(cap) => Array.from(document.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"]')).slice(0, cap).map(b => ({
          text: (b.innerText || b.value || b.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().slice(0, 120),
          id: b.id || '',
          name: b.getAttribute('name') || '',
          disabled: !!b.disabled
        }))"""
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            buttons = await tab.page.evaluate(js, cap)
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, "count": len(buttons or []), "buttons": buttons or []})
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_forms(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        js = """() => Array.from(document.querySelectorAll('form')).slice(0, 30).map((f, i) => ({
          index: i,
          id: f.id || '',
          action: f.getAttribute('action') || '',
          method: (f.getAttribute('method') || 'get').toUpperCase(),
          fields: Array.from(f.querySelectorAll('input, select, textarea')).slice(0, 50).map(el => ({
            tag: el.tagName.toLowerCase(),
            type: el.getAttribute('type') || '',
            name: el.getAttribute('name') || '',
            id: el.id || '',
            placeholder: el.getAttribute('placeholder') || '',
            required: !!el.required
          }))
        }))"""
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            forms = await tab.page.evaluate(js)
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, "count": len(forms or []), "forms": forms or []})
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_page_metadata(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        js = """() => {
          const meta = {};
          for (const m of document.querySelectorAll('meta[name], meta[property]')) {
            const k = m.getAttribute('name') || m.getAttribute('property');
            if (k && Object.keys(meta).length < 60) meta[k] = (m.getAttribute('content') || '').slice(0, 300);
          }
          const canonical = document.querySelector('link[rel="canonical"]');
          return {
            url: location.href,
            title: document.title,
            lang: document.documentElement.lang || '',
            canonical: canonical ? canonical.href : '',
            meta
          };
        }"""
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            info = await tab.page.evaluate(js)
            return untrusted_payload({"ok": True, "tab_id": tab.tab_id, **(info or {})})
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    # ------------------------------------------------------------------ Visual Capabilities
    async def screenshot(self, full_page: bool = False, return_base64: bool = False, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            self.manager.config.ensure_dirs()
            out_path = self.manager.config.screenshot_dir / f"{tab.tab_id}_{int(time.time() * 1000)}.png"
            data = await tab.page.screenshot(path=str(out_path), full_page=bool(full_page), type="png")
            res: dict[str, Any] = {"ok": True, "tab_id": tab.tab_id, "path": str(out_path), "bytes": len(data)}
            if return_base64:
                res["base64_png"] = base64.b64encode(data).decode("ascii")
            return res
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def screenshot_element(self, selector: str, return_base64: bool = False, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            self.manager.config.ensure_dirs()
            out_path = self.manager.config.screenshot_dir / f"{tab.tab_id}_el_{int(time.time() * 1000)}.png"
            data = await (await self._locate_best(tab.page, selector)).screenshot(path=str(out_path), type="png", timeout=self.manager.config.action_timeout_ms)
            res: dict[str, Any] = {"ok": True, "tab_id": tab.tab_id, "selector": selector, "path": str(out_path), "bytes": len(data)}
            if return_base64:
                res["base64_png"] = base64.b64encode(data).decode("ascii")
            return res
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def get_viewport(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            dims = await tab.page.evaluate("() => ({width: window.innerWidth, height: window.innerHeight, dpr: window.devicePixelRatio, scrollX: window.scrollX, scrollY: window.scrollY})")
            return {"ok": True, "tab_id": tab.tab_id, **(dims or {})}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def scroll_into_view(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).scroll_into_view_if_needed(timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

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
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await self._locate(tab.page, selector).set_input_files(str(path), timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "file": str(path)}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    async def download_file(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            self.manager.config.ensure_dirs()
            async with tab.lock:
                async with tab.page.expect_download(timeout=self.manager.config.nav_timeout_ms) as dl_info:
                    await (await self._locate_best(tab.page, selector)).click(timeout=self.manager.config.action_timeout_ms)
                dl = await dl_info.value
                entry = self.manager.downloads.register(getattr(dl, "suggested_filename", "download"), getattr(dl, "url", ""))
                await dl.save_as(entry["path"])
                self.manager.downloads.mark_complete(entry)
                return {"ok": True, "tab_id": tab.tab_id, "download": entry}
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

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

    # ------------------------------------------------------------------ Lifecycle / Health
    async def get_health(self) -> dict[str, Any]:
        return {"ok": True, **self.manager.health()}
