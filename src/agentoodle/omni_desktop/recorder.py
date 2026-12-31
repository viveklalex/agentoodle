"""Cross-OS semantic workflow recorder ("Show Me Once, It Owns That Job Forever").

Captures ONLY lightweight semantic events — NO audio, NO heavy video, NO raw passwords:
- Active window / app / URL transitions (Windows, macOS, Linux/Ubuntu)
- Focused accessibility controls (Windows UIA, macOS AX, Linux AT-SPI2)
- Pointer click edges (Win32 GetAsyncKeyState on Windows; optional pynput on macOS/Linux/Windows)
- Lightweight perceptual visual-delta postconditions (`screen_changed`, `change_pct`)

Zero CPU overhead when idle: the polling thread runs strictly between `start()` and `stop()`.
"""
from __future__ import annotations

import platform
import re
import threading
import time
from typing import Any

from agentoodle.evomind.utils import normalize_os, normalize_scope, scrub_secrets
from agentoodle.omni_desktop.delta import compute_visual_delta

POLL_INTERVAL_S = 0.22
_PASSWORD_ROLE_RE = re.compile(r"(?i)password|passwort|passcode|passphrase|secret|credential|\b(?:pin|otp|cvv|cvc)\b")
_URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.I)
_IGNORE_TITLE_RE = re.compile(r"(?i)\b(agentoodle|localhost:8001|127\.0\.0\.1:8001)\b")


def _sanitize_value(role: str, value: str, name: str = "") -> str:
    """What stands in a field; never what stands in one for a password. Most programs tell a password field only by its name."""
    if value and (_PASSWORD_ROLE_RE.search(role or "") or _PASSWORD_ROLE_RE.search(name or "")):
        return "[REDACTED_PASSWORD]"
    return scrub_secrets(str(value or ""))


def _extract_url(text: str) -> str:
    m = _URL_RE.search(str(text or ""))
    return m.group(0).rstrip(").,;]") if m else ""


def _win32_left_button_down() -> bool:
    if platform.system() != "Windows":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
    except Exception:
        return False


