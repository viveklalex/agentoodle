"""Human-like interaction engine: smooth mouse curves, coordinate click, drag-and-drop, modals & lazy-load scrolling.

Note: Designed purely for natural interaction and website compatibility — zero fingerprint spoofing
and zero CAPTCHA bypass.
"""
from __future__ import annotations

import asyncio
import math
import random
from collections import Counter
from typing import Any


def _ease_in_out(t: float) -> float:
    """Smooth cubic ease-in-out acceleration/deceleration curve (0.0 -> 1.0)."""
    return 4 * t * t * t if t < 0.5 else 1 - math.pow(-2 * t + 2, 3) / 2


async def drawn(page: Any, most: float) -> bool:
    """Wait until the page is drawn, one picture soon after the other, for `most` seconds. Right after the start, on a computer without free memory, a page had none for over a minute: a click waits for it
    to hold still, a list that loads as one scrolls does not notice the scrolling, and both only ran out of time (2027-01-01). Once it is drawn this takes some milliseconds."""
    try:
        return bool(await asyncio.wait_for(page.evaluate("""() => new Promise(done => { let last = 0;
            const f = t => { if (last && t - last < 250) done(true); else { last = t; requestAnimationFrame(f); } }; requestAnimationFrame(f); })"""), most))
    except Exception:  # noqa: BLE001 - the step itself tells what is the matter
        return False


async def smooth_move_mouse(
    page: Any,
    to_x: float,
    to_y: float,
    *,
    from_x: float | None = None,
    from_y: float | None = None,
    steps: int = 14,
) -> dict[str, Any]:
    """Move mouse along a smooth eased path with gentle natural deceleration."""
    if from_x is None or from_y is None:
        vp = await page.evaluate("() => ({w: window.innerWidth || 1280, h: window.innerHeight || 720})")
        sx = float((vp or {}).get("w", 1280)) * 0.5 if from_x is None else float(from_x)
        sy = float((vp or {}).get("h", 720)) * 0.5 if from_y is None else float(from_y)
    else:
        sx, sy = float(from_x), float(from_y)
    total_steps = max(4, min(int(steps or 14), 40))
    for i in range(1, total_steps + 1):
        t = _ease_in_out(i / total_steps)
        # Subtle perpendicular wobble only mid-path, landing exactly on target at t=1.
        arc = math.sin(math.pi * (i / total_steps)) * random.uniform(-2.0, 2.0) if i < total_steps else 0.0
        nx = sx + (to_x - sx) * t + arc
        ny = sy + (to_y - sy) * t
        await page.mouse.move(nx, ny)
        await asyncio.sleep(random.uniform(0.004, 0.012))
    return {"x": round(to_x, 1), "y": round(to_y, 1), "steps": total_steps}


async def smooth_click_element(page: Any, locator: Any, *, timeout_ms: int = 15000, button: str = "left") -> dict[str, Any]:
    """Scroll element into view, move smoothly to its center, and click."""
    await locator.evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})", timeout=timeout_ms)
    box = await locator.bounding_box(timeout=timeout_ms)
    if box and box.get("width", 0) > 0 and box.get("height", 0) > 0:
        cx = box["x"] + box["width"] * 0.5
        cy = box["y"] + box["height"] * 0.5
        await smooth_move_mouse(page, cx, cy)
        await asyncio.sleep(random.uniform(0.02, 0.06))
        await locator.click(timeout=timeout_ms, button=button)
        return {"method": "dom+smooth_mouse", "point": [round(cx, 1), round(cy, 1)]}
    await locator.click(timeout=timeout_ms, button=button)
    return {"method": "dom"}


async def click_coordinates(page: Any, x: float, y: float, *, button: str = "left", click_count: int = 1) -> dict[str, Any]:
    """Click explicit viewport coordinates after smooth mouse movement."""
    btn = button if button in {"left", "right", "middle"} else "left"
    await smooth_move_mouse(page, float(x), float(y))
    await page.mouse.click(float(x), float(y), button=btn, click_count=max(1, min(int(click_count or 1), 3)))
    return {"method": "coordinates", "x": float(x), "y": float(y), "button": btn}


async def drag_and_drop(page: Any, source_locator: Any, target_locator: Any, *, timeout_ms: int = 15000) -> dict[str, Any]:
    """Drag source element smoothly onto target element."""
    await source_locator.scroll_into_view_if_needed(timeout=timeout_ms)
    await target_locator.scroll_into_view_if_needed(timeout=timeout_ms)
    src_box = await source_locator.bounding_box(timeout=timeout_ms)
    dst_box = await target_locator.bounding_box(timeout=timeout_ms)
    if src_box and dst_box:
        sx = src_box["x"] + src_box["width"] * 0.5
        sy = src_box["y"] + src_box["height"] * 0.5
        dx = dst_box["x"] + dst_box["width"] * 0.5
        dy = dst_box["y"] + dst_box["height"] * 0.5
        await smooth_move_mouse(page, sx, sy, steps=10)
        await page.mouse.down()
        await smooth_move_mouse(page, dx, dy, from_x=sx, from_y=sy, steps=18)
        await asyncio.sleep(0.05)
        await page.mouse.up()
        return {"method": "smooth_drag", "from": [round(sx, 1), round(sy, 1)], "to": [round(dx, 1), round(dy, 1)]}
    await source_locator.drag_to(target_locator, timeout=timeout_ms)
    return {"method": "dom_drag"}


