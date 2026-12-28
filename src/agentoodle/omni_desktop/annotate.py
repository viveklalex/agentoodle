"""Cross-platform coordinate ruler overlay and large-area extractor for omni_desktop.

Operates purely on PNG bytes + UIElement geometry, so it works identically on Windows,
macOS, and Linux (X11/Wayland) with zero OS-specific code and zero app-specific logic.
"""
from __future__ import annotations

import io
from typing import Any


def draw_coordinate_ruler(
    png_bytes: bytes,
    source_width: int = 0,
    source_height: int = 0,
    scale: float = 1.0,
    step_px: int = 100,
) -> bytes:
    """Overlay a crisp window-relative pixel ruler on a *copy* of a PNG screenshot.

    Labels always report real window-relative pixels (divided by ``scale``), so even
    downscaled screenshots tell any multimodal LLM exact target coordinates.
    Falls back cleanly to the original PNG bytes if Pillow is unavailable.
    """
    if not png_bytes:
        return png_bytes
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return png_bytes

    try:
        with Image.open(io.BytesIO(png_bytes)) as src:
            base = src.convert("RGBA")
    except Exception:
        return png_bytes

    img_w, img_h = base.size
    eff_scale = float(scale or 0.0)
    if eff_scale <= 0.0:
        eff_scale = (img_w / source_width) if source_width > 0 else 1.0
    real_w = int(round(source_width or (img_w / eff_scale)))
    real_h = int(round(source_height or (img_h / eff_scale)))
    step = max(50, int(step_px or 100))

    # Choose readable label interval based on window size
    major = step * 2 if max(real_w, real_h) > 1000 else step

    overlay = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    bar = 18
    # Semi-transparent top and left ruler bars
    draw.rectangle([0, 0, img_w, bar], fill=(15, 23, 42, 165))
    draw.rectangle([0, 0, bar + 14, img_h], fill=(15, 23, 42, 165))

    # Vertical ticks & subtle guide lines (X axis in real window pixels)
    for rx in range(0, real_w + 1, step):
        ix = int(round(rx * eff_scale))
        if ix < 0 or ix >= img_w:
            continue
        is_major = (rx % major == 0)
        line_alpha = 55 if is_major else 26
        draw.line([(ix, bar), (ix, img_h)], fill=(56, 189, 248, line_alpha), width=1)
        tick_h = 8 if is_major else 4
        draw.line([(ix, bar - tick_h), (ix, bar)], fill=(248, 250, 252, 220), width=1)
        if is_major and ix > bar + 18 and ix < img_w - 28:
            draw.text((ix + 2, 2), str(rx), fill=(248, 250, 252, 240))

    # Horizontal ticks & subtle guide lines (Y axis in real window pixels)
    for ry in range(0, real_h + 1, step):
        iy = int(round(ry * eff_scale))
        if iy < 0 or iy >= img_h:
            continue
        is_major = (ry % major == 0)
        line_alpha = 55 if is_major else 26
        draw.line([(bar + 14, iy), (img_w, iy)], fill=(56, 189, 248, line_alpha), width=1)
        tick_w = 8 if is_major else 4
        draw.line([(bar + 14 - tick_w, iy), (bar + 14, iy)], fill=(248, 250, 252, 220), width=1)
        if is_major and iy > bar + 8 and iy < img_h - 14:
            draw.text((2, iy + 1), str(ry), fill=(248, 250, 252, 240))

    draw.text((2, 2), "x/y", fill=(56, 189, 248, 240))
    composed = Image.alpha_composite(base, overlay).convert("RGB")
    buf = io.BytesIO()
    composed.save(buf, format="PNG")
    return buf.getvalue()


def extract_large_areas(
    elements: list[Any],
    win_x: int,
    win_y: int,
    win_w: int,
    win_h: int,
    min_fraction: float = 0.08,
    max_areas: int = 8,
) -> list[dict[str, Any]]:
    """Return large container/canvas/document areas in window-relative pixel coordinates."""
    if win_w <= 0 or win_h <= 0:
        return []
    area_roles = {"Pane", "Document", "Custom", "Group", "ScrollViewer", "Image", "Canvas", "Client"}
    min_area = float(win_w * win_h) * float(min_fraction)
    seen: set[tuple[int, int, int, int]] = set()
    found: list[dict[str, Any]] = []
    for e in elements:
        role = str(getattr(e, "role", "") or "")
        w = int(getattr(e, "width", 0) or 0)
        h = int(getattr(e, "height", 0) or 0)
        if role not in area_roles or w <= 0 or h <= 0:
            continue
        area = float(w * h)
        if area < min_area or (w >= win_w - 4 and h >= win_h - 4):
            continue
        rx = int(getattr(e, "x", 0) or 0) - int(win_x)
        ry = int(getattr(e, "y", 0) or 0) - int(win_y)
        key = (rx // 4, ry // 4, w // 4, h // 4)
        if key in seen:
            continue
        seen.add(key)
        found.append({
            "role": role,
            "name": str(getattr(e, "name", "") or ""),
            "x": rx,
            "y": ry,
            "width": w,
            "height": h,
            "area_pct": round(100.0 * area / float(win_w * win_h), 1),
        })
    found.sort(key=lambda a: a["width"] * a["height"])
    return found[:max_areas]
