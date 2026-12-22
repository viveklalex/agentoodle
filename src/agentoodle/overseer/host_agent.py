"""Overseer host agent — runs on YOUR computer (not in Docker), next to the desktop host.

    python -m agentoodle.overseer.host_agent --api http://127.0.0.1:8001

What it does
  * osquery   — new processes (unknown = not seen in the baseline), unusual outbound connections, new installed
                programs, file changes in watched folders, mass deletes. Needs osqueryi on PATH (or OSQUERYI=...).
  * ActivityWatch — per-app minutes from http://localhost:5600 (only when the owner enables the sensor).
  * system    — CPU / memory / disk (psutil).
  * Kill switch, independent of the web UI: global hotkey Ctrl+Alt+Shift+K (needs `keyboard`), tray icon
                (needs `pystray` + `pillow`), and the file flag data/overseer/KILL. Kill works even if the API is down.
  * /osquery endpoint (port 8766) so the Gateway can run approved read-only SELECT queries.
Every request to the API uses the ingest token (OVERSEER_INGEST_TOKEN or DESKTOP_HOST_TOKEN)."""
from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("overseer.host")
COMMON_PORTS = {80, 443, 53, 123, 22, 993, 587, 465, 5228, 3478, 11434, 8001, 5432, 3306}


class HostAgent:
    def __init__(self, api: str, token: str, data_dir: Path, watch: list[str], interval: int) -> None:
        self.api, self.token, self.data_dir, self.watch, self.interval = api.rstrip("/"), token, data_dir, watch, interval
        self.osqueryi = os.environ.get("OSQUERYI") or shutil.which("osqueryi") or (
            r"C:\Program Files\osquery\osqueryi.exe" if Path(r"C:\Program Files\osquery\osqueryi.exe").exists() else None)
        self.baseline_file = data_dir / "process-baseline.json"
        self.known_procs: set[str] = set(json.loads(self.baseline_file.read_text())) if self.baseline_file.exists() else set()
        self.prev_pids: set[int] = set()
        self.prev_apps: set[str] = set()
        self.file_state: dict[str, float] = {}
        self.files_scanned = False
        self.deletes: deque[float] = deque()
        self.first = True

    @property
    def kill_flag(self) -> Path:
        return self.data_dir / "KILL"

    # ------------------------------------------------------------------ transport
    def post(self, source: str, items: list[dict[str, Any]], error: str | None = None) -> None:
        try:
            httpx.post(f"{self.api}/api/v1/overseer/ingest", json={"source": source, "items": items, "error": error},
                       headers={"Authorization": f"Bearer {self.token}"}, timeout=180 if source == "screen" else 15)   # the vision model needs time
        except Exception as exc:  # noqa: BLE001
            log.warning("post %s failed: %s", source, exc)

    # ------------------------------------------------------------------ osquery
    def osq(self, sql: str) -> list[dict[str, Any]]:
        if not self.osqueryi:
            raise RuntimeError("osqueryi not found — install osquery (https://osquery.io) or set OSQUERYI")
        out = subprocess.run([self.osqueryi, "--json", sql], capture_output=True, text=True, timeout=60)
        if out.returncode != 0:
            raise RuntimeError(out.stderr.strip()[:300])
        return json.loads(out.stdout or "[]")

    def collect_osquery(self) -> None:
        items: list[dict[str, Any]] = []
        try:
            procs = self.osq("SELECT pid, name, path FROM processes")
            pids = {int(p["pid"]) for p in procs}
            for p in procs:
                key = f"{p.get('name')}|{p.get('path')}".lower()
                if not self.first and int(p["pid"]) not in self.prev_pids:
                    items.append({"kind": "process.started", "pid": p["pid"], "name": p.get("name"), "path": p.get("path"),
                                  "known": key in self.known_procs})
                self.known_procs.add(key)
            self.prev_pids = pids
            conns = self.osq("SELECT p.name AS process, s.pid, s.remote_address, s.remote_port FROM process_open_sockets s "
                             "JOIN processes p USING (pid) WHERE s.remote_port > 0 AND s.remote_address NOT IN ('127.0.0.1','::1','0.0.0.0')")
            for c in conns:
                port = int(c.get("remote_port") or 0)
                if port not in COMMON_PORTS and port < 49152:
                    items.append({"kind": "net.connection", "suspicious": True, **c})
            apps = {f"{a.get('name')} {a.get('version')}" for a in self.osq("SELECT name, version FROM programs")}
            if not self.first:
                for a in apps - self.prev_apps:
                    name, _, ver = a.rpartition(" ")
                    items.append({"kind": "app.installed", "name": name, "version": ver})
            self.prev_apps = apps
            self.baseline_file.write_text(json.dumps(sorted(self.known_procs)))
            self.post("osquery", items)
        except Exception as exc:  # noqa: BLE001
            self.post("osquery", [], error=str(exc))
        self.first = False

    def collect_files(self) -> None:
        """Lightweight change detection for watched folders (works without osquery's NTFS journal)."""
        items = []
        now_state: dict[str, float] = {}
        for root in self.watch:
            for dirpath, _, files in os.walk(root):
                for f in files:
                    p = os.path.join(dirpath, f)
                    try:
                        now_state[p] = os.path.getmtime(p)
                    except OSError:
                        pass
        if self.files_scanned:  # not `if self.file_state`: a folder that starts empty must still report changes
            for p, m in now_state.items():
                if p not in self.file_state:
                    items.append({"kind": "file.created", "path": p})
                elif m != self.file_state[p]:
                    items.append({"kind": "file.modified", "path": p})
            gone = [p for p in self.file_state if p not in now_state]
            for p in gone[:200]:
                items.append({"kind": "file.deleted", "path": p})
            now = time.time()
            self.deletes.extend([now] * len(gone))
            while self.deletes and now - self.deletes[0] > 60:
                self.deletes.popleft()
            if len(self.deletes) >= 50:
                items.append({"kind": "file.mass_delete", "count": len(self.deletes), "seconds": 60, "folder": ", ".join(self.watch)})
                self.deletes.clear()
        self.file_state = now_state
        self.files_scanned = True
        if items:
            self.post("osquery", items[:500])

    # ------------------------------------------------------------------ ActivityWatch
    def collect_activitywatch(self) -> None:
        base = os.environ.get("ACTIVITYWATCH_URL", "http://localhost:5600")
        try:
            buckets = httpx.get(f"{base}/api/0/buckets", timeout=5).json()
            win = next((b for b in buckets if b.startswith("aw-watcher-window")), None)
            afk = next((b for b in buckets if b.startswith("aw-watcher-afk")), None)
            start = (datetime.now(timezone.utc) - timedelta(seconds=self.interval * 6)).isoformat()
            apps: dict[str, float] = {}
            titles: list[str] = []
            if win:
                for e in httpx.get(f"{base}/api/0/buckets/{win}/events", params={"start": start}, timeout=10).json():
                    app = (e.get("data") or {}).get("app", "?")
                    apps[app] = apps.get(app, 0) + e.get("duration", 0) / 60
                    titles.append((e.get("data") or {}).get("title", ""))
            afk_min = 0.0
            if afk:
                afk_min = sum(e.get("duration", 0) for e in httpx.get(f"{base}/api/0/buckets/{afk}/events", params={"start": start}, timeout=10).json()
                              if (e.get("data") or {}).get("status") == "afk") / 60
            self.post("activitywatch", [{"apps": apps, "titles": titles, "afk_minutes": round(afk_min, 1),
                                         "window_minutes": round(self.interval * 6 / 60, 1)}])
        except Exception as exc:  # noqa: BLE001
            self.post("activitywatch", [], error=f"ActivityWatch not reachable at {base}: {exc}")

    # ------------------------------------------------------------------ system
    def collect_screen(self) -> None:
        """Opt-in (--screen): a downscaled screenshot for the local vision model, which says what KIND of work is on
        screen. The API drops it unless the owner enabled the 'screen' sensor; the image is never stored."""
        try:
            import base64
            import io

            from PIL import ImageGrab
            img = ImageGrab.grab()
            img.thumbnail((1280, 1280))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=60)
            data = base64.b64encode(buf.getvalue()).decode()
            img.close()
            buf.close()
            del img, buf                      # nothing is written to disk; the only copy is the one sent below
            self.post("screen", [{"image_b64": data}])
            del data
        except Exception as exc:  # noqa: BLE001
            log.debug("screen capture skipped: %s", exc)

    def collect_system(self) -> None:
        try:
            import psutil
            item = {"cpu_percent": psutil.cpu_percent(interval=1), "memory_percent": psutil.virtual_memory().percent,
                    "disk_free_percent": 100 - psutil.disk_usage(os.path.abspath(os.sep)).percent}
            try:
                out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemPerc}}"], capture_output=True, text=True, timeout=20)
                vals = [float(x.strip().rstrip("%")) for x in out.stdout.splitlines() if x.strip()]
                if vals:
                    item["docker_memory_percent"] = sum(vals)
            except Exception:  # noqa: BLE001
                pass
            self.post("system", [item])
        except Exception as exc:  # noqa: BLE001
            self.post("system", [], error=str(exc))

    # ------------------------------------------------------------------ kill switch
    def kill(self, how: str) -> None:
        self.kill_flag.parent.mkdir(parents=True, exist_ok=True)
        self.kill_flag.write_text(json.dumps({"by": f"host:{how}", "at": datetime.now(timezone.utc).isoformat()}))
        log.error("KILL SWITCH engaged from the host (%s)", how)
        try:
            httpx.post(f"{self.api}/api/v1/overseer/kill", json={"reason": f"host {how}"},
                       headers={"Authorization": f"Bearer {self.token}"}, timeout=5)
        except Exception as exc:  # noqa: BLE001
            log.warning("API not reachable for kill (flag file still set): %s", exc)
        try:
            httpx.post("http://127.0.0.1:8765/stop", headers={"Authorization": f"Bearer {os.environ.get('DESKTOP_HOST_TOKEN', '')}"}, timeout=3)
        except Exception:  # noqa: BLE001
            pass

    def start_kill_controls(self) -> None:
        try:
            import keyboard  # type: ignore
            keyboard.add_hotkey("ctrl+alt+shift+k", lambda: self.kill("hotkey"))
            log.info("Kill hotkey ready: Ctrl+Alt+Shift+K")
        except Exception as exc:  # noqa: BLE001
            log.info("hotkey unavailable (%s) — pip install keyboard", exc)
        try:
            import pystray  # type: ignore
            from PIL import Image, ImageDraw
            img = Image.new("RGB", (64, 64), "white")
            ImageDraw.Draw(img).ellipse([8, 8, 56, 56], fill="red")
            icon = pystray.Icon("overseer", img, "Agentoodle Overseer", pystray.Menu(
                pystray.MenuItem("KILL SWITCH — stop all agents", lambda: self.kill("tray")),
                pystray.MenuItem("Open Control Center", lambda: os.startfile(f"{self.api}/#/overseer") if hasattr(os, "startfile") else None)))
            threading.Thread(target=icon.run, daemon=True).start()
            log.info("Tray icon ready (right-click it for the KILL SWITCH)")
        except Exception as exc:  # noqa: BLE001
            log.info("tray icon unavailable (%s) — pip install pystray pillow", exc)

    # ------------------------------------------------------------------ owner-requested installer (osquery only)
    INSTALLERS = {"osquery": ["winget", "install", "--id", "osquery.osquery", "-e", "--accept-source-agreements",
                              "--accept-package-agreements", "--silent"]}

    def install(self, name: str) -> None:
        """Runs a fixed, allow-listed winget command elevated. Windows shows its own UAC prompt: the owner approves there."""
        self.install_state = {"name": name, "state": "waiting for Windows admin approval (UAC)", "ok": None}
        args = self.INSTALLERS[name]
        ps = ("$p = Start-Process -FilePath '{0}' -ArgumentList '{1}' -Verb RunAs -Wait -PassThru -WindowStyle Hidden; exit $p.ExitCode"
              .format(args[0], " ".join(args[1:])))
        try:
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=1800)
            code = r.returncode
            found = Path(r"C:\Program Files\osquery\osqueryi.exe")
            if found.exists():
                self.osqueryi = str(found)
            ok = code in (0, -1978335189) or found.exists()   # -1978335189 = winget "already installed"
            self.install_state = {"name": name, "ok": ok, "exit_code": code,
                                  "state": "installed" if ok else "failed (cancelled at the admin prompt?)",
                                  "detail": (r.stderr or r.stdout)[-500:], "osqueryi": self.osqueryi}
        except Exception as exc:  # noqa: BLE001
            self.install_state = {"name": name, "ok": False, "state": f"failed: {exc}"}
        log.info("install %s: %s", name, self.install_state.get("state"))

    # ------------------------------------------------------------------ local endpoint for approved osquery
    def serve(self, port: int) -> None:
        agent = self

        class H(BaseHTTPRequestHandler):
            def _ok(self, code: int, body: dict) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):  # noqa: N802
                self._ok(200, {"ok": True, "osquery": bool(agent.osqueryi), "killed": agent.kill_flag.exists(),
                               "install": getattr(agent, "install_state", None)})

            def do_POST(self):  # noqa: N802
                if self.headers.get("Authorization") != f"Bearer {agent.token}":
                    return self._ok(401, {"error": "unauthorized"})
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0)) or 0) or b"{}")
                if self.path.startswith("/install/"):
                    name = self.path.split("/")[-1]
                    if name not in agent.INSTALLERS:
                        return self._ok(400, {"error": "unknown installer"})
                    if (getattr(agent, "install_state", None) or {}).get("ok") is None and getattr(agent, "install_state", None):
                        return self._ok(409, {"error": "an install is already running"})
                    threading.Thread(target=agent.install, args=(name,), daemon=True).start()
                    return self._ok(202, {"started": name, "note": "approve the Windows admin prompt"})
                sql = str(body.get("sql", ""))
                if self.path != "/osquery" or not sql.lower().lstrip().startswith("select") or ";" in sql.strip().rstrip(";"):
                    return self._ok(400, {"error": "only one SELECT is allowed"})
                try:
                    return self._ok(200, {"rows": agent.osq(sql)})
                except Exception as exc:  # noqa: BLE001
                    return self._ok(500, {"error": str(exc)})

            def log_message(self, *a):  # noqa: D401
                return

        threading.Thread(target=ThreadingHTTPServer((os.environ.get("DESKTOP_HOST_BIND", "127.0.0.1"), port), H).serve_forever, daemon=True).start()

    def run(self, port: int, activitywatch: bool, screen_minutes: int = 0) -> None:
        self.start_kill_controls()
        self.serve(port)
        n = 0
        while True:
            self.collect_system()
            self.collect_files()
            if n % 2 == 0:
                self.collect_osquery()
            if activitywatch and n % 6 == 0:
                self.collect_activitywatch()
            if screen_minutes and n % max(1, round(screen_minutes * 60 / self.interval)) == 0:
                threading.Thread(target=self.collect_screen, daemon=True).start()
            n += 1
            time.sleep(self.interval)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default=os.environ.get("AGENTOODLE_URL", "http://127.0.0.1:8001"))
    ap.add_argument("--data-dir", default=os.environ.get("OVERSEER_DATA_DIR", str(Path(__file__).resolve().parents[3] / "data" / "overseer")))
    ap.add_argument("--watch", nargs="*", default=[os.environ.get("AGENTOODLE_OUTPUT_DIR") or str(Path(__file__).resolve().parents[3] / "workspace")])
    ap.add_argument("--interval", type=int, default=30)
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--activitywatch", action="store_true", help="also read ActivityWatch (privacy-sensitive; off by default)")
    ap.add_argument("--screen", type=int, default=0, metavar="MINUTES",
                    help="opt-in: every MINUTES send a screenshot for the local vision model (the 'screen' sensor must be on)")
    a = ap.parse_args()
    token = os.environ.get("OVERSEER_INGEST_TOKEN") or os.environ.get("DESKTOP_HOST_TOKEN", "")
    if len(token) < 16:
        raise SystemExit("Set OVERSEER_INGEST_TOKEN or DESKTOP_HOST_TOKEN (same value as in .env)")
    d = Path(a.data_dir)
    d.mkdir(parents=True, exist_ok=True)
    HostAgent(a.api, token, d, [w for w in a.watch if w and Path(w).exists()], a.interval).run(a.port, a.activitywatch, a.screen)


if __name__ == "__main__":
    main()
