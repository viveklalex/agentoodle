"""Which pages the person looked at in their own browsers. Read only, from a copy that is deleted at once; private windows are not written down by any browser, and the browser of the agents is another one."""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

logger = logging.getLogger("agentoodle.browsed")
_1601 = datetime(1601, 1, 1, tzinfo=timezone.utc)
_1970 = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _homes() -> tuple[list[Path], list[Path]]:
    """(folders of browsers of the Chromium family, folders with profiles of Firefox)"""
    home = Path.home()
    if sys.platform == "win32":
        local, roaming = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local"), Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
        return [local / "Google/Chrome/User Data", local / "Microsoft/Edge/User Data", local / "BraveSoftware/Brave-Browser/User Data", local / "Vivaldi/User Data", local / "Chromium/User Data", roaming / "Opera Software"], [roaming / "Mozilla/Firefox/Profiles"]
    if sys.platform == "darwin":
        base = home / "Library/Application Support"
        return [base / "Google/Chrome", base / "Microsoft Edge", base / "BraveSoftware/Brave-Browser", base / "Vivaldi", base / "Chromium"], [base / "Firefox/Profiles"]
    base = home / ".config"
    return [base / "google-chrome", base / "microsoft-edge", base / "BraveSoftware/Brave-Browser", base / "vivaldi", base / "chromium"], [home / ".mozilla/firefox"]


def _rows(file: Path, query: str, since: int) -> Iterator[tuple[str, str, int]]:
    """A browser that runs keeps its file for itself: it is copied, with what was not written into it yet."""
    with tempfile.TemporaryDirectory(prefix="seen-") as tmp:
        copy = Path(tmp) / "h"
        shutil.copyfile(file, copy)
        for tail in ("-wal", "-journal"):
            if (beside := file.with_name(file.name + tail)).exists():
                shutil.copyfile(beside, copy.with_name("h" + tail))
        con = sqlite3.connect(copy)
        try:
            yield from con.execute(query, (since,))
        finally:
            con.close()


def since(when: str, homes: tuple[list[Path], list[Path]] | None = None) -> dict[str, Any]:
    """{"ok", "until", "pages": [{"title", "site", "address", "cut", "times", "last"}]}: each page once. `cut`: something of the address was left out, since it may hold a key."""
    start = datetime.fromisoformat(when)
    start = start if start.tzinfo else start.replace(tzinfo=timezone.utc)
    until = datetime.now(timezone.utc)
    chromium, firefox = homes or _homes()
    looks = [(f, _1601, "select u.url, u.title, v.visit_time from visits v join urls u on u.id = v.url where v.visit_time > ? order by v.visit_time") for home in chromium for f in (home.glob("*/History") if home.is_dir() else ())]
    looks += [(f, _1970, "select p.url, p.title, v.visit_date from moz_historyvisits v join moz_places p on p.id = v.place_id where v.visit_date > ? order by v.visit_date") for home in firefox for f in (home.glob("*/places.sqlite") if home.is_dir() else ())]
    pages: dict[tuple[str, str], dict[str, Any]] = {}
    failed = 0
    for file, zero, query in looks:
        try:
            for url, title, at in _rows(file, query, int((start - zero) / timedelta(microseconds=1))):
                u = urlsplit(url or "")
                if u.scheme not in ("http", "https") or not (title or "").strip() or not u.hostname or u.hostname in ("localhost", "127.0.0.1"):
                    continue
                p = pages.setdefault((u.hostname, title.strip()), {"title": title.strip(), "site": u.hostname, "address": f"{u.scheme}://{u.hostname}{u.path}", "cut": bool(u.query or u.fragment or u.username or u.port), "times": 0, "last": ""})
                p["times"] += 1
                p["last"] = max(p["last"], (zero + timedelta(microseconds=int(at))).isoformat())
        except (OSError, sqlite3.Error) as exc:
            failed += 1
            logger.warning("a browser history could not be read: %s", type(exc).__name__)
    if looks and failed == len(looks):
        return {"ok": False, "error": "No browser let its history be read."}
    return {"ok": True, "until": until.isoformat(), "pages": sorted(pages.values(), key=lambda p: p["last"])}
