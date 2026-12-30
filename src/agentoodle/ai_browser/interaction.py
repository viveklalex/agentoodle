"""Human-like interaction engine: smooth mouse curves, coordinate click, drag-and-drop, modals & lazy-load scrolling.

Note: Designed purely for natural interaction and website compatibility — zero fingerprint spoofing
and zero CAPTCHA bypass.
"""
from __future__ import annotations

import asyncio
import math
import random
from typing import Any


def _ease_in_out(t: float) -> float:
    """Smooth cubic ease-in-out acceleration/deceleration curve (0.0 -> 1.0)."""
    return 4 * t * t * t if t < 0.5 else 1 - math.pow(-2 * t + 2, 3) / 2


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
    await locator.scroll_into_view_if_needed(timeout=timeout_ms)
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
          text: (el.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 180),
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


async def scroll_to_load(page: Any, *, max_scrolls: int = 6, pause_seconds: float = 0.5) -> dict[str, Any]:
    """Incrementally scroll down to trigger lazy-loaded content until page height stabilizes."""
    prev_height = int(await page.evaluate("() => document.body ? document.body.scrollHeight : 0") or 0)
    scrolls_done = 0
    for _ in range(max(1, min(int(max_scrolls or 6), 20))):
        await page.evaluate("() => window.scrollBy(0, Math.max(500, window.innerHeight * 0.85))")
        scrolls_done += 1
        await asyncio.sleep(max(0.1, min(float(pause_seconds or 0.5), 3.0)))
        new_height = int(await page.evaluate("() => document.body ? document.body.scrollHeight : 0") or 0)
        at_bottom = bool(await page.evaluate("() => (window.scrollY + window.innerHeight) >= (document.body.scrollHeight - 20)"))
        if new_height == prev_height and at_bottom:
            break
        prev_height = new_height
    return {"scrolls": scrolls_done, "final_height": prev_height}
