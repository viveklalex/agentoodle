"""All 53 AI Browser operations with ownership, locking, verification, human-like interaction, audit logging, and secret redaction."""
from __future__ import annotations

import asyncio
import base64
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from agentoodle.ai_browser.interaction import (
    click_coordinates,
    detect_modals,
    drag_and_drop as smooth_drag_and_drop,
    get_scroll_info,
    scroll_to_load as lazy_scroll_to_load,
    smooth_click_element,
)

_REF_RE = re.compile(r"^(?:ref=)?(e\d+)$", re.IGNORECASE)
_HAS_TEXT_RE = re.compile(r":has-text\(\s*(['\"])(.*?)\1\s*\)")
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
from agentoodle.ai_browser.sessions import ManagedTab, TabAccessDenied
from agentoodle.ai_browser.verifier import capture_page_state, classify_failure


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
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "failure": classify_failure(exc)}

    def _write_data_file(self, prefix: str, payload: dict[str, Any]) -> str:
        """Persist full untruncated UTF-8 live browser data straight to the shared workspace `_browser_data/` folder.

        Returns a portable workspace-relative POSIX path (`_browser_data/<file>.json`) readable directly by
        Python sandbox / Docker containers without passing bulky payloads through the LLM context.
        """
        self.manager.config.ensure_dirs()
        fname = f"{prefix}_{int(time.time())}_{uuid.uuid4().hex[:6]}.json"
        out = self.manager.config.data_dir / fname
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return f"_browser_data/{fname}"

    def _normalize_selector(self, selector: str) -> str:
        raw = str(selector or "").strip()
        m = _REF_RE.match(raw)
        if m:
            return f'[data-ab-ref="{m.group(1).lower()}"]'
        return raw

    async def _locate_best(self, page: Any, selector: str, *, prefer_visible: bool = True) -> Any:
        """Prefer a visible match when duplicate DOM nodes exist (e.g. collapsed nav/search boxes on Wikipedia)."""
        raw = self._normalize_selector(selector)
        base = page.get_by_text(raw[5:], exact=False) if raw.startswith("text=") else page.locator(raw)
        if prefer_visible:
            try:
                vis = base.filter(visible=True)
                if await vis.count() > 0:
                    return vis.first
            except Exception:
                pass
        return base.first

    def _locate(self, page: Any, selector: str) -> Any:
        raw = self._normalize_selector(selector)
        if raw.startswith("text="):
            return page.get_by_text(raw[5:], exact=False).first
        return page.locator(raw).first

    async def _find_click_candidates(self, page: Any, hint: str = "", limit: int = 5) -> list[dict[str, Any]]:
        """Return top visible clickable elements (including SPA cursor:pointer cards) matching optional hint words."""
        m = _HAS_TEXT_RE.search(hint or "")
        label = (m.group(2) if m else (hint or "")).strip()
        stop = {"div", "span", "button", "link", "input", "role", "aria", "label", "href", "has", "text", "nth", "first", "last", "visible", "true", "false"}
        words = [w.lower() for w in re.findall(r"[a-zA-Z0-9\u0900-\u097F]+", label) if len(w) >= 2 and w.lower() not in stop][:6]
        js = """(args) => {
          const { words, limit } = args;
          const nodes = [];
          let refCounter = document.querySelectorAll('[data-ab-ref]').length;
          const seen = new Set();
          for (const el of document.querySelectorAll('a, button, [role="button"], [role="link"], [role="tab"], [onclick], div, li, article')) {
            if (seen.has(el)) continue;
            const tag = el.tagName.toLowerCase();
            const isNative = tag === 'a' || tag === 'button' || el.hasAttribute('onclick') || el.getAttribute('role') === 'button' || el.getAttribute('role') === 'link' || el.getAttribute('role') === 'tab';
            const r = el.getBoundingClientRect();
            if (r.width < 12 || r.height < 12) continue;
            const st = getComputedStyle(el);
            if (st.display === 'none' || st.visibility === 'hidden') continue;
            if (!isNative) {
              if (el === document.body || el === document.documentElement || st.cursor !== 'pointer' || r.height > 420) continue;
            }
            const txt = (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
            if (!txt || txt.length > 220) continue;
            seen.add(el);
            const low = txt.toLowerCase();
            let score = isNative ? 1 : 0;
            for (const w of words) { if (low.includes(w)) score += 3; }
            if (words.length && score <= 1) continue;
            let ref = el.getAttribute('data-ab-ref') || '';
            if (!ref) { refCounter += 1; ref = 'e' + refCounter; el.setAttribute('data-ab-ref', ref); }
            nodes.push({ score, ref, tag, role: el.getAttribute('role') || '', text: txt.slice(0, 90) });
          }
          nodes.sort((a, b) => b.score - a.score || a.text.length - b.text.length);
          return nodes.slice(0, limit).map(({score, ...rest}) => rest);
        }"""
        try:
            res = await page.evaluate(js, {"words": words, "limit": limit})
            return res if isinstance(res, list) else []
        except Exception:
            return []

    async def _resolve_click_target(self, page: Any, selector: str, *, primary_timeout_ms: int = 5000) -> tuple[Any | None, str, str]:
        """Try primary CSS/ref selector fast; auto-escalate to role/text fallback on SPA mismatches."""
        raw = str(selector or "").strip()
        if not raw:
            return None, "", "click requires a non-empty selector or ref handle (e.g. 'e12')"
        # Tier 1: direct ref / CSS / text= locator
        norm = self._normalize_selector(raw)
        is_ref = bool(_REF_RE.match(raw))
        base = page.get_by_text(norm[5:], exact=False) if norm.startswith("text=") else page.locator(norm)
        vis = base.filter(visible=True)
        try:
            vis_count = await vis.count()
        except Exception:
            vis_count = 0
        # For :has-text(...) CSS selectors matching nested wrappers (e.g. `div:has-text('Account')`),
        # pick the INNERMOST (smallest-area) visible match so we never click a full-page container!
        if not is_ref and vis_count > 1 and ":has-text(" in norm and ":nth-" not in norm:
            try:
                best_idx = await vis.evaluate_all(
                    """(els) => {
                      let best = 0;
                      let bestArea = Infinity;
                      for (let i = 0; i < els.length; i++) {
                        const r = els[i].getBoundingClientRect();
                        if (r.width < 8 || r.height < 8) continue;
                        const area = r.width * r.height;
                        if (area < bestArea) { bestArea = area; best = i; }
                      }
                      return best;
                    }"""
                )
                picked = vis.nth(int(best_idx or 0))
                await picked.wait_for(state="visible", timeout=min(primary_timeout_ms, 5000))
                return picked, "dom_innermost", ""
            except Exception:
                pass
        loc = vis.first if vis_count > 0 else base.first
        try:
            if await loc.count() > 0:
                await loc.wait_for(state="visible", timeout=min(primary_timeout_ms, 5000))
                return loc, "ref" if is_ref else "dom", ""
        except Exception:
            pass
        if is_ref:
            return None, "ref", f"Element ref {raw!r} is no longer on the page — call browser_get_dom_snapshot to refresh refs."
        # Tier 2: extract human text from :has-text('...') or plain label and try role/text locators
        m = _HAS_TEXT_RE.search(raw)
        hint_text = (m.group(2) if m else (raw[5:] if raw.startswith("text=") else raw)).strip()
        chunks: list[str] = []
        if hint_text and not any(ch in hint_text for ch in ("#", ".", "[", ">", "=")):
            chunks.append(hint_text)
        elif m and m.group(2).strip():
            chunks.append(m.group(2).strip())
        for part in re.split(r"[•·|\n]+", hint_text):
            p = part.strip()
            if len(p) >= 3 and p not in chunks:
                chunks.append(p)
        for chunk in chunks[:4]:
            for role in ("button", "link", "tab"):
                try:
                    rloc = page.get_by_role(role, name=re.compile(re.escape(chunk), re.IGNORECASE)).filter(visible=True).first
                    if await rloc.count() > 0:
                        return rloc, f"accessibility_fallback({role})", ""
                except Exception:
                    pass
            try:
                tloc = page.get_by_text(chunk, exact=False).filter(visible=True).first
                if await tloc.count() > 0:
                    return tloc, "text_fallback", ""
            except Exception:
                pass
        return None, "dom", f"Could not find visible clickable element for {raw!r}"

    async def _audit_run(
        self,
        action: str,
        coro_fn,
        *,
        agent_id: str = "",
        task_id: str = "",
        tab_id: str = "",
        method: str = "dom",
    ) -> dict[str, Any]:
        op_id, t0 = self.manager.audit.start(
            action=action, agent_id=agent_id, task_id=task_id, tab_id=tab_id, method=method
        )
        try:
            result = await coro_fn()
            ok = bool(result.get("ok"))
            self.manager.audit.finish(
                op_id,
                t0,
                ok=ok,
                tab_id=str(result.get("tab_id") or tab_id),
                method=str(result.get("method") or method),
                verified=result.get("verified"),
                failure_reason="" if ok else str(result.get("error") or ""),
                recovery_attempts=int(result.get("recovery_attempts") or 0),
            )
            return result
        except Exception as exc:  # noqa: BLE001
            out = self._err(exc)
            self.manager.audit.finish(
                op_id, t0, ok=False, tab_id=tab_id, method=method, failure_reason=out["error"]
            )
            return out

    async def _check_user_input_needed(self, page: Any) -> str | None:
        try:
            info = await page.evaluate(
                """() => ({
                  title: document.title || '',
                  url: location.href || '',
                  hasPwd: !!document.querySelector('input[type="password"]'),
                  sample: (document.body ? document.body.innerText : '').slice(0, 1200)
                })"""
            )
            if not isinstance(info, dict):
                return None
            return detect_user_input_needed(
                title=str(info.get("title") or ""),
                url=str(info.get("url") or ""),
                visible_text=str(info.get("sample") or ""),
                has_password_field=bool(info.get("hasPwd")),
            )
        except Exception:
            return None

    # ------------------------------------------------------------------ Navigation
    async def navigate(self, url: str, tab_id: str = "", agent_id: str = "", wait_until: str = "domcontentloaded") -> dict[str, Any]:
        ok, err = is_allowed_url(url)
        if not ok:
            return {"ok": False, "error": err}
        norm = url.strip() if url.strip().startswith(("http://", "https://", "about:")) else f"https://{url.strip()}"
        mode = wait_until if wait_until in {"load", "domcontentloaded", "networkidle", "commit"} else "domcontentloaded"

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                cur_url = str(tab.page.url or "")
                cur_norm = cur_url.split("#", 1)[0].rstrip("/")
                tgt_norm = norm.split("#", 1)[0].rstrip("/")
                if cur_norm and cur_norm == tgt_norm and not cur_norm.startswith("about:"):
                    seen = self.manager.record_url(agent_id, cur_url)
                    return {
                        "ok": True,
                        "tab_id": tab.tab_id,
                        "url": cur_url,
                        "title": await tab.page.title(),
                        "already_on_url": True,
                        "skipped_reload": True,
                        "verified": True,
                        **({"already_read_in_task": True} if seen["already_read"] else {}),
                    }
                before = await capture_page_state(tab.page)
                resp = await tab.page.goto(norm, wait_until=mode, timeout=self.manager.config.nav_timeout_ms)
                after = await capture_page_state(tab.page)
                self.manager.save_tabs()
                final_url = str(tab.page.url or norm)
                seen = self.manager.record_url(agent_id, final_url)
                changed = after.changed_from(before) if (before and after) else {}
                user_needed = await self._check_user_input_needed(tab.page)
                return {
                    "ok": True,
                    "tab_id": tab.tab_id,
                    "url": final_url,
                    "title": await tab.page.title(),
                    "status": getattr(resp, "status", None) if resp is not None else None,
                    "verified": bool(after and after.url),
                    "changes": changed,
                    **({"already_visited_in_task": True} if seen["already_visited"] else {}),
                    **({"already_read_in_task": True} if seen["already_read"] else {}),
                    **({"user_input_needed": user_needed} if user_needed else {}),
                }

        return await self._audit_run("navigate", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def go_back(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                before = await capture_page_state(tab.page)
                await tab.page.go_back(wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                after = await capture_page_state(tab.page)
                self.manager.save_tabs()
                return {
                    "ok": True,
                    "tab_id": tab.tab_id,
                    "url": str(tab.page.url or ""),
                    "title": await tab.page.title(),
                    "verified": bool(before and after and after.url != before.url),
                }

        return await self._audit_run("go_back", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def go_forward(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                before = await capture_page_state(tab.page)
                await tab.page.go_forward(wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                after = await capture_page_state(tab.page)
                self.manager.save_tabs()
                return {
                    "ok": True,
                    "tab_id": tab.tab_id,
                    "url": str(tab.page.url or ""),
                    "title": await tab.page.title(),
                    "verified": bool(before and after and after.url != before.url),
                }

        return await self._audit_run("go_forward", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def reload(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                resp = await tab.page.reload(wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                return {
                    "ok": True,
                    "tab_id": tab.tab_id,
                    "url": str(tab.page.url or ""),
                    "title": await tab.page.title(),
                    "status": getattr(resp, "status", None) if resp is not None else None,
                    "verified": True,
                }

        return await self._audit_run("reload", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def stop_loading(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await tab.page.evaluate("() => window.stop()")
                return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or ""), "stopped": True}

        return await self._audit_run("stop_loading", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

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

    async def get_active_tab(self, agent_id: str = "") -> dict[str, Any]:
        try:
            await self.manager.ensure_started()
            self.manager.sync_tabs()
            tab = self.manager.tabs.get("", agent_id=agent_id)
            if tab is None:
                return {"ok": False, "error": "No active tab is open."}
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
            page = await self.manager.context.new_page()
            tab = self.manager.tabs.register(page, owner_agent_id=agent_id or "shared", make_active=True)
            self.manager._attach_page_listeners(tab)
            if url and url != "about:blank":
                norm = url.strip() if url.strip().startswith(("http://", "https://")) else f"https://{url.strip()}"
                async with tab.lock:
                    await page.goto(norm, wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
            self.manager.save_tabs()
            return {"ok": True, "tab_id": tab.tab_id, "owner_agent_id": tab.owner_agent_id, "url": str(page.url or "")}

        return await self._audit_run("new_tab", _go, agent_id=agent_id, method="playwright")

    async def switch_tab(self, tab_id: str, agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            await self.manager.ensure_started()
            self.manager.sync_tabs()
            tab = self.manager.tabs.switch(tab_id, agent_id=agent_id)
            try:
                await tab.page.bring_to_front()
            except Exception:
                pass
            return {"ok": True, "tab_id": tab.tab_id, "url": str(tab.page.url or "")}

        return await self._audit_run("switch_tab", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def close_tab(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            closed_id = tab.tab_id
            async with tab.lock:
                await tab.page.close()
            self.manager.tabs.remove(closed_id)
            self.manager.save_tabs()
            return {"ok": True, "closed_tab_id": closed_id, "tab_id": closed_id}

        return await self._audit_run("close_tab", _go, agent_id=agent_id, tab_id=tab_id, method="playwright")

    async def duplicate_tab(self, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        try:
            src = await self._tab(tab_id, agent_id, mutate=False)
            return await self.new_tab(url=str(src.page.url or "about:blank"), agent_id=agent_id)
        except Exception as exc:  # noqa: BLE001
            return self._err(exc)

    # ------------------------------------------------------------------ Page Interaction (DOM + Smooth Human-like + Verify)
    async def click(
        self,
        selector: str,
        tab_id: str = "",
        agent_id: str = "",
        confirm_sensitive: bool = False,
        human_like: bool = False,
    ) -> dict[str, Any]:
        sel = str(selector or "").strip()
        if not sel:
            return {"ok": False, "error": "click requires a non-empty selector or ref handle (e.g. 'e12')"}
        if not confirm_sensitive:
            reason = requires_confirmation(sel)
            if reason:
                return {"ok": False, "requires_confirmation": True, "error": reason}

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                primary_ms = min(self.manager.config.action_timeout_ms, 5000)
                loc, resolved_method, miss_err = await self._resolve_click_target(tab.page, sel, primary_timeout_ms=primary_ms)
                if loc is None:
                    cands = await self._find_click_candidates(tab.page, sel, limit=5)
                    return {
                        "ok": False,
                        "tab_id": tab.tab_id,
                        "selector": sel,
                        "error": miss_err,
                        **({"candidates": cands, "hint": "Retry browser_click using one of the returned ref handles (e.g. 'e12')."} if cands else {}),
                    }
                if not confirm_sensitive:
                    try:
                        txt = (await loc.inner_text(timeout=1500)) or ""
                        reason = requires_confirmation(txt)
                        if reason:
                            return {"ok": False, "requires_confirmation": True, "tab_id": tab.tab_id, "error": reason}
                    except Exception:
                        pass
                before = await capture_page_state(tab.page)
                if human_like:
                    meta = await smooth_click_element(tab.page, loc, timeout_ms=primary_ms)
                    method = f"{resolved_method}+{meta.get('method') or 'smooth_mouse'}"
                else:
                    await loc.click(timeout=primary_ms)
                    method = resolved_method
                after = await capture_page_state(tab.page)
                changes = after.changed_from(before) if (before and after) else {}
                final_url = str(tab.page.url or "")
                seen = self.manager.record_url(agent_id, final_url) if changes.get("url_changed") else {"already_visited": False, "already_read": False}
                modals = await detect_modals(tab.page) if not any(changes.values()) else []
                return {
                    "ok": True,
                    "tab_id": tab.tab_id,
                    "selector": sel,
                    "method": method,
                    "url": final_url,
                    "verified": any(changes.values()) if changes else None,
                    "changes": changes,
                    **({"already_visited_in_task": True} if seen["already_visited"] else {}),
                    **({"already_read_in_task": True} if seen["already_read"] else {}),
                    **({"modals": modals} if modals else {}),
                }

        return await self._audit_run("click", _go, agent_id=agent_id, tab_id=tab_id, method="dom+smooth_mouse" if human_like else "dom")

    async def click_at(self, x: float, y: float, button: str = "left", click_count: int = 1, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                before = await capture_page_state(tab.page)
                meta = await click_coordinates(tab.page, x, y, button=button, click_count=click_count)
                after = await capture_page_state(tab.page)
                changes = after.changed_from(before) if (before and after) else {}
                return {"ok": True, "tab_id": tab.tab_id, **meta, "verified": any(changes.values()) if changes else None, "changes": changes}

        return await self._audit_run("click_at", _go, agent_id=agent_id, tab_id=tab_id, method="coordinates")

    async def double_click(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).dblclick(timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector}

        return await self._audit_run("double_click", _go, agent_id=agent_id, tab_id=tab_id)

    async def drag_and_drop(self, source_selector: str, target_selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                src = await self._locate_best(tab.page, source_selector)
                dst = await self._locate_best(tab.page, target_selector)
                before = await capture_page_state(tab.page)
                meta = await smooth_drag_and_drop(tab.page, src, dst, timeout_ms=self.manager.config.action_timeout_ms)
                after = await capture_page_state(tab.page)
                changes = after.changed_from(before) if (before and after) else {}
                return {"ok": True, "tab_id": tab.tab_id, **meta, "verified": any(changes.values()) if changes else None, "changes": changes}

        return await self._audit_run("drag_and_drop", _go, agent_id=agent_id, tab_id=tab_id, method="smooth_drag")

    async def fill(self, selector: str, value: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._locate_best(tab.page, selector)
                await loc.fill(value, timeout=self.manager.config.action_timeout_ms)
                verified = False
                try:
                    verified = (await loc.input_value(timeout=1500)) == value
                except Exception:
                    pass
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "verified": verified}

        return await self._audit_run("fill", _go, agent_id=agent_id, tab_id=tab_id)

    async def type_text(self, selector: str, text: str, delay_ms: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._locate_best(tab.page, selector)
                await loc.press_sequentially(
                    text, delay=max(0, min(int(delay_ms or 0), 250)), timeout=self.manager.config.action_timeout_ms
                )
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector}

        return await self._audit_run("type", _go, agent_id=agent_id, tab_id=tab_id)

    async def press_key(self, key: str, selector: str = "", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                if selector:
                    await (await self._locate_best(tab.page, selector)).press(key, timeout=self.manager.config.action_timeout_ms)
                else:
                    await tab.page.keyboard.press(key)
                return {"ok": True, "tab_id": tab.tab_id, "key": key}

        return await self._audit_run("press_key", _go, agent_id=agent_id, tab_id=tab_id)

    async def select_option(self, selector: str, value: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                chosen = await (await self._locate_best(tab.page, selector)).select_option(value, timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "selected": chosen, "verified": bool(chosen)}

        return await self._audit_run("select_option", _go, agent_id=agent_id, tab_id=tab_id)

    async def check(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._locate_best(tab.page, selector)
                await loc.check(timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "checked": True, "verified": await loc.is_checked()}

        return await self._audit_run("check", _go, agent_id=agent_id, tab_id=tab_id)

    async def uncheck(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                loc = await self._locate_best(tab.page, selector)
                await loc.uncheck(timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "checked": False, "verified": not await loc.is_checked()}

        return await self._audit_run("uncheck", _go, agent_id=agent_id, tab_id=tab_id)

    async def hover(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).hover(timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector}

        return await self._audit_run("hover", _go, agent_id=agent_id, tab_id=tab_id)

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

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await tab.page.mouse.wheel(dx, dy)
                return {"ok": True, "tab_id": tab.tab_id, "direction": d, "amount": amt}

        return await self._audit_run("scroll", _go, agent_id=agent_id, tab_id=tab_id)

    async def scroll_to_load(
        self,
        max_scrolls: int = 15,
        pause_seconds: float = 0.5,
        max_seconds: float = 20.0,
        stop_when_regex: str = "",
        stop_when_selector: str = "",
        target_count: int = 0,
        item_selector: str = "",
        container_selector: str = "",
        tab_id: str = "",
        agent_id: str = "",
    ) -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                info = await lazy_scroll_to_load(
                    tab.page,
                    max_scrolls=max_scrolls,
                    pause_seconds=pause_seconds,
                    max_seconds=max_seconds,
                    stop_when_regex=stop_when_regex,
                    stop_when_selector=stop_when_selector,
                    target_count=target_count,
                    item_selector=item_selector,
                    container_selector=container_selector,
                )
                if info.get("ok") is False:
                    return {"tab_id": tab.tab_id, **info}
                return {"ok": True, "tab_id": tab.tab_id, **info}

        return await self._audit_run("scroll_to_load", _go, agent_id=agent_id, tab_id=tab_id, method="dom")

    # ------------------------------------------------------------------ Batched Deterministic Sequence Runner
    async def run_steps(self, steps: list[dict[str, Any]], tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        """Execute a deterministic sequence of browser ops in ONE tool call (avoids AI -> click -> AI -> type roundtrips).

        Accepts both flat step objects (``{"op": "click", "selector": "e12"}``) and nested ``params``/``args``/``arguments`` dicts.
        Stops immediately on failure (returning classified failure + recovery candidates).
        """
        if not isinstance(steps, list) or not steps:
            return {"ok": False, "error": "steps must be a non-empty list"}
        op_id, t0 = self.manager.audit.start(action="run_steps", agent_id=agent_id, tab_id=tab_id, method="batch_dom")
        results: list[dict[str, Any]] = []
        active_tid = tab_id
        all_ok = True
        fail_reason = ""
        for idx, raw_in in enumerate(steps[:25]):
            if not isinstance(raw_in, dict):
                results.append({"step": idx + 1, "ok": False, "error": "step must be an object"})
                all_ok, fail_reason = False, "step must be an object"
                break
            nested = raw_in.get("params") or raw_in.get("args") or raw_in.get("arguments")
            raw = {**nested, **raw_in} if isinstance(nested, dict) else dict(raw_in)
            op = str(raw.get("op") or raw.get("action") or "").strip().lower()
            try:
                if op in {"navigate", "goto"}:
                    r = await self.navigate(str(raw.get("url") or ""), tab_id=active_tid, agent_id=agent_id)
                elif op == "new_tab":
                    r = await self.new_tab(str(raw.get("url") or "about:blank"), agent_id=agent_id)
                elif op == "click":
                    sel = str(raw.get("selector") or raw.get("target") or raw.get("ref") or "").strip()
                    if not sel:
                        r = {"ok": False, "error": "click step requires a non-empty selector/target/ref"}
                    else:
                        r = await self.click(
                            sel,
                            tab_id=active_tid,
                            agent_id=agent_id,
                            confirm_sensitive=bool(raw.get("confirm_sensitive", False)),
                            human_like=bool(raw.get("human_like", False)),
                        )
                elif op == "click_at":
                    r = await self.click_at(float(raw.get("x") or 0), float(raw.get("y") or 0), tab_id=active_tid, agent_id=agent_id)
                elif op == "fill":
                    r = await self.fill(str(raw.get("selector") or raw.get("target") or raw.get("ref") or ""), str(raw.get("value") or raw.get("text") or ""), tab_id=active_tid, agent_id=agent_id)
                elif op == "type":
                    r = await self.type_text(str(raw.get("selector") or raw.get("target") or raw.get("ref") or ""), str(raw.get("text") or raw.get("value") or ""), delay_ms=int(raw.get("delay_ms") or 0), tab_id=active_tid, agent_id=agent_id)
                elif op == "press_key":
                    r = await self.press_key(str(raw.get("key") or "Enter"), selector=str(raw.get("selector") or raw.get("ref") or ""), tab_id=active_tid, agent_id=agent_id)
                elif op == "select_option":
                    r = await self.select_option(str(raw.get("selector") or raw.get("ref") or ""), str(raw.get("value") or ""), tab_id=active_tid, agent_id=agent_id)
                elif op == "check":
                    r = await self.check(str(raw.get("selector") or raw.get("ref") or ""), tab_id=active_tid, agent_id=agent_id)
                elif op == "uncheck":
                    r = await self.uncheck(str(raw.get("selector") or raw.get("ref") or ""), tab_id=active_tid, agent_id=agent_id)
                elif op == "hover":
                    r = await self.hover(str(raw.get("selector") or raw.get("ref") or ""), tab_id=active_tid, agent_id=agent_id)
                elif op == "scroll":
                    r = await self.scroll(str(raw.get("direction") or "down"), int(raw.get("amount") or 600), tab_id=active_tid, agent_id=agent_id)
                elif op == "scroll_to_load":
                    r = await self.scroll_to_load(
                        max_scrolls=int(raw.get("max_scrolls") or 15),
                        pause_seconds=float(raw.get("pause_seconds") or 0.5),
                        max_seconds=float(raw.get("max_seconds") or 20.0),
                        stop_when_regex=str(raw.get("stop_when_regex") or ""),
                        stop_when_selector=str(raw.get("stop_when_selector") or ""),
                        target_count=int(raw.get("target_count") or 0),
                        item_selector=str(raw.get("item_selector") or ""),
                        container_selector=str(raw.get("container_selector") or ""),
                        tab_id=active_tid,
                        agent_id=agent_id,
                    )
                elif op == "scroll_into_view":
                    r = await self.scroll_into_view(str(raw.get("selector") or ""), tab_id=active_tid, agent_id=agent_id)
                elif op == "drag_and_drop":
                    r = await self.drag_and_drop(str(raw.get("source_selector") or ""), str(raw.get("target_selector") or ""), tab_id=active_tid, agent_id=agent_id)
                elif op == "wait":
                    secs = max(0.05, min(float(raw.get("seconds") or 0.5), 10.0))
                    await asyncio.sleep(secs)
                    r = {"ok": True, "seconds": secs, "tab_id": active_tid}
                elif op == "get_visible_text":
                    r = await self.get_visible_text(max_chars=int(raw.get("max_chars") or 0), tab_id=active_tid, agent_id=agent_id)
                elif op == "get_dom_snapshot":
                    r = await self.get_dom_snapshot(max_nodes=int(raw.get("max_nodes") or 120), tab_id=active_tid, agent_id=agent_id)
                elif op == "get_accessibility_tree":
                    r = await self.get_accessibility_tree(selector=str(raw.get("selector") or "body"), tab_id=active_tid, agent_id=agent_id)
                elif op == "screenshot":
                    r = await self.screenshot(full_page=bool(raw.get("full_page", False)), tab_id=active_tid, agent_id=agent_id)
                else:
                    r = {"ok": False, "error": f"Unsupported step op: {op}"}
            except Exception as exc:  # noqa: BLE001
                r = self._err(exc)
            if r.get("tab_id"):
                active_tid = str(r["tab_id"])
            results.append({"step": idx + 1, "op": op, **r})
            if not r.get("ok"):
                all_ok = False
                fail_reason = str(r.get("error") or "")
                break
        self.manager.audit.finish(op_id, t0, ok=all_ok, tab_id=active_tid, method="batch_dom", verified=all_ok, failure_reason=fail_reason)
        return {
            "ok": all_ok,
            "tab_id": active_tid,
            "completed_steps": sum(1 for x in results if x.get("ok")),
            "total_steps": len(steps[:25]),
            "steps": results,
        }

    # ------------------------------------------------------------------ Page Understanding & Data-Plane Extraction
    async def get_dom_snapshot(self, max_nodes: int = 200, save_to_file: bool = True, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        cap = max(10, min(int(max_nodes or 200), 600))
        js = """(maxNodes) => {
          document.querySelectorAll('[data-ab-ref]').forEach(el => el.removeAttribute('data-ab-ref'));
          const sel = 'a,button,input:not([type="hidden"]),select,textarea,h1,h2,h3,[role="button"],[role="link"],[role="tab"],[role="textbox"],[onclick],div,li,article';
          const out = [];
          const seen = new Set();
          let totalFound = 0;
          let refIdx = 0;
          for (const el of document.querySelectorAll(sel)) {
            if (seen.has(el)) continue;
            const tag = el.tagName.toLowerCase();
            const isStd = tag === 'a' || tag === 'button' || tag === 'input' || tag === 'select' || tag === 'textarea' ||
                          tag === 'h1' || tag === 'h2' || tag === 'h3' ||
                          el.hasAttribute('role') || el.hasAttribute('onclick');
            const r = el.getBoundingClientRect();
            const st = getComputedStyle(el);
            if (r.width === 0 || r.height === 0 || st.display === 'none' || st.visibility === 'hidden') continue;
            if (!isStd) {
              if (el === document.body || el === document.documentElement || st.cursor !== 'pointer' || r.height > 420) continue;
              if (el.children.length === 1 && getComputedStyle(el.children[0]).cursor === 'pointer') continue;
            }
            const txt = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').replace(/\\s+/g, ' ').trim().slice(0, 120);
            if (!isStd && !txt) continue;
            seen.add(el);
            totalFound += 1;
            if (out.length >= maxNodes) continue;
            refIdx += 1;
            const ref = 'e' + refIdx;
            el.setAttribute('data-ab-ref', ref);
            const node = { ref, tag };
            const role = el.getAttribute('role');
            if (role) node.role = role;
            if (el.id) node.id = el.id;
            const name = el.getAttribute('name');
            if (name) node.name = name;
            const typ = el.getAttribute('type');
            if (typ) node.type = typ;
            if (txt) node.text = txt;
            if (tag === 'a') {
              const href = el.getAttribute('href');
              if (href) node.href = href;
            }
            out.push(node);
          }
          return { url: location.href, title: document.title, nodes: out, total_found: totalFound, truncated: totalFound > out.length };
        }"""

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            data = await tab.page.evaluate(js, cap)
            modals = await detect_modals(tab.page)
            scroll_info = await get_scroll_info(tab.page)
            payload: dict[str, Any] = {
                "ok": True,
                "tab_id": tab.tab_id,
                **(data or {}),
                "scroll_info": scroll_info,
                **({"modals": modals} if modals else {}),
            }
            if save_to_file:
                payload["data_path"] = self._write_data_file("dom", payload)
                payload["data_schema"] = "dict: {url, title, nodes: [{ref, tag, role?, id?, name?, type?, text?, href?}], total_found, truncated, scroll_info}"
            return untrusted_payload(payload)

        return await self._audit_run("get_dom_snapshot", _go, agent_id=agent_id, tab_id=tab_id, method="dom")

    async def get_accessibility_tree(self, selector: str = "body", tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            aria = await self._locate(tab.page, selector or "body").aria_snapshot()
            cap = self.manager.config.max_text_chars
            scroll_info = await get_scroll_info(tab.page)
            return untrusted_payload({
                "ok": True,
                "tab_id": tab.tab_id,
                "url": str(tab.page.url or ""),
                "accessibility_tree": str(aria or "")[:cap],
                "truncated": len(str(aria or "")) > cap,
                "scroll_info": scroll_info,
            })

        return await self._audit_run("get_accessibility_tree", _go, agent_id=agent_id, tab_id=tab_id, method="accessibility")

    async def get_visible_text(self, max_chars: int = 0, save_to_file: bool = True, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        cap = min(int(max_chars or self.manager.config.max_text_chars), 100000)

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=False)
            txt = await tab.page.evaluate("() => (document.body ? document.body.innerText : '')")
            s = str(txt or "")
            url = str(tab.page.url or "")
            self.manager.record_url(agent_id, url, read=True)
            scroll_info = await get_scroll_info(tab.page)
            out: dict[str, Any] = {
                "ok": True,
                "tab_id": tab.tab_id,
                "url": url,
                "text": s[:cap],
                "truncated": len(s) > cap,
                "total_chars": len(s),
                "scroll_info": scroll_info,
            }
            if save_to_file and s:
                out["data_path"] = self._write_data_file("text", {
                    "url": url,
                    "title": await tab.page.title(),
                    "total_chars": len(s),
                    "scroll_info": scroll_info,
                    "text": s,
                })
                out["data_schema"] = "dict: {url, title, total_chars, scroll_info, text}"
            return untrusted_payload(out)

        return await self._audit_run("get_visible_text", _go, agent_id=agent_id, tab_id=tab_id, method="dom")

    async def collect_items(
        self,
        refs: list[str] | None = None,
        item_selector: str = "",
        mode: str = "detail",
        max_items: int = 30,
        max_seconds: float = 60.0,
        wait_ms: int = 500,
        tab_id: str = "",
        agent_id: str = "",
    ) -> dict[str, Any]:
        """Generic master->detail list collector (site-agnostic ETL primitive).

        Pass `refs` (e.g. `["e12", "e18"]` from `get_dom_snapshot`) OR `item_selector` (CSS matching repeated cards/rows).
        - `mode="summary"`: collects every matching item's text/href without clicking.
        - `mode="detail"`: deterministically clicks each item in ONE call, captures full rendered detail text
          (handles both full-page navigation via `go_back()` and modal/drawer overlays via `Escape`),
          skips destructive/payment controls safely, and saves EVERY full record to `data_path`.
        """
        use_mode = str(mode or "detail").strip().lower()
        if use_mode not in {"summary", "detail"}:
            return {"ok": False, "error": f"Unsupported mode {mode!r}; use 'detail' or 'summary'"}
        ref_list = [str(r).strip() for r in (refs or []) if str(r).strip()]
        sel = str(item_selector or "").strip()
        if not ref_list and not sel:
            return {"ok": False, "error": "collect_items requires either refs (e.g. ['e12', 'e18']) or item_selector"}
        cap_items = max(1, min(int(max_items or 30), 100))
        budget_s = max(2.0, min(float(max_seconds or 60.0), 180.0))
        settle_s = max(0.1, min(int(wait_ms or 500) / 1000.0, 5.0))

        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=(use_mode == "detail"))
            async with tab.lock:
                page = tab.page
                list_url = str(page.url or "")
                t0 = time.perf_counter()
                records: list[dict[str, Any]] = []
                stop_reason = "completed"

                # Build stable handle list (if CSS selector given, stamp data-ab-collect handles once so navigation back stays aligned)
                if ref_list:
                    targets = [(r, self._normalize_selector(r)) for r in ref_list[:cap_items]]
                else:
                    stamped = await page.evaluate(
                        """(args) => {
                          const { sel, cap } = args;
                          document.querySelectorAll('[data-ab-collect]').forEach(el => el.removeAttribute('data-ab-collect'));
                          const out = [];
                          const els = Array.from(document.querySelectorAll(sel));
                          for (const el of els) {
                            if (out.length >= cap) break;
                            const r = el.getBoundingClientRect();
                            const st = getComputedStyle(el);
                            if (r.width === 0 || r.height === 0 || st.display === 'none' || st.visibility === 'hidden') continue;
                            const id = 'c' + (out.length + 1);
                            el.setAttribute('data-ab-collect', id);
                            out.push(id);
                          }
                          return out;
                        }""",
                        {"sel": sel, "cap": cap_items},
                    )
                    targets = [(cid, f'[data-ab-collect="{cid}"]') for cid in (stamped or [])]

                if not targets:
                    return {"ok": False, "tab_id": tab.tab_id, "error": "No visible items matched refs/item_selector"}

                for idx, (label, css) in enumerate(targets, start=1):
                    if (time.perf_counter() - t0) >= budget_s:
                        stop_reason = "max_seconds"
                        break
                    # Ensure we're back on the list page before reading/clicking the next item
                    if use_mode == "detail" and str(page.url or "") != list_url:
                        try:
                            await page.goto(list_url, wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                            await asyncio.sleep(settle_s)
                        except Exception:
                            pass

                    loc = page.locator(css).first
                    try:
                        cnt = await loc.count()
                    except Exception:
                        cnt = 0
                    if cnt == 0 and sel and not ref_list:
                        # SPA re-render after go_back() may clear data-ab-collect attributes — fall back to nth visible match
                        loc = page.locator(sel).filter(visible=True).nth(idx - 1)
                        try:
                            cnt = await loc.count()
                        except Exception:
                            cnt = 0
                    if cnt == 0:
                        records.append({"index": idx, "ref": label, "ok": False, "error": "item no longer in DOM"})
                        continue

                    try:
                        await loc.scroll_into_view_if_needed(timeout=4000)
                        summary_txt = ((await loc.inner_text(timeout=2000)) or "").strip()
                        href = ""
                        try:
                            href = str(await loc.get_attribute("href") or "")
                        except Exception:
                            pass
                    except Exception as exc:
                        records.append({"index": idx, "ref": label, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
                        continue

                    if use_mode == "summary":
                        rec: dict[str, Any] = {"index": idx, "ref": label, "ok": True, "summary_text": summary_txt}
                        if href:
                            rec["href"] = href
                        records.append(rec)
                        continue

                    # Safety floor: never click destructive/payment controls automatically
                    blocked_reason = requires_confirmation(summary_txt)
                    if blocked_reason:
                        records.append({
                            "index": idx, "ref": label, "ok": False,
                            "summary_text": summary_txt, "skipped_sensitive": True, "error": blocked_reason,
                        })
                        continue

                    before_url = str(page.url or "")
                    before_len = int(await page.evaluate("() => document.body ? document.body.innerText.length : 0") or 0)
                    before_modals = len(await detect_modals(page))
                    try:
                        await loc.click(timeout=min(self.manager.config.action_timeout_ms, 5000))
                        # Wait until URL changes, a modal opens, or body text length changes noticeably
                        deadline = time.perf_counter() + max(1.5, settle_s + 1.5)
                        navigated = False
                        opened_modal = False
                        while time.perf_counter() < deadline:
                            await asyncio.sleep(0.12)
                            cur_url = str(page.url or "")
                            if cur_url != before_url:
                                navigated = True
                                try:
                                    await page.wait_for_load_state("domcontentloaded", timeout=4000)
                                except Exception:
                                    pass
                                await asyncio.sleep(settle_s)
                                break
                            cur_modals = await detect_modals(page)
                            if len(cur_modals) > before_modals:
                                opened_modal = True
                                await asyncio.sleep(min(settle_s, 0.3))
                                break
                            cur_len = int(await page.evaluate("() => document.body ? document.body.innerText.length : 0") or 0)
                            if abs(cur_len - before_len) > 40:
                                await asyncio.sleep(min(settle_s, 0.3))
                                break

                        detail_url = str(page.url or "")
                        self.manager.record_url(agent_id, detail_url, read=True)
                        if opened_modal:
                            detail_txt = str(await page.evaluate(
                                """() => {
                                  const m = Array.from(document.querySelectorAll('[role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog[open]'))
                                    .find(el => { const r = el.getBoundingClientRect(); return r.width >= 80 && r.height >= 60; });
                                  return m ? (m.innerText || '') : (document.body ? document.body.innerText : '');
                                }"""
                            ) or "").strip()
                            detail_mode = "modal"
                        else:
                            detail_txt = str(await page.evaluate("() => document.body ? document.body.innerText : ''") or "").strip()
                            detail_mode = "page" if navigated else "inline"

                        records.append({
                            "index": idx,
                            "ref": label,
                            "ok": True,
                            "summary_text": summary_txt,
                            "detail_mode": detail_mode,
                            "detail_url": detail_url,
                            "detail_text": detail_txt,
                        })

                        # Return cleanly to the list state
                        if navigated:
                            try:
                                await page.go_back(wait_until="domcontentloaded", timeout=self.manager.config.nav_timeout_ms)
                                await asyncio.sleep(settle_s)
                            except Exception:
                                pass
                        elif opened_modal:
                            try:
                                await page.keyboard.press("Escape")
                                await asyncio.sleep(0.2)
                            except Exception:
                                pass
                    except Exception as exc:
                        records.append({
                            "index": idx, "ref": label, "ok": False,
                            "summary_text": summary_txt, "error": f"{type(exc).__name__}: {exc}",
                        })

                elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
                succeeded = sum(1 for r in records if r.get("ok"))
                data_path = self._write_data_file("collected", {
                    "list_url": list_url,
                    "mode": use_mode,
                    "count": len(records),
                    "succeeded": succeeded,
                    "failed": len(records) - succeeded,
                    "stop_reason": stop_reason,
                    "items": records,
                })
                sample = [
                    {
                        "index": r["index"],
                        "ref": r["ref"],
                        "ok": r.get("ok"),
                        "summary_text": str(r.get("summary_text") or "")[:160],
                        **({"detail_mode": r["detail_mode"], "detail_preview": str(r.get("detail_text") or "")[:240]} if r.get("detail_text") else {}),
                    }
                    for r in records[:2]
                ]
                return untrusted_payload({
                    "ok": succeeded > 0,
                    "tab_id": tab.tab_id,
                    "mode": use_mode,
                    "count": len(records),
                    "succeeded": succeeded,
                    "failed": len(records) - succeeded,
                    "stop_reason": stop_reason,
                    "elapsed_ms": elapsed_ms,
                    "data_path": data_path,
                    "data_schema": "dict: {list_url, mode, count, succeeded, failed, stop_reason, items: [{index, ref, ok, summary_text, detail_mode?, detail_url?, detail_text?}]}",
                    "sample": sample,
                })

        return await self._audit_run("collect_items", _go, agent_id=agent_id, tab_id=tab_id, method="batch_dom")

    async def get_page_html(self, max_chars: int = 0, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        cap = min(int(max_chars or self.manager.config.max_text_chars), 200000)

        async def _go() -> dict[str, Any]:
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

        return await self._audit_run("get_page_html", _go, agent_id=agent_id, tab_id=tab_id, method="dom")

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

    async def scroll_into_view(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            async with tab.lock:
                await (await self._locate_best(tab.page, selector)).scroll_into_view_if_needed(timeout=self.manager.config.action_timeout_ms)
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
                await self._locate(tab.page, selector).set_input_files(str(path), timeout=self.manager.config.action_timeout_ms)
                return {"ok": True, "tab_id": tab.tab_id, "selector": selector, "file": str(path), "verified": True}

        return await self._audit_run("upload_file", _go, agent_id=agent_id, tab_id=tab_id)

    async def download_file(self, selector: str, tab_id: str = "", agent_id: str = "") -> dict[str, Any]:
        async def _go() -> dict[str, Any]:
            tab = await self._tab(tab_id, agent_id, mutate=True)
            self.manager.config.ensure_dirs()
            async with tab.lock:
                async with tab.page.expect_download(timeout=self.manager.config.nav_timeout_ms) as dl_info:
                    await (await self._locate_best(tab.page, selector)).click(timeout=self.manager.config.action_timeout_ms)
                dl = await dl_info.value
                entry = self.manager.downloads.register(getattr(dl, "suggested_filename", "download"), getattr(dl, "url", ""))
                await dl.save_as(entry["path"])
                self.manager.downloads.mark_complete(entry)
                return {"ok": True, "tab_id": tab.tab_id, "download": entry, "verified": True}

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
            local_storage_keys: ls_keys.slice(0, 100),
            session_storage_count: sessionStorage.length,
            session_storage_keys: ss_keys.slice(0, 100),
            indexed_db_databases: idb_names.slice(0, 50),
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
                    uloc = await self._locate_best(tab.page, user_sel, prefer_visible=True)
                    if await uloc.count() > 0:
                        await uloc.fill(cred.username, timeout=4000)
                        filled_user = True
                except Exception:
                    pass
                # Password input
                pass_sel = password_selector or 'input[type="password"]'
                try:
                    ploc = await self._locate_best(tab.page, pass_sel, prefer_visible=True)
                    if await ploc.count() > 0:
                        await ploc.fill(cred.password, timeout=4000)
                        filled_pass = True
                except Exception:
                    pass
                # Optional RFC 6238 TOTP input (generated strictly in host memory)
                if cred.totp_secret:
                    t_sel = totp_selector or 'input[autocomplete="one-time-code"], input[name*="otp" i], input[name*="totp" i], input[name*="2fa" i]'
                    try:
                        tloc = await self._locate_best(tab.page, t_sel, prefer_visible=True)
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
