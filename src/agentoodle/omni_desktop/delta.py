"""Closed-loop state-delta verification for omni_desktop (Windows, macOS, Linux).

Compares before/after window lists, focused control metadata, and fast visual diffs
using pure Pillow (with safe fallback if Pillow is absent). Never raises into callers
so a delta capture hiccup can never mask a completed desktop action.
"""
from __future__ import annotations

import base64
import io
from typing import Any

# Thresholds tuned so identical frames and tiny 1px cursor blinks report False,
# while short typed text, button highlights, lines, and dialogs reliably report True.
_PIXEL_DELTA_THRESHOLD = 18
_MIN_CHANGED_PIXELS = 6
_DIFF_MAX_WIDTH = 640
_CROP_PADDING_PX = 28
_CROP_MAX_DIM = 800
_FULL_FRAME_RATIO = 0.65


def compute_visual_delta(
    before_png: bytes | None,
    after_png: bytes | None,
    *,
    source_width: int = 0,
    source_height: int = 0,
    scale: float = 1.0,
    include_crop: bool = True,
) -> dict[str, Any]:
    """Compute a fast perceptual visual diff between two PNG screenshots.

    Returns a JSON-serializable dict with ``screen_changed``, ``change_pct``,
    ``changed_region`` (real window-relative pixels), and optional ``crop_png_bytes``.
    """
    empty: dict[str, Any] = {
        "screen_changed": None,
        "change_pct": 0.0,
        "changed_region": None,
        "crop_png_bytes": None,
    }
    if not before_png or not after_png:
        return empty
    if before_png == after_png:
        return {**empty, "screen_changed": False}

    try:
        from PIL import Image, ImageChops
    except ImportError:
        return empty

    try:
        with Image.open(io.BytesIO(before_png)) as b_raw, Image.open(io.BytesIO(after_png)) as a_raw:
            b_img = b_raw.convert("RGB")
            a_img = a_raw.convert("RGB")
    except Exception:
        return empty

    bw, bh = b_img.size
    aw, ah = a_img.size
    eff_scale = float(scale or 0.0)
    if eff_scale <= 0.0:
        eff_scale = (aw / source_width) if source_width > 0 else 1.0

    # Window resized/maximized mid-action -> definitely changed!
    if (bw, bh) != (aw, ah):
        crop_bytes = None
        if include_crop:
            crop_bytes = _resize_png(a_img, _CROP_MAX_DIM)
        real_w = int(round(source_width or (aw / eff_scale)))
        real_h = int(round(source_height or (ah / eff_scale)))
        return {
            "screen_changed": True,
            "change_pct": 100.0,
            "resized": True,
            "changed_region": {"x": 0, "y": 0, "width": real_w, "height": real_h},
            "crop_png_bytes": crop_bytes,
        }

    # Fast downscaled diff for speed (<15ms on 1400px window frames)
    if aw > _DIFF_MAX_WIDTH:
        ratio = _DIFF_MAX_WIDTH / float(aw)
        dw, dh = max(1, int(round(aw * ratio))), max(1, int(round(ah * ratio)))
        b_small = b_img.resize((dw, dh), Image.Resampling.BILINEAR)
        a_small = a_img.resize((dw, dh), Image.Resampling.BILINEAR)
    else:
        dw, dh = aw, ah
        ratio = 1.0
        b_small, a_small = b_img, a_img

    diff_rgb = ImageChops.difference(b_small, a_small)
    diff_gray = diff_rgb.convert("L")
    mask = diff_gray.point(lambda p: 255 if p >= _PIXEL_DELTA_THRESHOLD else 0)
    bbox = mask.getbbox()
    if bbox is None:
        return {"screen_changed": False, "change_pct": 0.0, "changed_region": None, "crop_png_bytes": None}

    hist = mask.histogram()
    changed_px = int(hist[255]) if len(hist) > 255 else 0
    total_px = max(1, dw * dh)
    change_ratio = changed_px / float(total_px)

    if changed_px < _MIN_CHANGED_PIXELS:
        return {
            "screen_changed": False,
            "change_pct": round(change_ratio * 100.0, 3),
            "changed_region": None,
            "crop_png_bytes": None,
        }

    # Map bounding box back to full `after` image coords, then to real window-relative coords
    inv_r = 1.0 / ratio
    ix0 = max(0, int(bbox[0] * inv_r))
    iy0 = max(0, int(bbox[1] * inv_r))
    ix1 = min(aw, int(round(bbox[2] * inv_r)))
    iy1 = min(ah, int(round(bbox[3] * inv_r)))

    inv_s = 1.0 / eff_scale
    region = {
        "x": max(0, int(round(ix0 * inv_s))),
        "y": max(0, int(round(iy0 * inv_s))),
        "width": max(1, int(round((ix1 - ix0) * inv_s))),
        "height": max(1, int(round((iy1 - iy0) * inv_s))),
    }

    crop_bytes = None
    if include_crop:
        box_area = float((ix1 - ix0) * (iy1 - iy0))
        if box_area / float(max(1, aw * ah)) >= _FULL_FRAME_RATIO:
            crop_bytes = _resize_png(a_img, _CROP_MAX_DIM)
        else:
            cx0 = max(0, ix0 - _CROP_PADDING_PX)
            cy0 = max(0, iy0 - _CROP_PADDING_PX)
            cx1 = min(aw, ix1 + _CROP_PADDING_PX)
            cy1 = min(ah, iy1 + _CROP_PADDING_PX)
            crop_img = a_img.crop((cx0, cy0, cx1, cy1))
            crop_bytes = _resize_png(crop_img, _CROP_MAX_DIM)

    return {
        "screen_changed": True,
        "change_pct": round(change_ratio * 100.0, 2),
        "changed_region": region,
        "crop_png_bytes": crop_bytes,
    }