async def detect_modals(page: Any) -> list[dict[str, Any]]:
    """Detect visible modal/dialog overlays that might intercept clicks."""
    js = """() => {
      const els = document.querySelectorAll('[role="dialog"], [role="alertdialog"], [aria-modal="true"], dialog[open]');
      const out = [];
      for (const el of els) {
        const r = el.getBoundingClientRect();
        const st = getComputedStyle(el);
        if (r.width < 80 || r.height < 60 || st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
        out.push({
          tag: el.tagName.toLowerCase(),
          role: el.getAttribute('role') || 'dialog',
          text: (el.innerText || '').replace(/\\s+/g, ' ').trim().replace(/^(.{180}).+$/, '$1…'),
        });
        if (out.length >= 5) break;
      }
      return out;
    }"""
    try:
        res = await page.evaluate(js)
        return res if isinstance(res, list) else []
    except Exception:
        return []


async def get_scroll_info(page: Any, *, container_selector: str = "") -> dict[str, Any]:
    """Inspect scroll position & bottom status for both window and the largest scrollable inner container."""
    js = """(sel) => {
      const winY = Math.round(window.scrollY || window.pageYOffset || 0);
      const winH = Math.round(document.documentElement.scrollHeight || (document.body ? document.body.scrollHeight : 0));
      const winC = Math.round(window.innerHeight || 0);
      const winAtBottom = (winY + winC) >= (winH - 24);
      let c = null;
      if (sel) {
        try { c = document.querySelector(sel); } catch (e) {}
      } else {
        let bestScore = 0;
        for (const el of document.querySelectorAll('div, main, section, ul, [role="feed"], [role="list"]')) {
          if (el === document.body || el === document.documentElement) continue;
          const st = getComputedStyle(el);
          if (!/(auto|scroll)/.test(st.overflowY)) continue;
          const diff = el.scrollHeight - el.clientHeight;
          if (diff < 80 || el.clientHeight < 180 || el.clientWidth < 200) continue;
          const score = el.clientHeight * Math.min(diff, 4000);
          if (score > bestScore) { bestScore = score; c = el; }
        }
      }
      if (c && (c.scrollHeight - c.clientHeight) > 24) {
        const cAtBottom = (c.scrollTop + c.clientHeight) >= (c.scrollHeight - 24);
        return {
          scroll_y: winY,
          scroll_height: winH,
          client_height: winC,
          at_bottom: winAtBottom && cAtBottom,
          container_scrollable: true,
          container_scroll_top: Math.round(c.scrollTop),
          container_scroll_height: Math.round(c.scrollHeight),
          container_client_height: Math.round(c.clientHeight),
          container_at_bottom: cAtBottom,
        };
      }
      return {
        scroll_y: winY,
        scroll_height: winH,
        client_height: winC,
        at_bottom: winAtBottom,
        container_scrollable: false,
      };
    }"""
    try:
        info = await page.evaluate(js, container_selector or "")
        return info if isinstance(info, dict) else {"at_bottom": True}
    except Exception:
        return {"at_bottom": True}


LOOK = 6                       # lines of what was loaded that are shown, the first and the last of them
PATIENCE = 10.0                # seconds a page may still be asking for more at its end, before that is taken for something that never answers


_SCROLLED = """sel => { let c = null; try { c = sel && document.querySelector(sel); } catch (e) {}
  const all = c ? [c] : [...document.querySelectorAll('div, main, section, ul, [role="feed"], [role="list"]')].filter(e => e.scrollTop > 0);
  for (const e of [...all, document]) e.dispatchEvent(new Event('scroll', {bubbles: e === document})); }"""