class WorkflowRecorder:
    """Thread-safe cross-OS semantic action recorder."""

    def __init__(self, driver_factory: Any = None) -> None:
        self._driver_factory = driver_factory
        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._pynput_mouse: Any = None
        self._pynput_kb: Any = None
        self._recording = False
        self._label = ""
        self._os_family = normalize_os()
        self._capture_mode = "accessibility_poll"
        self._started_at = 0.0
        self._stopped_at = 0.0
        self._events: list[dict[str, Any]] = []
        self._last_win_key: tuple[int, str] = (0, "")
        self._last_ctrl_key: tuple[str, str, str] = ("", "", "")
        self._last_png: bytes | None = None
        self._last_lmb = False
        self._click_pending: tuple[int, int] | None = None

    def _get_driver(self) -> Any:
        if self._driver_factory is not None:
            return self._driver_factory()
        from agentoodle.omni_desktop import get_driver

        return get_driver()

    def _append_event(self, ev: dict[str, Any]) -> None:
        with self._lock:
            t_rel = round(max(0.0, time.monotonic() - self._started_at), 2)
            self._events.append({"t": t_rel, **ev})

    def _goes_on(self, ev: dict[str, Any]) -> bool:
        """Typing into a field shows a new value at each look. That is one step with the text it ends with, not one for each letter: a long demonstration was full of them and its end
        was thrown away (2026-12-31)."""
        with self._lock:
            last = self._events[-1] if self._events else None
            if ev["kind"] != "control_focus" or not last or last.get("kind") not in {"control_focus", "click"}:
                return False
            if any(last.get(k) != ev.get(k) for k in ("app", "title", "url", "role", "name")):
                return False
            last["value"] = ev["value"]
            return True

    def mark_step(self, note: str, kind: str = "note", extra: dict[str, Any] | None = None) -> dict[str, Any]:
        """Manually annotate the live trace (also used cleanly by tests and UI bookmarks)."""
        clean_note = scrub_secrets(str(note or "")).strip()
        ev = {"kind": str(kind or "note"), "note": clean_note, **(extra or {})}
        self._append_event(ev)
        return ev

    def start(self, label: str = "") -> dict[str, Any]:
        with self._lock:
            if self._recording:
                return self.status()
            self._label = scrub_secrets(str(label or "")).strip()
            self._os_family = normalize_os()
            self._events = []
            self._last_win_key = (0, "")
            self._last_ctrl_key = ("", "", "")
            self._last_png = None
            self._last_lmb = False
            self._click_pending = None
            self._started_at = time.monotonic()
            self._stopped_at = 0.0
            self._stop_evt.clear()
            self._recording = True
            self._capture_mode = self._try_start_pynput()
            self._thread = threading.Thread(target=self._run_loop, name="omni-workflow-recorder", daemon=True)
            self._thread.start()
            return self.status()

    def _try_start_pynput(self) -> str:
        """Optionally attach pynput listeners for click/hotkey fidelity on Windows/macOS/Linux."""
        try:
            from pynput import keyboard, mouse  # type: ignore[import-not-found]

            def on_click(x: float, y: float, button: Any, pressed: bool) -> None:
                if pressed and self._recording:
                    btn = getattr(button, "name", "left")
                    if btn in {"left", "right"}:
                        self._click_pending = (int(x), int(y))

            def on_press(key: Any) -> None:
                if not self._recording:
                    return
                # Only record non-character navigation/shortcut keys so typed passwords are never logged.
                name = getattr(key, "name", None)
                if name and name in {"enter", "tab", "esc", "escape", "delete", "backspace", "page_up", "page_down", "up", "down", "left", "right", "f5"}:
                    self._append_event({"kind": "key", "key": name})

            self._pynput_mouse = mouse.Listener(on_click=on_click)
            self._pynput_kb = keyboard.Listener(on_press=on_press)
            self._pynput_mouse.start()
            self._pynput_kb.start()
            return "pynput+accessibility"
        except Exception:
            self._pynput_mouse = None
            self._pynput_kb = None
            return "win32+accessibility" if self._os_family == "windows" else "accessibility_poll"

    def _stop_pynput(self) -> None:
        for attr in ("_pynput_mouse", "_pynput_kb"):
            listener = getattr(self, attr, None)
            setattr(self, attr, None)
            if listener is not None:
                try:
                    listener.stop()
                except Exception:
                    pass

    def _sample_once(self, drv: Any) -> None:
        wins = drv.list_windows() or []
        fg = next((w for w in wins if getattr(w, "is_foreground", False)), None) or (wins[0] if wins else None)
        if fg is None:
            return
        title = scrub_secrets(str(getattr(fg, "title", "") or ""))
        app_name = str(getattr(fg, "app_name", "") or "").strip()
        wid = int(getattr(fg, "window_id", 0) or 0)
        # Skip Agentoodle's own UI so Start/Stop clicks never pollute the compiled workflow.
        if _IGNORE_TITLE_RE.search(title):
            return

        url = _extract_url(title)
        win_key = (wid, title)
        win_changed = win_key != self._last_win_key
        if win_changed:
            self._last_win_key = win_key
            self._append_event({
                "kind": "window_switch",
                "window_id": wid,
                "app": app_name,
                "title": title,
                "url": url,
                "scope": normalize_scope(app=app_name, url=url, title=title),
            })

        # Pointer click detection (pynput on all OSes, or lightweight Win32 edge fallback on Windows)
        clicked_at: tuple[int, int] | None = None
        if self._click_pending is not None:
            clicked_at = self._click_pending
            self._click_pending = None
        elif self._os_family == "windows":
            down = _win32_left_button_down()
            if down and not self._last_lmb:
                try:
                    clicked_at = drv.get_cursor_position()
                except Exception:
                    clicked_at = (0, 0)
            self._last_lmb = down

        focused: dict[str, Any] | None = None
        try:
            focused = drv.get_focused_element(window_id=wid)
        except Exception:
            focused = None

        ctrl_role = str((focused or {}).get("role") or "")
        ctrl_name = scrub_secrets(str((focused or {}).get("name") or ""))
        ctrl_val = _sanitize_value(ctrl_role, str((focused or {}).get("value") or ""), ctrl_name)
        ctrl_key = (ctrl_role, ctrl_name, ctrl_val)

        if clicked_at is not None or (focused and ctrl_key != self._last_ctrl_key):
            self._last_ctrl_key = ctrl_key
            delta_meta: dict[str, Any] = {}
            if clicked_at is not None or win_changed:
                try:
                    cap = drv.capture(window_id=wid, max_dimension=480)
                    if cap and getattr(cap, "png_bytes", None):
                        if self._last_png is not None:
                            d = compute_visual_delta(
                                self._last_png,
                                cap.png_bytes,
                                source_width=cap.source_width or cap.width,
                                source_height=cap.source_height or cap.height,
                                scale=cap.frame_scale or 1.0,
                                include_crop=False,
                            )
                            delta_meta = {
                                "screen_changed": bool(d.get("screen_changed")),
                                "change_pct": float(d.get("change_pct") or 0.0),
                            }
                        self._last_png = cap.png_bytes
                except Exception:
                    pass
            ev_kind = "click" if clicked_at is not None else "control_focus"
            ev: dict[str, Any] = {
                "kind": ev_kind,
                "app": app_name,
                "title": title,
                "url": url,
                "scope": normalize_scope(app=app_name, url=url, title=title),
                "role": ctrl_role,
                "name": ctrl_name,
                "value": ctrl_val,
            }
            if clicked_at is not None:
                ev["x"], ev["y"] = int(clicked_at[0]), int(clicked_at[1])
            if delta_meta:
                ev["delta"] = delta_meta
            if not self._goes_on(ev):
                self._append_event(ev)

    def _run_loop(self) -> None:
        drv = None
        try:
            drv = self._get_driver()
        except Exception:
            self._append_event({"kind": "error", "note": "desktop driver unavailable for recording"})
            return
        while not self._stop_evt.is_set():
            try:
                self._sample_once(drv)
            except Exception:
                pass
            self._stop_evt.wait(POLL_INTERVAL_S)

    def stop(self) -> dict[str, Any]:
        with self._lock:
            was_recording = self._recording
            self._stop_evt.set()
            self._stop_pynput()
            th = self._thread
            self._thread = None
            self._recording = False
            self._stopped_at = time.monotonic()
            self._last_png = None
        if th is not None:
            th.join(timeout=1.5)
        with self._lock:
            elapsed = round(max(0.0, (self._stopped_at or time.monotonic()) - self._started_at), 2) if self._started_at else 0.0
            return {
                "ok": True,
                "was_recording": was_recording,
                "label": self._label,
                "os_family": self._os_family,
                "capture_mode": self._capture_mode,
                "elapsed_s": elapsed,
                "event_count": len(self._events),
                "events": list(self._events),
            }

    def status(self) -> dict[str, Any]:
        with self._lock:
            elapsed = round(max(0.0, (time.monotonic() if self._recording else self._stopped_at) - self._started_at), 2) if self._started_at else 0.0
            return {
                "ok": True,
                "recording": self._recording,
                "label": self._label,
                "os_family": self._os_family,
                "capture_mode": self._capture_mode,
                "elapsed_s": elapsed,
                "event_count": len(self._events),
            }


_RECORDER: WorkflowRecorder | None = None
_RECORDER_LOCK = threading.Lock()


def get_recorder() -> WorkflowRecorder:
    global _RECORDER
    with _RECORDER_LOCK:
        if _RECORDER is None:
            _RECORDER = WorkflowRecorder()
        return _RECORDER