def _resize_png(img: Any, max_dim: int) -> bytes:
    from PIL import Image

    w, h = img.size
    if max_dim and max(w, h) > max_dim:
        r = max_dim / float(max(w, h))
        img = img.resize((max(1, int(round(w * r))), max(1, int(round(h * r)))), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def compute_window_delta(
    before_windows: list[Any],
    after_windows: list[Any],
    target_pid: int = 0,
    active_popup_id: int = 0,
    target_window_id: int = 0,
) -> dict[str, Any]:
    """Compare before/after top-level window lists to catch popups, modals, and focus switches."""
    def _to_map(wins: list[Any]) -> dict[int, dict[str, Any]]:
        out: dict[int, dict[str, Any]] = {}
        for w in wins or []:
            d = w.to_cua_dict() if hasattr(w, "to_cua_dict") else (dict(w) if isinstance(w, dict) else {})
            wid = int(d.get("window_id") or 0)
            if wid:
                out[wid] = d
        return out

    b_map = _to_map(before_windows)
    a_map = _to_map(after_windows)

    new_wins = [
        {"window_id": wid, "pid": d.get("pid"), "title": d.get("title"), "app_name": d.get("app_name"), "bounds": d.get("bounds")}
        for wid, d in a_map.items()
        if wid not in b_map
    ]
    closed_wins = [
        {"window_id": wid, "pid": d.get("pid"), "title": d.get("title")}
        for wid, d in b_map.items()
        if wid not in a_map
    ]

    b_fg = next((wid for wid, d in b_map.items() if d.get("is_foreground")), 0)
    a_fg_entry = next((d for d in a_map.values() if d.get("is_foreground")), None)
    a_fg = int(a_fg_entry.get("window_id") or 0) if a_fg_entry else 0

    dialog_opened: dict[str, Any] | None = None
    if active_popup_id and target_window_id and int(active_popup_id) != int(target_window_id):
        popup_entry = a_map.get(int(active_popup_id))
        dialog_opened = {
            "window_id": int(active_popup_id),
            "title": str((popup_entry or {}).get("title") or "Modal Dialog"),
            "pid": int((popup_entry or {}).get("pid") or target_pid or 0),
            "kind": "modal_popup",
        }
    elif new_wins and target_pid:
        same_pid = next((w for w in new_wins if int(w.get("pid") or 0) == int(target_pid)), None)
        if same_pid:
            dialog_opened = {**same_pid, "kind": "new_window"}

    return {
        "new_windows": new_wins,
        "closed_windows": closed_wins,
        "active_window_changed": bool(a_fg and b_fg and a_fg != b_fg),
        "foreground_window_id": a_fg,
        "foreground_title": str((a_fg_entry or {}).get("title") or ""),
        "dialog_opened": dialog_opened,
    }


def encode_png_b64(png_bytes: bytes | None) -> str:
    return base64.b64encode(png_bytes).decode("ascii") if png_bytes else ""