async def scroll_to_load(
    page: Any,
    *,
    max_scrolls: int = 0,
    pause_seconds: float = 0.5,
    max_seconds: float = 60.0,
    stop_when_regex: str = "",
    stop_when_selector: str = "",
    target_count: int = 0,
    item_selector: str = "",
    container_selector: str = "",
) -> dict[str, Any]:
    """Incrementally scroll window AND any scrollable inner container until content stabilizes or an optional stop condition fires.

    Zero site-specific hardcoding: all stop hints (regex, selector, target_count) are optional caller-supplied values.
    Always returns an explicit `stop_reason`, `at_bottom`, and `has_more_possible`.
    """
    import re
    import time

    cap_scrolls = int(max_scrolls or 0)                    # 0: as long as something new comes
    pause = max(0.05, float(pause_seconds or 0.5))
    budget_s = max(1.0, min(float(max_seconds or 60.0), 150.0))        # a call to a tool may take three minutes; `has_more_possible` says that it can go on
    if stop_when_regex:
        try:
            re.compile(stop_when_regex, re.IGNORECASE)
        except re.error as exc:
            return {"ok": False, "error": f"Invalid stop_when_regex: {exc}"}

    async def _probe() -> dict[str, Any]:
        js = """(args) => {
          const { cSel, sSel, iSel, re } = args;
          let c = null;
          if (cSel) {
            try { c = document.querySelector(cSel); } catch (e) {}
          } else {
            let bestScore = 0;
            for (const el of document.querySelectorAll('div, main, section, ul, [role="feed"], [role="list"]')) {
              if (el === document.body || el === document.documentElement) continue;
              const st = getComputedStyle(el);
              if (!/(auto|scroll)/.test(st.overflowY)) continue;
              const diff = el.scrollHeight - el.clientHeight;
              if (diff < 80 || el.clientHeight < 180 || el.clientWidth < 200) continue;
              const score = el.clientHeight * Math.min(diff, 4000);
              if (score > bestScore) { bestScore = score; c = el; }
            }
          }
          const winH = Math.round(document.documentElement.scrollHeight || (document.body ? document.body.scrollHeight : 0));
          const winC = Math.round(window.innerHeight || 0);
          const winY = Math.round(window.scrollY || window.pageYOffset || 0);
          const winAtBottom = (winY + winC) >= (winH - 24);
          const cH = c ? Math.round(c.scrollHeight) : 0;
          const cTop = c ? Math.round(c.scrollTop) : 0;
          const cClient = c ? Math.round(c.clientHeight) : 0;
          const cScrollable = !!(c && (cH - cClient) > 24);
          const cAtBottom = !cScrollable || ((cTop + cClient) >= (cH - 24));
          const text = document.body ? (document.body.innerText || '') : '';
          let matchedText = false;
          if (re) { try { matchedText = new RegExp(re, 'i').test(text); } catch (e) {} }
          let matchedSel = false;
          if (sSel) {
            try {
              const found = document.querySelector(sSel);
              if (found) {
                const r = found.getBoundingClientRect();
                matchedSel = r.width > 0 && r.height > 0;
              }
            } catch (e) {}
          }
          let itemCount = 0;
          if (iSel) {
            try { itemCount = document.querySelectorAll(iSel).length; } catch (e) {}
          }
          return {
            height: Math.max(winH, cH),
            win_height: winH,
            container_scrollable: cScrollable,
            container_height: cH,
            at_bottom: winAtBottom && cAtBottom,
            place: winY + cTop,
            chars: text.length,
            matched_selector: matchedSel,
            item_count: itemCount,
            matched_text: matchedText,
          };
        }"""
        res = await page.evaluate(js, {"cSel": container_selector or "", "sSel": stop_when_selector or "", "iSel": item_selector or "", "re": stop_when_regex or ""})
        return res if isinstance(res, dict) else {"height": 0, "at_bottom": True, "chars": 0, "item_count": 0}

    async def _step_scroll(up: bool = False) -> str:
        js = """({ cSel, up }) => {
          let c = null;
          if (cSel) {
            try { c = document.querySelector(cSel); } catch (e) {}
          } else {
            let bestScore = 0;
            for (const el of document.querySelectorAll('div, main, section, ul, [role="feed"], [role="list"]')) {
              if (el === document.body || el === document.documentElement) continue;
              const st = getComputedStyle(el);
              if (!/(auto|scroll)/.test(st.overflowY)) continue;
              const diff = el.scrollHeight - el.clientHeight;
              if (diff < 80 || el.clientHeight < 180 || el.clientWidth < 200) continue;
              const score = el.clientHeight * Math.min(diff, 4000);
              if (score > bestScore) { bestScore = score; c = el; }
            }
          }
          let scrolled = 'window';
          if (up) {
            if (c) c.scrollTop -= Math.max(300, c.clientHeight * 0.5);
            window.scrollBy(0, -Math.max(300, (window.innerHeight || 720) * 0.5));
            return scrolled;
          }
          if (c && (c.scrollTop + c.clientHeight) < (c.scrollHeight - 24)) {
            c.scrollTop += Math.max(500, c.clientHeight * 0.85);
            scrolled = 'container';
          }
          window.scrollBy(0, Math.max(500, (window.innerHeight || 720) * 0.85));
          return scrolled;
        }"""
        return str(await page.evaluate(js, {"cSel": container_selector or "", "up": up}) or "window")

    # What the page itself is asking for: ten of eighteen orders were "all there is" after 1.5 seconds, while the next ten were on their way (2026-12-31).
    asked_for: Counter[tuple[str, str]] = Counter()

    def _asks(r: Any) -> None:
        if r.resource_type in {"xhr", "fetch"}:
            asked_for[(r.method, r.url)] += 1

    def _answered(r: Any) -> None:
        if asked_for[(r.method, r.url)] > 0:
            asked_for[(r.method, r.url)] -= 1

    async def _lines() -> list[str]:
        said = await page.evaluate("() => document.body ? document.body.innerText || '' : ''")
        return [s for line in str(said or "").splitlines() if (s := " ".join(line.split()))]

    t0 = time.perf_counter()
    initial = await _probe()
    there = set(await _lines())
    height_before = int(initial.get("height") or 0)
    place = int(initial.get("place") or 0)
    prev_sig = (int(initial.get("height") or 0), int(initial.get("chars") or 0), int(initial.get("item_count") or 0))
    stable_rounds = 0
    scrolls_done = 0
    last_target = "window"
    stop_reason = "max_scrolls"
    cur = initial

    def _hit_optional(snap: dict[str, Any]) -> str | None:
        if stop_when_selector and snap.get("matched_selector"):
            return "matched_selector"
        if snap.get("matched_text"):
            return "matched_regex"
        if target_count > 0 and item_selector and int(snap.get("item_count") or 0) >= int(target_count):
            return "target_count_reached"
        return None

    early = _hit_optional(cur)
    heard = (("request", _asks), ("requestfinished", _answered), ("requestfailed", _answered))
    ends_at, again = 0.0, False                             # since when it looks like the end, and whether it was gone up from there and down once more
    for name, does in heard:
        page.on(name, does)
    try:
        while not early and (not cap_scrolls or scrolls_done < cap_scrolls or ends_at):
            if (time.perf_counter() - t0) >= budget_s:
                stop_reason = "max_seconds"
                break
            last_target = await _step_scroll()
            scrolls_done += 1
            blind = not await drawn(page, 1.0)
            if blind:                                       # the browser tells a page that it was scrolled only with the next picture
                await page.evaluate(_SCROLLED, container_selector or "")
            await asyncio.sleep(pause)
            cur = await _probe()
            hit = _hit_optional(cur)
            if hit:
                stop_reason = hit
                break
            sig = (int(cur.get("height") or 0), int(cur.get("chars") or 0), int(cur.get("item_count") or 0))
            if sig == prev_sig:
                stable_rounds += 1
                # Nothing new was loaded. While it still moves down there is page left to go through; at the end the next part may be a moment on its way.
                stood, place = int(cur.get("place") or 0) == place, int(cur.get("place") or 0)
                if stable_rounds >= 3 and (cur.get("at_bottom") or stood):
                    ends_at = ends_at or time.perf_counter()
                    if (blind or any(n > 0 for n in asked_for.values())) and time.perf_counter() - ends_at < PATIENCE:
                        continue                            # the next part is on its way
                    if not again:                           # some pages ask for more only when their end comes into view anew
                        again, stable_rounds = True, 1
                        await _step_scroll(up=True)
                        await asyncio.sleep(pause)
                        continue
                    stop_reason = "not_drawn" if blind else "reached_bottom" if cur.get("at_bottom") else "content_stabilized"
                    break
            else:
                stable_rounds, ends_at, again = 0, 0.0, False
                prev_sig = sig
    finally:
        for name, does in heard:
            page.remove_listener(name, does)
    stop_reason = early or stop_reason

    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
    at_bottom = bool(cur.get("at_bottom"))
    height_after = int(cur.get("height") or height_before)
    # How far it has come, in the words of the page: who wanted the orders of one month loaded all 629 of ten years, because nothing told that the month was long past (2027-01-01).
    came = [line for line in await _lines() if line not in there]
    return {
        **({"loaded_now": {"new_lines": len(came), "first": came[:LOOK], "last": came[-LOOK:], "note": "Look whether what you want is there already; then there is no need to load more."}} if came else {}),
        "scrolls": scrolls_done,
        "scrolls_done": scrolls_done,
        "elapsed_ms": elapsed_ms,
        "target": last_target,
        "height_before": height_before,
        "height_after": height_after,
        "final_height": height_after,
        "chars_after": int(cur.get("chars") or 0),
        "item_count": int(cur.get("item_count") or 0),
        "at_bottom": at_bottom,
        "stop_reason": stop_reason,
        **({"note": "The browser does not draw this page at the moment, so the page may not have noticed that it was scrolled, and this need not be all of it. Call this again; if nothing more comes, load the page anew."} if stop_reason == "not_drawn" else {}),
        "has_more_possible": stop_reason in {"max_scrolls", "max_seconds", "not_drawn"},
    }
